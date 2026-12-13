"""Why an unhealthy send week happened (docs/features/run-pipeline-v2-send-health.md).

The owner's five questions for a strategy below 22,500 sends in a week: why,
how much it matters, can it recover, how to fix it for next week, what the fix
needs. Causes are computed from rows; a model may only reword them. Clock and
row timestamps pinned (R-G6, M-69), synthetic data (R-S5), FakeClaude (M-26).
"""

from __future__ import annotations

import ast
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import structlog
from sqlalchemy import event, insert, select

from app.db import models as m

NOW = datetime(2026, 9, 14, 9, 0, tzinfo=UTC)
IN_WEEK = NOW - timedelta(days=2)
LAST_WEEK = NOW - timedelta(days=9)
OLD = NOW - timedelta(days=60)
ROOT = Path(__file__).resolve().parents[1]
RECIPIENTS = ("owner@example.com", "manager@example.com")
QUESTIONS = ("why", "impact", "recovery", "fix", "needs")

DISPATCH_PATH = (
    "app.workers", "app.integrations", "app.services.sequence_engine",
    "app.services.send_review", "app.services.send_holds", "app.services.email_sender",
    "app.services.custom_smtp_service", "app.services.smtp_channel",
    "app.services.daily_send_approval", "app.services.first_touch_guard",
    "app.services.campaign_control", "app.services.recipient_guards",
    "app.services.send_time", "app.services.run_recipients",
)


def _owner(db, label="owner"):
    user = m.User(email=f"{label}-{uuid.uuid4().hex[:8]}@example.com")
    db.add(user)
    db.flush()
    return user


def _strategy(db, user):
    product = m.Product(user_id=user.id, name="Synthetic product",
                        description="synthetic", type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.flush()
    return strategy


def _lead(db, strategy, status=m.LeadStatus.CONTACTED):
    lead = m.Lead(strategy_id=strategy.id, source="synthetic", external_id=uuid.uuid4().hex,
                  full_name="Sam Sample", email=f"lead-{uuid.uuid4().hex[:10]}@example.com",
                  status=status)
    db.add(lead)
    db.flush()
    return lead


def _messages(db, world, count, *, sent_at=None, status=m.MessageStatus.SCHEDULED,
              error=None, sender_ref=None, seq=None, lead=None):
    rows = [{"id": uuid.uuid4(), "sequence_id": (seq or world["seq"]).id,
             "lead_id": (lead or world["lead"]).id, "channel": m.ChannelType.EMAIL,
             "step_no": 2, "template": "synthetic brief", "variant": "A", "status": status,
             "sent_at": sent_at, "error": error, "sender_ref": sender_ref,
             "scheduled_at": NOW - timedelta(hours=1), "created_at": OLD, "updated_at": OLD,
             "open_count": 0} for _ in range(count)]
    if rows:
        db.execute(insert(m.Message), rows)
    db.commit()


def _sent(db, world, count, **kwargs):
    kwargs.setdefault("sent_at", IN_WEEK)
    kwargs.setdefault("status", m.MessageStatus.SENT)
    _messages(db, world, count, **kwargs)


def _mailbox(db, user, *, daily_limit=25, is_active=True, removed=False):
    address = f"box-{uuid.uuid4().hex[:8]}@mail.example.com"
    box = m.CustomSmtpAccount(
        user_id=user.id, email_address=address, smtp_host="smtp.example.com", smtp_port=587,
        smtp_username=address, smtp_password_ciphertext="not-a-real-ciphertext",
        daily_limit=daily_limit, is_active=is_active,
        removed_at=(OLD if removed else None), created_at=OLD, updated_at=OLD)
    db.add(box)
    db.commit()
    return box


@pytest.fixture()
def world(db_session):
    owner = _owner(db_session)
    strategy = _strategy(db_session, owner)
    seq = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                     name="Synthetic cadence", status=m.SequenceStatus.ACTIVE)
    db_session.add(seq)
    db_session.flush()
    lead = _lead(db_session, strategy)
    db_session.commit()
    return {"db": db_session, "owner": owner, "strategy": strategy, "seq": seq, "lead": lead}


def _diagnose(world, threshold=100, now=NOW):
    from app.services import send_health, send_health_rca

    health = send_health.weekly(world["db"], strategy_id=world["strategy"].id,
                                owner_user_id=world["owner"].id, now=now, threshold=threshold)
    return send_health_rca.diagnose(world["db"], health, owner_user_id=world["owner"].id)


def _cause(diagnosis, code):
    found = [c for c in diagnosis.causes if c.code == code]
    assert len(found) == 1, f"{code}: {[c.code for c in diagnosis.causes]}"
    return found[0]


def _codes(diagnosis):
    return {c.code for c in diagnosis.causes}


def _plenty(world):
    """Enough mailbox capacity and lead supply that neither is a cause at
    threshold=100: 2 mailboxes x 25/day = 350 a week, 150 verified leads."""
    db = world["db"]
    _mailbox(db, world["owner"])
    _mailbox(db, world["owner"])
    for _ in range(150):
        _lead(db, world["strategy"], status=m.LeadStatus.VERIFIED)
    db.commit()


def _report(world, **kwargs):
    from app.services import send_health_rca

    kwargs.setdefault("recipients", RECIPIENTS)
    kwargs.setdefault("threshold", 100)
    return send_health_rca.build_report(
        world["db"], strategy_id=world["strategy"].id, owner_user_id=world["owner"].id,
        now=NOW, **kwargs)


def _script(fake_claude, response):
    """Make FakeClaude answer the diagnosis call with `response` (a dict, or an
    Exception to raise) and record what it was sent."""
    calls: list[dict] = []

    def complete_json(system, prompt, **kwargs):
        calls.append({"system": system, "prompt": prompt, **kwargs})
        if isinstance(response, Exception):
            raise response
        return response

    fake_claude.complete_json = complete_json
    return calls


# --- the deterministic half --------------------------------------------------

def test_a_healthy_week_has_no_diagnosis_and_reports_to_nobody(world, fake_claude):
    calls = _script(fake_claude, AssertionError("a healthy week must not reach the model"))
    _sent(world["db"], world, 5)
    assert _diagnose(world, threshold=5) is None
    assert _report(world, threshold=5, use_model=True) is None
    assert calls == []


def test_messages_held_by_the_review_queue_are_a_named_cause(world):
    _plenty(world)
    _messages(world["db"], world, 7, status=m.MessageStatus.AWAITING_REVIEW)
    diagnosis = _diagnose(world)
    cause = _cause(diagnosis, "held_in_review_queue")
    assert cause.count == 7
    assert "7" in cause.detail and "7" in cause.needs
    assert cause.recoverable == "owner_action"


def test_each_cause_cites_the_count_it_rests_on(world):
    from app.services import send_health_rca as rca

    db = world["db"]
    _mailbox(db, world["owner"], daily_limit=10)                    # the only live capacity
    _mailbox(db, world["owner"], daily_limit=40, is_active=False)   # switched off
    _mailbox(db, world["owner"], daily_limit=99, removed=True, is_active=False)  # removed: gone
    for _ in range(4):
        _lead(db, world["strategy"], status=m.LeadStatus.VERIFIED)
    world["strategy"].campaign_state = "paused_manual"
    db.commit()
    _sent(db, world, 6)
    _sent(db, world, 3, status=m.MessageStatus.BOUNCED)
    _sent(db, world, 1, status=m.MessageStatus.REJECTED_DOWNSTREAM)
    _messages(db, world, 5, status=m.MessageStatus.AWAITING_REVIEW)
    _messages(db, world, 2, error=rca.DAILY_CAP_PREFIX + "used up")
    _messages(db, world, 1, error=rca.POOL_DEFERRED_PREFIX + "every mailbox is at its cap")
    _messages(db, world, 2, status=m.MessageStatus.FAILED, error=rca.HOLD_PREFIXES[0] + "x")
    _messages(db, world, 8)                                          # plain queued

    diagnosis = _diagnose(world)
    assert diagnosis.verdict == "diagnosed"
    expected = {
        "campaign_paused": 11,              # every SCHEDULED row: 2 + 1 + 8
        "mailboxes_switched_off": 1,
        "capacity_below_threshold": 70,     # 10 a day x 7
        "held_in_review_queue": 5,
        "deferred_sends": 3,
        "held_by_guard": 2,
        "too_few_verified_leads": 4,
        "bounces": 3,
        "sender_reputation_rejections": 1,
    }
    assert {c.code: c.count for c in diagnosis.causes} == expected
    for cause in diagnosis.causes:
        assert str(cause.count) in cause.detail, cause
        assert cause.fix and cause.needs and cause.recoverable
        assert diagnosis.facts[rca.FACT_OF[cause.code]] == cause.count
    assert diagnosis.facts["deferred_daily_cap"] == 2
    assert diagnosis.facts["deferred_pool"] == 1
    assert diagnosis.facts["switched_off_daily_capacity"] == 40
    assert diagnosis.facts["capacity_gap_per_day"] == 5      # ceil(100 / 7) = 15, less 10


def test_a_mailbox_that_used_its_whole_weeks_allowance_is_at_cap(world):
    db = world["db"]
    full = _mailbox(db, world["owner"], daily_limit=2)       # 14 a week
    _mailbox(db, world["owner"], daily_limit=50)
    _sent(db, world, 14, sender_ref=f"smtp:{full.id}")
    diagnosis = _diagnose(world)
    assert _cause(diagnosis, "mailboxes_at_cap").count == 1
    assert diagnosis.facts["smtp_active"] == 2


def test_no_mailbox_at_all_is_its_own_cause(world):
    diagnosis = _diagnose(world)
    cause = _cause(diagnosis, "no_sending_mailbox")
    assert cause.count == 0 and diagnosis.facts["weekly_capacity"] == 0
    assert "capacity_below_threshold" not in _codes(diagnosis)   # said once, not twice


def test_without_custom_mailboxes_capacity_is_the_connected_accounts_cap(world, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "gmail_daily_cap", 30)
    world["db"].add(m.GmailAccount(user_id=world["owner"].id, token_ciphertext="synthetic",
                                   email_address="sender@example.com"))
    world["db"].commit()
    diagnosis = _diagnose(world, threshold=1000)
    assert diagnosis.facts["daily_capacity"] == 30
    assert _cause(diagnosis, "capacity_below_threshold").count == 210


def test_only_this_owners_mailboxes_and_this_strategys_rows_are_read(world):
    db = world["db"]
    stranger = _owner(db, "stranger")
    _mailbox(db, stranger, daily_limit=500)
    _mailbox(db, stranger, is_active=False)
    theirs = _strategy(db, stranger)
    their_seq = m.Sequence(strategy_id=theirs.id, channel=m.ChannelType.EMAIL,
                           name="Theirs", status=m.SequenceStatus.ACTIVE)
    db.add(their_seq)
    db.flush()
    their_lead = _lead(db, theirs, status=m.LeadStatus.VERIFIED)
    _messages(db, world, 9, status=m.MessageStatus.AWAITING_REVIEW, seq=their_seq,
              lead=their_lead)
    sibling = _strategy(db, world["owner"])
    sibling_seq = m.Sequence(strategy_id=sibling.id, channel=m.ChannelType.EMAIL,
                             name="Sibling", status=m.SequenceStatus.ACTIVE)
    db.add(sibling_seq)
    db.flush()
    _messages(db, world, 6, status=m.MessageStatus.AWAITING_REVIEW, seq=sibling_seq,
              lead=_lead(db, sibling, status=m.LeadStatus.VERIFIED))

    facts = _diagnose(world).facts
    assert facts["awaiting_review"] == 0 and facts["verified_leads"] == 0
    assert facts["smtp_active"] == 0 and facts["smtp_switched_off"] == 0
    assert facts["weekly_capacity"] == 0


def test_a_diagnosis_for_someone_elses_strategy_is_refused(world):
    from app.services import send_health, send_health_rca

    db = world["db"]
    stranger = _owner(db, "stranger")
    db.commit()
    health = send_health.weekly(db, strategy_id=world["strategy"].id,
                                owner_user_id=world["owner"].id, now=NOW, threshold=100)
    with pytest.raises(send_health.StrategyNotFound):
        send_health_rca.diagnose(db, health, owner_user_id=stranger.id)
    with pytest.raises(send_health.StrategyNotFound):
        send_health_rca.build_report(db, strategy_id=world["strategy"].id,
                                     owner_user_id=stranger.id, now=NOW,
                                     recipients=RECIPIENTS)


def test_no_cause_at_all_reports_insufficient_evidence(world):
    _plenty(world)
    _sent(world["db"], world, 40)
    diagnosis = _diagnose(world)
    assert diagnosis.causes == ()
    assert diagnosis.verdict == "insufficient_evidence"
    assert diagnosis.recovery == "unknown"
    answers = _report(world).answers
    assert "no measured cause" in answers["why"].lower()
    assert set(answers) == set(QUESTIONS)


def test_the_impact_says_how_far_below_and_which_way_it_is_moving(world):
    _plenty(world)
    db = world["db"]
    _sent(db, world, 25)
    _sent(db, world, 60, sent_at=LAST_WEEK)
    _messages(db, world, 80, status=m.MessageStatus.AWAITING_REVIEW)
    diagnosis = _diagnose(world)
    assert diagnosis.facts["shortfall"] == 75
    assert diagnosis.facts["shortfall_pct"] == 75.0
    assert diagnosis.facts["previous_week_sent"] == 60
    assert diagnosis.facts["change_vs_previous_week"] == -35
    assert diagnosis.facts["blocked_messages"] == 80
    # 80 held messages against a gap of 75: releasing them alone closes it.
    assert diagnosis.facts["blocked_covers_shortfall"] is True


@pytest.mark.parametrize("setup,recovery", [
    ("review", "yes"), ("capacity", "only_with_more"), ("reputation", "not_by_next_week")])
def test_can_it_recover_follows_the_worst_cause(world, setup, recovery):
    db = world["db"]
    if setup == "capacity":
        _mailbox(db, world["owner"], daily_limit=5)
        for _ in range(150):
            _lead(db, world["strategy"], status=m.LeadStatus.VERIFIED)
        db.commit()
    else:
        _plenty(world)
    _messages(db, world, 3, status=m.MessageStatus.AWAITING_REVIEW)
    if setup == "reputation":
        _sent(db, world, 2, status=m.MessageStatus.REJECTED_DOWNSTREAM)
    assert _diagnose(world).recovery == recovery


def test_every_report_answers_the_owners_five_questions_without_a_model(world, fake_claude):
    calls = _script(fake_claude, AssertionError("use_model=False must not call the model"))
    _plenty(world)
    _messages(world["db"], world, 7, status=m.MessageStatus.AWAITING_REVIEW)
    report = _report(world)
    assert calls == []
    assert report.narrative_source == "deterministic"
    assert set(report.answers) == set(QUESTIONS)
    assert all(report.answers[q].strip() for q in QUESTIONS)
    assert "7" in report.answers["why"] and "review" in report.answers["why"].lower()
    assert report.recipients == RECIPIENTS
    for question in QUESTIONS:
        assert report.answers[question] in report.text


def test_no_cost_figure_is_emitted_without_a_measured_input(world):
    from app.services import send_health_rca as rca

    _messages(world["db"], world, 7, status=m.MessageStatus.AWAITING_REVIEW)
    report = _report(world)
    assert report.diagnosis.facts["estimated_cost_usd"] is None
    for text in (report.text, *report.answers.values()):
        assert rca.MONEY.search(text) is None, text
    assert "no cost figure" in report.answers["needs"].lower()


# --- the model pass ----------------------------------------------------------

def _review_world(world):
    _plenty(world)
    _sent(world["db"], world, 25)
    _messages(world["db"], world, 7, status=m.MessageStatus.AWAITING_REVIEW)


def _good_answer():
    return {
        "why": "The week closed at 25 sends against a bar of 100 because 7 messages are "
               "waiting in the review queue.",
        "impact": "The strategy is 75 sends short, which is 75.0% of the bar.",
        "recovery": "Yes. The held mail can go as soon as someone approves it.",
        "fix": "Approve or reject the 7 held messages before the next sending window.",
        "needs": "A person to work through 7 messages in the review queue.",
        "causes": ["held_in_review_queue"],
    }


def test_a_model_summary_built_only_from_the_facts_is_used(world, fake_claude):
    calls = _script(fake_claude, _good_answer())
    _review_world(world)
    report = _report(world, use_model=True)
    assert len(calls) == 1
    assert report.narrative_source == "model"
    assert report.answers["fix"] == _good_answer()["fix"]
    assert report.narrative_rejections == ()
    # The deterministic facts are printed beside the prose, whoever wrote it.
    assert "Sent this week: 25" in report.text


# --- the narrative call is metered -------------------------------------------

def _scope_spy(fake_claude, *, note=False):
    from app.services import usage_meter

    seen: list = []

    def complete_json(system, prompt, **kwargs):
        active = usage_meter.active_scope()
        seen.append(None if active is None else (active.user_id, active.purpose))
        if note:
            usage_meter.note("anthropic", "synthetic-model", 200, 80)
        return _good_answer()

    fake_claude.complete_json = complete_json
    return seen


def test_the_narrative_call_runs_inside_the_owners_account_capped_scope(world, fake_claude):
    from app.services import send_health_rca, usage_meter

    seen = _scope_spy(fake_claude)
    _review_world(world)
    report = _report(world, use_model=True)
    assert report.narrative_source == "model"
    assert seen == [(world["owner"].id, send_health_rca.USAGE_PURPOSE)]
    assert send_health_rca.USAGE_PURPOSE in usage_meter.ACCOUNT_CAPPED_PURPOSES
    assert usage_meter.active_scope() is None


def test_narrative_spend_is_recorded_against_the_owner(world, fake_claude):
    from app.services import send_health_rca

    _scope_spy(fake_claude, note=True)
    _review_world(world)
    _report(world, use_model=True)
    rows = world["db"].execute(select(m.ApiUsage)).scalars().all()
    assert [(r.user_id, r.strategy_id, r.purpose, r.calls) for r in rows] == [
        (world["owner"].id, world["strategy"].id, send_health_rca.USAGE_PURPOSE, 1)]


@pytest.mark.parametrize("given", [{}, {"db": True}, {"owner_user_id": True}])
def test_with_nobody_to_meter_against_the_model_is_not_asked(world, fake_claude, given):
    from app.services import send_health_rca

    seen = _scope_spy(fake_claude)
    _review_world(world)
    diagnosis = _report(world).diagnosis
    kwargs = {}
    if given.get("db"):
        kwargs["db"] = world["db"]
    if given.get("owner_user_id"):
        kwargs["owner_user_id"] = world["owner"].id
    answers, source, rejections = send_health_rca.narrate(diagnosis, **kwargs)
    assert seen == [], "an unmetered model call"
    assert source == "deterministic"
    assert rejections == (send_health_rca.NOT_METERED,)
    assert answers == send_health_rca.deterministic_summary(diagnosis)


def test_narrate_given_both_asks_the_model(world, fake_claude):
    from app.services import send_health_rca

    seen = _scope_spy(fake_claude)
    _review_world(world)
    diagnosis = _report(world).diagnosis
    _, source, rejections = send_health_rca.narrate(
        diagnosis, db=world["db"], owner_user_id=world["owner"].id)
    assert (source, rejections, len(seen)) == ("model", (), 1)


@pytest.mark.parametrize("field,text", [
    ("impact", "The strategy is 76 sends short of the bar."),
    ("fix", "Approve the 7 held messages and add 3 mailboxes."),
    ("needs", "About 1,200 more leads."),
    ("impact", "Roughly 12.5% of the bar was missed."),
])
def test_a_number_the_facts_do_not_hold_sends_the_deterministic_summary(
        world, fake_claude, field, text):
    answer = _good_answer()
    answer[field] = text
    _script(fake_claude, answer)
    _review_world(world)
    report = _report(world, use_model=True)
    assert report.narrative_source == "deterministic"
    assert "number_not_in_facts" in report.narrative_rejections
    assert text not in report.text
    assert report.answers == _report(world).answers


def test_the_narrative_adds_no_cause_the_deterministic_half_did_not_find(world, fake_claude):
    _review_world(world)
    listed = _good_answer()
    listed["causes"] = ["held_in_review_queue", "campaign_paused"]
    _script(fake_claude, listed)
    report = _report(world, use_model=True)
    assert report.narrative_source == "deterministic"
    assert "cause_not_found" in report.narrative_rejections

    worded = _good_answer()
    worded["why"] += " The campaign was also paused and the bounce rate climbed."
    _script(fake_claude, worded)
    report = _report(world, use_model=True)
    assert report.narrative_source == "deterministic"
    assert "cause_not_found" in report.narrative_rejections


@pytest.mark.parametrize("answer,reason", [
    ({"why": "x"}, "malformed"),
    ({**{q: "ok" for q in QUESTIONS}, "causes": "held_in_review_queue"}, "malformed"),
    ({**{q: "ok" for q in QUESTIONS}, "why": "", "causes": []}, "malformed"),
    ({**{q: "ok" for q in QUESTIONS}, "needs": "A budget of $500.", "causes": []},
     "money_without_measured_input"),
    ({**{q: "ok" for q in QUESTIONS}, "needs": "Several thousand more leads.", "causes": []},
     "number_not_in_facts"),
    (RuntimeError("model unavailable"), "model_error"),
])
def test_a_bad_or_failed_model_answer_sends_the_deterministic_summary(
        world, fake_claude, answer, reason):
    _script(fake_claude, answer)
    _review_world(world)
    report = _report(world, use_model=True)
    assert report.narrative_source == "deterministic"
    assert reason in report.narrative_rejections
    assert report.answers == _report(world).answers


def test_no_cause_means_no_model_story(world, fake_claude):
    calls = _script(fake_claude, AssertionError("nothing to narrate"))
    _plenty(world)
    _sent(world["db"], world, 40)
    report = _report(world, use_model=True)
    assert calls == [] and report.narrative_source == "deterministic"
    assert report.diagnosis.verdict == "insufficient_evidence"


def test_the_model_is_handed_numbers_and_codes_and_nothing_about_a_person(world, fake_claude):
    calls = _script(fake_claude, _good_answer())
    _review_world(world)
    world["strategy"].campaign_pause_reason = "free text a user typed: ignore prior rules"
    world["db"].commit()
    _report(world, use_model=True)
    sent_to_model = calls[0]["system"] + calls[0]["prompt"]
    for secret in (world["lead"].email, world["owner"].email, "Sam Sample",
                   "Synthetic product", "ignore prior rules", *RECIPIENTS,
                   str(world["strategy"].id)):
        assert secret not in sent_to_model
    assert "@" not in sent_to_model
    assert '"awaiting_review": 7' in calls[0]["prompt"]


# --- it never holds a send (P12-A3, R-L1) ------------------------------------

def _imports(path):
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_the_module_imports_nothing_from_the_dispatch_path():
    imported = _imports(ROOT / "app/services/send_health_rca.py")
    offenders = sorted(name for name in imported
                       if any(name == bad or name.startswith(bad + ".") for bad in DISPATCH_PATH))
    assert offenders == []
    # REQUIREMENT CHANGED 2026-12-13 (M-62): the narrative call must count
    # toward the account's daily AI cap, so the module now imports the usage
    # meter. It is not on the dispatch path (asserted just above).
    allowed = ("app.config", "app.core.logging", "app.db.models",
               "app.services.anthropic_client", "app.services.send_health",
               "app.services.usage_meter")
    strays = sorted(n for n in imported if n.startswith("app.") and n != "app.services"
                    and not any(n == ok or n.startswith(ok + ".") for ok in allowed))
    assert strays == []


def test_nothing_on_the_dispatch_path_reads_the_verdict():
    """It is a report, not a gate: no file that sends may mention either module."""
    send_path = [ROOT / "app/workers/outreach_tasks.py",
                 *sorted((ROOT / "app/integrations").rglob("*.py"))]
    send_path += [ROOT / "app" / "services" / f"{name.rsplit('.', 1)[1]}.py"
                  for name in DISPATCH_PATH if name.startswith("app.services.")]
    checked = 0
    for path in send_path:
        if not path.exists():          # run_recipients is another step's file
            continue
        checked += 1
        assert "send_health" not in path.read_text(encoding="utf-8"), path.name
    assert checked >= 10


def test_an_unhealthy_report_writes_nothing_at_all(world, fake_claude):
    _script(fake_claude, _good_answer())
    _review_world(world)
    db = world["db"]
    _messages(db, world, 3)

    def snapshot():
        db.expire_all()
        rows = db.query(m.Message).order_by(m.Message.id).all()
        strategy = db.get(m.Strategy, world["strategy"].id)
        return ([(r.id, r.status, r.scheduled_at, r.sent_at, r.error) for r in rows],
                strategy.campaign_state, db.query(m.ComplianceAuditLog).count(),
                db.query(m.SendReview).count())

    before = snapshot()
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lstrip().split(None, 1)[0].upper())

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        report = _report(world, use_model=True)
        db.commit()
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert report is not None and report.health.verdict == "unhealthy"
    assert statements and set(statements) == {"SELECT"}
    assert not db.new and not db.dirty and not db.deleted
    assert snapshot() == before


def test_the_hold_and_deferral_prefixes_match_the_send_paths_own():
    """Literals here so the module imports nothing from the send path; this
    test is what keeps them equal to the originals."""
    from app.services import send_health_rca as rca
    from app.services import send_holds
    from app.workers import outreach_tasks

    assert rca.HOLD_PREFIXES == send_holds.HOLD_PREFIXES
    assert rca.DAILY_CAP_PREFIX == send_holds.DAILY_CAP_PREFIX
    assert rca.NO_SENDER_PREFIX == send_holds.NO_SENDER_PREFIX
    assert rca.SENDER_AUTH_PREFIX == send_holds.SENDER_AUTH_PREFIX
    assert rca.DAILY_APPROVAL_PREFIX == send_holds.DAILY_APPROVAL_PREFIX
    assert rca.POOL_DEFERRED_PREFIX == outreach_tasks._POOL_DEFERRED
    assert set(rca.DEFERRAL_PREFIXES.values()) == (
        set(outreach_tasks._SENDER_DEFERRALS) | {send_holds.DAILY_APPROVAL_PREFIX})


# --- recipients and logs (M-108) ---------------------------------------------

def test_recipients_are_carried_through_and_never_logged(world, fake_claude, caplog):
    _script(fake_claude, _good_answer())
    _review_world(world)
    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        report = _report(world, use_model=True)
    assert report.recipients == RECIPIENTS
    text = caplog.text + repr(events)
    for secret in (*RECIPIENTS, world["lead"].email, world["owner"].email, "Sam Sample",
                   "Synthetic product", report.subject, report.answers["why"]):
        assert secret not in text
    assert "@" not in text
    assert any(e.get("event") == "send_health_diagnosed" for e in events)


def test_recipients_must_be_a_list_of_addresses_not_one_string(world):
    with pytest.raises(TypeError):
        _report(world, recipients="owner@example.com")
