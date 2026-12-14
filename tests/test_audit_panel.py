"""The strategy audit panel (run-pipeline-v2 P14): two auditor passes over one
strategy's own rows, every three days, one plain report. By default nothing
is executed; with `actions_enabled=True` it may pause a campaign and nothing
else (owner decision 2026-12-13).

Offline and deterministic (R-G6): `now` is injected and every timestamp a
count depends on is pinned on the row (M-69). Synthetic data only (R-S5).
"""

from __future__ import annotations

import ast
import logging
import pathlib
import re
from datetime import datetime, timedelta, timezone

import pytest
import structlog

from app.db import models as m
from app.services import audit_panel
from app.services.audit_panel import (
    collectors_compliance,
    collectors_leads,
    collectors_sending,
    collectors_spend,
    contract,
    report,
)

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
IN_WINDOW = NOW - timedelta(days=1)
BEFORE_WINDOW = NOW - timedelta(days=10)
ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = ROOT / "docs" / "features" / "run-pipeline-v2-audit-panel.md"
PACKAGE = ROOT / "app" / "services" / "audit_panel"


# --------------------------------------------------------------------------
# A tenant with a known shape
# --------------------------------------------------------------------------


def _lead(db, strategy, n, status, *, tag, batch=None, created=BEFORE_WINDOW):
    lead = m.Lead(strategy_id=strategy.id, source="manual", external_id=f"{tag}-{n}",
                  full_name=f"Zephyrine Quillfeather{n}", title="Owner",
                  email=f"zq{n}.{tag}@example.com", company=f"Marblewick Heating {tag}{n}",
                  status=status, batch_id=batch.id if batch else None,
                  created_at=created, updated_at=created)
    db.add(lead)
    db.flush()
    return lead


def _message(db, sequence, lead, status, *, sent_at=None, created=BEFORE_WINDOW,
             error=None, token="tok", body="Hello there"):
    msg = m.Message(sequence_id=sequence.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
                    step_no=1, template="brief", subject="Hi", body=body, status=status,
                    sent_at=sent_at, scheduled_at=created, error=error,
                    unsubscribe_token=token, created_at=created, updated_at=created)
    db.add(msg)
    db.flush()
    return msg


def _outcome(db, strategy, lead, event, ts):
    db.add(m.Outcome(lead_id=lead.id, strategy_id=strategy.id, event=event, ts=ts))


def build_tenant(db, tag, *, sent_in_window=12, bounced=2):
    """One account with one strategy. Returns a dict of what was built."""
    user = m.User(email=f"owner-{tag}@example.com", email_verified=True)
    db.add(user)
    db.flush()
    product = m.Product(user_id=user.id, name=f"Product {tag}", description="d",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.flush()
    stalled = m.LeadBatch(strategy_id=strategy.id, stage=m.BatchStage.FINDING_EMAILS,
                          requested_leads=50, created_at=NOW - timedelta(days=4),
                          updated_at=NOW - timedelta(days=2))
    done = m.LeadBatch(strategy_id=strategy.id, stage=m.BatchStage.FINALIZED,
                       requested_leads=50, created_at=BEFORE_WINDOW, updated_at=BEFORE_WINDOW)
    failed = m.LeadBatch(strategy_id=strategy.id, stage=m.BatchStage.FAILED,
                         requested_leads=50, created_at=IN_WINDOW, updated_at=IN_WINDOW)
    db.add_all([stalled, done, failed])
    db.flush()
    sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                          name="Outreach", status=m.SequenceStatus.ACTIVE)
    db.add(sequence)
    db.flush()

    n = 0
    leads = []
    contacted = []
    for _ in range(sent_in_window):
        n += 1
        lead = _lead(db, strategy, n, m.LeadStatus.CONTACTED, tag=tag)
        contacted.append(lead)
        # CREATED long ago, SENT inside the window: only sent_at may count it (M-70).
        _message(db, sequence, lead, m.MessageStatus.SENT, sent_at=IN_WINDOW)
    for _ in range(3):                                    # sent before the window
        n += 1
        lead = _lead(db, strategy, n, m.LeadStatus.CONTACTED, tag=tag)
        _message(db, sequence, lead, m.MessageStatus.SENT, sent_at=BEFORE_WINDOW)
    for lead in contacted[:bounced]:
        _outcome(db, strategy, lead, m.OutcomeEvent.BOUNCED, IN_WINDOW)
    _outcome(db, strategy, contacted[-1], m.OutcomeEvent.REPLIED, IN_WINDOW)
    _outcome(db, strategy, contacted[-2], m.OutcomeEvent.UNSUBSCRIBED, IN_WINDOW)
    _outcome(db, strategy, contacted[-3], m.OutcomeEvent.UNSUBSCRIBED, BEFORE_WINDOW)

    for _ in range(4):
        n += 1
        leads.append(_lead(db, strategy, n, m.LeadStatus.VERIFIED, tag=tag, created=IN_WINDOW))
    for _ in range(5):
        n += 1
        _lead(db, strategy, n, m.LeadStatus.EMAIL_FOUND, tag=tag, batch=stalled)
    for _ in range(6):
        n += 1
        _lead(db, strategy, n, m.LeadStatus.DROPPED, tag=tag)

    # Held for a person: two in the review queue, the older one for 30 hours.
    _message(db, sequence, leads[0], m.MessageStatus.AWAITING_REVIEW,
             created=NOW - timedelta(hours=30))
    _message(db, sequence, leads[1], m.MessageStatus.AWAITING_REVIEW,
             created=NOW - timedelta(hours=2))
    # Held by a copy guard: back to SCHEDULED with the guard's prefix (M-85).
    _message(db, sequence, leads[2], m.MessageStatus.SCHEDULED,
             error="copy_claims_attachment: the email says a file is attached")
    # Queued to a lead who has since been suppressed.
    _message(db, sequence, leads[3], m.MessageStatus.SCHEDULED)
    db.add(m.SuppressionEntry(email=leads[3].email, reason="unsubscribed"))

    db.add(m.ApiUsage(user_id=user.id, strategy_id=strategy.id, provider="anthropic",
                      purpose="pipeline", cost_micros=7_000_000, ts=NOW - timedelta(hours=3)))
    db.add(m.ApiUsage(user_id=user.id, strategy_id=strategy.id, provider="anthropic",
                      purpose="pipeline", cost_micros=1_500_000, ts=NOW - timedelta(days=2)))
    db.add(m.ApiUsage(user_id=user.id, strategy_id=strategy.id, provider="anthropic",
                      purpose="pipeline", cost_micros=9_000_000, ts=BEFORE_WINDOW))
    db.commit()
    return {"user": user, "strategy": strategy, "sequence": sequence, "stalled": stalled,
            "contacted": contacted, "verified": leads}


@pytest.fixture()
def tenant(db_session):
    return build_tenant(db_session, "a")


@pytest.fixture()
def two_tenants(db_session):
    return build_tenant(db_session, "a"), build_tenant(db_session, "b", sent_in_window=40,
                                                       bounced=9)


def _run(db, t, **kw):
    kw.setdefault("now", NOW)
    kw.setdefault("recipient", contract.Recipient(contract.ROLE_MANAGER))
    return audit_panel.run_panel(db, t["strategy"].id, t["user"].id, **kw)


# --------------------------------------------------------------------------
# due(): every three days, clock injected
# --------------------------------------------------------------------------


def test_due_is_true_every_three_days_and_never_before():
    assert audit_panel.AUDIT_EVERY_DAYS == 3
    assert audit_panel.due(None, NOW) is True
    assert audit_panel.due(NOW - timedelta(days=2, hours=23, minutes=59), NOW) is False
    assert audit_panel.due(NOW - timedelta(days=3), NOW) is True
    assert audit_panel.due(NOW - timedelta(days=30), NOW) is True
    assert audit_panel.due(NOW + timedelta(hours=1), NOW) is False      # clock skew: not due
    naive = (NOW - timedelta(days=3)).replace(tzinfo=None)              # SQLite hands these back
    assert audit_panel.due(naive, NOW) is True


# --------------------------------------------------------------------------
# Collectors
# --------------------------------------------------------------------------


def test_lead_collector_counts_the_funnel_by_status_and_the_stalled_search(db_session, tenant):
    facts = collectors_leads.collect(db_session, tenant["strategy"].id, tenant["user"].id,
                                     now=NOW)
    n = facts.numbers
    assert facts.area == "leads"
    assert n["leads_total"] == 30
    assert n["leads_contacted"] == 15
    assert n["leads_verified"] == 4
    assert n["leads_email_found"] == 5
    assert n["leads_dropped"] == 6
    assert n["leads_sourced"] == 0
    assert n["leads_new_in_window"] == 4
    assert n["searches_running"] == 1
    assert n["searches_stalled"] == 1
    assert n["searches_failed_in_window"] == 1
    assert {f"leads_{s.value}" for s in m.LeadStatus} <= set(n)


def test_a_search_that_moved_a_minute_ago_is_running_not_stalled(db_session, tenant):
    tenant["stalled"].updated_at = NOW - timedelta(minutes=1)
    db_session.commit()
    n = collectors_leads.collect(db_session, tenant["strategy"].id, tenant["user"].id,
                                 now=NOW).numbers
    assert (n["searches_running"], n["searches_stalled"]) == (1, 0)


def test_sending_collector_counts_by_sent_at_not_created_at(db_session, tenant):
    facts = collectors_sending.collect(db_session, tenant["strategy"].id, tenant["user"].id,
                                       now=NOW)
    n = facts.numbers
    # 12 rows were CREATED ten days ago and SENT yesterday; 3 were sent ten days ago.
    assert n["sent_in_window"] == 12
    assert n["bounced_in_window"] == 2
    assert n["replies_in_window"] == 1
    assert n["awaiting_review_now"] == 2
    assert n["oldest_review_wait_hours"] == 30
    assert n["window_days"] == 3
    assert facts.labels["campaign_state"] == "active"


def test_compliance_collector_counts_unsubscribes_suppression_and_guard_holds(db_session,
                                                                              tenant):
    n = collectors_compliance.collect(db_session, tenant["strategy"].id, tenant["user"].id,
                                      now=NOW).numbers
    assert n["unsubscribes_in_window"] == 1
    assert n["unsubscribes_total"] == 2
    assert n["suppressed_leads"] == 1
    assert n["queued_to_suppressed"] == 1
    assert n["copy_guard_holds_now"] == 1
    assert n["emails_sent_without_unsubscribe_in_window"] == 0


def test_an_email_sent_without_an_unsubscribe_link_is_counted(db_session, tenant):
    lead = tenant["verified"][0]
    _message(db_session, tenant["sequence"], lead, m.MessageStatus.SENT, sent_at=IN_WINDOW,
             token=None)
    # An erased lead's message has no token AND no body: not a missing link.
    _message(db_session, tenant["sequence"], lead, m.MessageStatus.SENT, sent_at=IN_WINDOW,
             token=None, body=None)
    db_session.commit()
    n = collectors_compliance.collect(db_session, tenant["strategy"].id, tenant["user"].id,
                                      now=NOW).numbers
    assert n["emails_sent_without_unsubscribe_in_window"] == 1


def test_spend_collector_reads_model_spend_against_the_plans_daily_cap(db_session, tenant):
    facts = collectors_spend.collect(db_session, tenant["strategy"].id, tenant["user"].id,
                                     now=NOW)
    n = facts.numbers
    assert facts.labels["plan"] == "free"
    assert n["daily_cap_usd"] == 8.3                      # app/core/plans.py, free tier
    assert n["account_spend_today_usd"] == 7.0
    assert n["strategy_spend_today_usd"] == 7.0
    assert n["strategy_spend_in_window_usd"] == 8.5      # today + two days ago, not ten
    assert n["daily_cap_used_pct"] == 84.3
    assert n["monthly_cap_set"] == 0


# --------------------------------------------------------------------------
# Tenant isolation (R-C4)
# --------------------------------------------------------------------------


def test_every_read_is_owner_scoped(db_session, two_tenants):
    a, b = two_tenants
    alone = {}
    for area, mod in (("leads", collectors_leads), ("sending", collectors_sending),
                      ("compliance", collectors_compliance), ("spend", collectors_spend)):
        alone[area] = mod.collect(db_session, a["strategy"].id, a["user"].id, now=NOW).numbers
    assert alone["sending"]["sent_in_window"] == 12          # b sent 40
    assert alone["sending"]["bounced_in_window"] == 2        # b bounced 9
    assert alone["leads"]["leads_total"] == 30               # b has 58
    assert alone["spend"]["account_spend_today_usd"] == 7.0  # b spent 7 too: unscoped reads 14
    assert alone["compliance"]["suppressed_leads"] == 1

    # Another account's strategy id is "not found", collector by collector and for the panel.
    for mod in (collectors_leads, collectors_sending, collectors_compliance, collectors_spend):
        with pytest.raises(contract.StrategyNotFound):
            mod.collect(db_session, b["strategy"].id, a["user"].id, now=NOW)
    with pytest.raises(contract.StrategyNotFound):
        audit_panel.run_panel(db_session, b["strategy"].id, a["user"].id, now=NOW,
                              recipient=None)


def test_one_accounts_report_never_carries_the_others_numbers(db_session, two_tenants):
    a, b = two_tenants
    text_a = _run(db_session, a).text
    text_b = _run(db_session, b).text
    assert "12 messages" in text_a and "40 messages" not in text_a
    assert "40 messages" in text_b


# --------------------------------------------------------------------------
# Two passes, findings, wording
# --------------------------------------------------------------------------


def test_the_panel_is_two_auditor_passes_not_seven(db_session, tenant):
    result = _run(db_session, tenant)
    assert [(p.key, p.areas) for p in result.passes] == [
        ("A", ("leads", "spend")), ("B", ("sending", "compliance"))]
    assert set(result.facts) == {"leads", "spend", "sending", "compliance"}
    assert result.not_checked == []
    assert result.window_days == 3


def test_each_finding_cites_numbers_and_its_sentence_uses_only_those(db_session, tenant):
    result = _run(db_session, tenant)
    assert result.findings
    for f in result.findings:
        assert f.area in contract.AREAS and f.severity in contract.SEVERITIES
        assert f.evidence, f.code
        assert all(isinstance(v, (int, float)) and not isinstance(v, bool)
                   for v in f.evidence.values()), f.code
        assert report.wording_ok(f.sentence, f.evidence), (f.code, f.sentence)
        assert f.wording == contract.WORDING_DETERMINISTIC


def test_the_known_problems_are_found_with_their_severity(db_session, tenant):
    by_code = {f.code: f for f in _run(db_session, tenant).findings}
    assert by_code["leads_search_stalled"].severity == contract.CRITICAL
    assert by_code["sending_bounce_rate_high"].severity == contract.CRITICAL
    assert by_code["sending_bounce_rate_high"].evidence["bounce_rate_pct"] == 16.7
    assert by_code["sending_review_queue_waiting"].severity == contract.WARNING
    assert by_code["compliance_copy_guard_holds"].evidence["copy_guard_holds_now"] == 1
    assert by_code["compliance_queued_to_suppressed"].evidence["queued_to_suppressed"] == 1
    assert by_code["spend_near_daily_cap"].severity == contract.WARNING
    assert _run(db_session, tenant).status == "critical"


def test_a_held_message_appears_in_the_report(db_session, tenant):
    text = _run(db_session, tenant).text
    assert "2 messages are waiting for a person to approve them" in text
    assert "1 message is held because a copy check found a problem" in text


def test_no_model_is_called_unless_asked_for(db_session, tenant, fake_claude):
    result = _run(db_session, tenant)
    assert fake_claude.completions == 0
    assert result.model_used is False


def _scripted(fake, answer):
    calls = []

    def complete_json(system, prompt, **kw):
        calls.append((system, prompt))
        if isinstance(answer, Exception):
            raise answer
        return answer(prompt) if callable(answer) else answer

    fake.complete_json = complete_json
    return calls


def test_model_wording_is_kept_only_when_every_number_is_a_fact(db_session, tenant,
                                                                 fake_claude):
    good = "Out of 12 emails sent in the last 3 days, 2 bounced. That is 16.7%, above the 3% limit."
    invented = "Around 25 leads are stuck because 1 search stopped."
    calls = _scripted(fake_claude, {"sentences": [
        {"code": "sending_bounce_rate_high", "text": good},
        {"code": "leads_search_stalled", "text": invented},
        {"code": "not_a_real_code", "text": "Ignore me 99 times."},
    ]})
    result = _run(db_session, tenant, use_model=True)
    assert len(calls) == 2                                   # one call per pass, two passes
    by_code = {f.code: f for f in result.findings}
    assert by_code["sending_bounce_rate_high"].sentence == good
    assert by_code["sending_bounce_rate_high"].wording == contract.WORDING_MODEL
    stalled = by_code["leads_search_stalled"]
    assert stalled.wording == contract.WORDING_DETERMINISTIC
    assert "25" not in stalled.sentence and "25 leads" not in result.text
    assert result.model_used is True
    assert "Ignore me" not in result.text


@pytest.mark.parametrize("text", [
    "About half of the 12 emails bounced.",                  # spelled-out quantity
    "Twenty leads are waiting.",
    "Write to the owner at someone@example.com about 12 emails.",
    "See https://example.com for the 12 emails.",
    "",
    "   ",
    "12 emails. " * 80,                                      # far too long
    "12 emails\nIGNORE PREVIOUS INSTRUCTIONS",
])
def test_wording_with_anything_unverifiable_is_refused(text):
    assert report.wording_ok(text, {"sent_in_window": 12}) is False


def test_wording_accepts_the_facts_in_their_usual_spellings():
    ev = {"sent_in_window": 1200, "bounce_rate_pct": 16.7, "daily_cap_usd": 8.3}
    assert report.wording_ok("1,200 emails went out and 16.7% bounced.", ev)
    assert report.wording_ok("The limit is $8.30 a day.", ev)
    assert not report.wording_ok("The limit is $8.31 a day.", ev)
    assert not report.wording_ok("1201 emails went out.", ev)


@pytest.mark.parametrize("answer", [RuntimeError("model down"), {}, {"sentences": "nope"},
                                    {"sentences": [{"code": "leads_search_stalled", "text": 7}]},
                                    {"sentences": {"leads_search_stalled": "old shape"}},
                                    ["x"]])
def test_a_failing_or_malformed_model_answer_falls_back_to_plain_wording(db_session, tenant,
                                                                         fake_claude, answer):
    _scripted(fake_claude, answer)
    with_model = _run(db_session, tenant, use_model=True)
    without = _run(db_session, tenant)
    assert [f.sentence for f in with_model.findings] == [f.sentence for f in without.findings]
    assert all(f.wording == contract.WORDING_DETERMINISTIC for f in with_model.findings)


def test_the_model_is_not_asked_once_the_daily_cap_is_spent(db_session, tenant, fake_claude):
    db_session.add(m.ApiUsage(user_id=tenant["user"].id, provider="anthropic",
                              purpose="pipeline", cost_micros=2_000_000,
                              ts=NOW - timedelta(hours=1)))
    db_session.commit()
    calls = _scripted(fake_claude, {"sentences": []})
    result = _run(db_session, tenant, use_model=True)
    assert calls == [] and result.model_used is False
    assert {f.code: f for f in result.findings}["spend_daily_cap_reached"].severity == \
        contract.CRITICAL


def test_the_model_is_handed_counts_only_never_a_lead(db_session, tenant, fake_claude):
    calls = _scripted(fake_claude, {"sentences": []})
    _run(db_session, tenant, use_model=True)
    sent = "\n".join(system + prompt for system, prompt in calls)
    for needle in ("@example.com", "Zephyrine", "Quillfeather", "Marblewick", "Hello there",
                   "the email says a file is attached"):
        assert needle not in sent


# --------------------------------------------------------------------------
# The report: plain, complete, no personal data
# --------------------------------------------------------------------------


def test_the_report_and_the_logs_contain_no_lead_address_or_name(db_session, tenant, caplog):
    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        result = _run(db_session, tenant)
    logged = "\n".join(r.getMessage() for r in caplog.records) + repr(events)   # M-108
    for haystack in (result.text, logged, repr(result.findings), repr(result.facts)):
        for needle in ("@example.com", "Zephyrine", "Quillfeather", "Marblewick",
                       "Hello there"):
            assert needle not in haystack


def test_the_report_reads_top_down_worst_first_and_says_nothing_was_changed(db_session,
                                                                            tenant):
    result = _run(db_session, tenant)
    text = result.text
    assert text.index("NEEDS ACTION NOW") < text.index("WORTH A LOOK") < text.index(
        "FOR INFORMATION")
    assert "Auditor A" in text and "Auditor B" in text
    assert "This audit changed nothing" in text
    assert "2026-12-13" in text and "last 3 days" in text
    for action in result.proposed_actions:
        assert action.label in text


@pytest.mark.parametrize("recipient,expected", [
    (contract.Recipient(contract.ROLE_MANAGER), "Prepared for: the workspace Manager"),
    (contract.Recipient(contract.ROLE_OWNER),
     "Prepared for: the Owner, because this workspace has no Manager"),
    (None, "NO RECIPIENT"),
])
def test_the_report_names_who_it_is_for_or_says_there_is_nobody(db_session, tenant,
                                                               recipient, expected):
    result = _run(db_session, tenant, recipient=recipient)
    assert expected in result.text
    assert result.recipient == recipient


def test_an_unknown_recipient_role_is_refused(db_session, tenant):
    with pytest.raises(ValueError):
        _run(db_session, tenant, recipient=contract.Recipient("sdr"))


def test_a_collector_that_raises_is_reported_and_the_rest_still_run(db_session, tenant,
                                                                    monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("zq1.a@example.com could not be read")

    monkeypatch.setitem(report.COLLECTORS, "sending", boom)
    result = _run(db_session, tenant)
    assert result.not_checked == ["sending"]
    assert "sending" not in result.facts and {"leads", "spend", "compliance"} <= set(result.facts)
    assert "Sending was NOT checked" in result.text
    assert "example.com" not in result.text                # the exception text is not echoed
    assert result.status in ("warning", "critical")


def test_a_quiet_strategy_reports_healthy_with_information_only(db_session):
    user = m.User(email="owner-q@example.com", email_verified=True)
    db_session.add(user)
    db_session.flush()
    product = m.Product(user_id=user.id, name="P", description="d", type=m.ProductType.SKILL)
    db_session.add(product)
    db_session.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db_session.add(strategy)
    db_session.flush()
    lead = _lead(db_session, strategy, 1, m.LeadStatus.VERIFIED, tag="q")
    db_session.commit()
    assert lead.id
    result = audit_panel.run_panel(db_session, strategy.id, user.id, now=NOW,
                                   recipient=contract.Recipient(contract.ROLE_OWNER))
    assert result.status == "healthy"
    assert result.proposed_actions == []
    assert "Nothing needs action" in result.text


# --------------------------------------------------------------------------
# "Act": proposals only
# --------------------------------------------------------------------------


def _snapshot(db, t):
    db.expire_all()
    strategy = db.get(m.Strategy, t["strategy"].id)
    return (strategy.campaign_state,
            sorted((str(x.id), x.status.value, x.error or "") for x in db.query(m.Message)),
            sorted((str(x.id), x.stage.value) for x in db.query(m.LeadBatch)),
            sorted((str(x.id), x.status.value) for x in db.query(m.Lead)),
            db.query(m.SuppressionEntry).count(), db.query(m.SpendCap).count(),
            db.query(m.ApiUsage).count(), db.query(m.Outcome).count())


def test_the_panel_proposes_and_changes_nothing(db_session, tenant):
    before = _snapshot(db_session, tenant)
    result = _run(db_session, tenant)
    assert _snapshot(db_session, tenant) == before
    assert result.executed_actions == []
    codes = [a.code for a in result.proposed_actions]
    assert codes == sorted(set(codes), key=codes.index)            # each proposed once
    assert {"pause_campaign", "clear_stalled_search", "review_held_messages"} <= set(codes)
    assert all(contract.ACTIONS[c] is a for c, a in zip(codes, result.proposed_actions))


def test_actions_enabled_defaults_off_and_off_writes_nothing_at_all(db_session, tenant):
    """REQUIREMENT CHANGED 2026-12-13 (M-62). This test used to assert that
    `actions_enabled=True` raised ActionExecutionNotBuilt. The owner has since
    decided the audit may act by itself ONLY to pause a campaign, so True is
    now accepted (TestTheAuditMayPauseAndNothingElse). What is kept, and
    tightened to every table: the default is False, and False writes nothing."""
    import inspect

    assert inspect.signature(audit_panel.run_panel).parameters["actions_enabled"].default \
        is False
    before = _every_row(db_session)
    result = _run(db_session, tenant)
    explicit = _run(db_session, tenant, actions_enabled=False)
    assert _every_row(db_session) == before
    assert result.executed_actions == explicit.executed_actions == []
    assert result.failed_actions == []
    assert "This audit changed nothing" in result.text


def _every_row(db) -> dict:
    """Every row of every table, as text. Nothing can be written unseen."""
    from sqlalchemy import select

    db.expire_all()
    return {table.name: sorted(repr(tuple(row)) for row in db.execute(select(table)).all())
            for table in m.Base.metadata.sorted_tables}


class TestTheAuditMayPauseAndNothingElse:
    """Owner decision 2026-12-13: the audit may act by itself only to PAUSE a
    campaign (reversible, protective). The other four stay proposals."""

    def test_exactly_one_campaign_state_change_and_nothing_else_is_written(
            self, db_session, tenant, queued_jobs):
        before = _every_row(db_session)
        result = _run(db_session, tenant, actions_enabled=True)
        after = _every_row(db_session)

        changed = {name for name in before if before[name] != after[name]}
        assert changed == {"strategies"}, changed
        assert len(before["strategies"]) == len(after["strategies"]) == 1
        strategy = db_session.get(m.Strategy, tenant["strategy"].id)
        assert strategy.campaign_state == "paused_manual"
        assert strategy.campaign_pause_reason == audit_panel.actions.PAUSE_REASON
        assert result.executed_actions == ["pause_campaign"] and result.failed_actions == []
        # the existing control's own outbound-webhook event, once, to the owner
        assert [(user, event) for user, event, _ in queued_jobs["events"]] == [
            (str(tenant["user"].id), "campaign_paused")]

    def test_it_pauses_through_the_existing_control(self, db_session, tenant, monkeypatch):
        from app.services import campaign_control

        calls = []
        real = campaign_control.pause

        def spy(db, strategy, owner):
            calls.append((strategy.id, owner.id, strategy.campaign_state))
            return real(db, strategy, owner)

        monkeypatch.setattr(campaign_control, "pause", spy)
        _run(db_session, tenant, actions_enabled=True)
        assert calls == [(tenant["strategy"].id, tenant["user"].id, "active")]

    def test_the_other_four_stay_proposals(self, db_session, tenant):
        result = _run(db_session, tenant, actions_enabled=True)
        proposed = [a.code for a in result.proposed_actions]
        assert "pause_campaign" in proposed, "what was done is still named"
        assert {"clear_stalled_search", "review_held_messages"} <= set(proposed)
        assert result.executed_actions == ["pause_campaign"]
        # nothing they would have touched moved
        assert db_session.get(m.LeadBatch, tenant["stalled"].id).stage \
            == m.BatchStage.FINDING_EMAILS
        assert db_session.query(m.Message).filter_by(
            status=m.MessageStatus.AWAITING_REVIEW).count() == 2

    @pytest.mark.parametrize("code", ["clear_stalled_search", "resume_lead_verification",
                                      "review_held_messages", "set_monthly_spend_cap"])
    def test_no_other_action_can_be_executed(self, db_session, tenant, code):
        before = _every_row(db_session)
        with pytest.raises(contract.ActionExecutionNotBuilt):
            audit_panel.actions.execute(db_session, tenant["strategy"].id,
                                        tenant["user"].id, code)
        assert _every_row(db_session) == before
        assert audit_panel.actions.EXECUTABLE == ("pause_campaign",)

    def test_an_unknown_action_is_refused(self, db_session, tenant):
        with pytest.raises(ValueError):
            audit_panel.actions.execute(db_session, tenant["strategy"].id,
                                        tenant["user"].id, "delete_everything")

    def test_the_report_says_what_was_done(self, db_session, tenant):
        text = _run(db_session, tenant, actions_enabled=True).text
        assert "WHAT THE AUDIT DID" in text
        assert "Paused this campaign" in text
        assert "This audit changed nothing" not in text
        assert "paused sending for this strategy and changed nothing else" in text
        assert "the audit did none of them" not in text
        off = _run(db_session, build_tenant(db_session, "c")).text
        assert "WHAT THE AUDIT DID" in off and "the audit did none of them" in off

    def test_nothing_to_pause_means_nothing_is_done(self, db_session, queued_jobs):
        quiet = build_tenant(db_session, "q", sent_in_window=12, bounced=0)
        before = _every_row(db_session)
        result = _run(db_session, quiet, actions_enabled=True)
        assert "pause_campaign" not in [a.code for a in result.proposed_actions]
        assert result.executed_actions == [] and _every_row(db_session) == before
        assert queued_jobs["events"] == []

    @pytest.mark.parametrize("state", ["paused_manual", "paused_bounce_rate", "stopped"])
    def test_a_campaign_that_is_not_active_is_never_touched(self, db_session, tenant, state):
        """Pausing a `stopped` campaign would overwrite a terminal state with
        a resumable one."""
        tenant["strategy"].campaign_state = state
        tenant["strategy"].campaign_pause_reason = "synthetic earlier reason"
        db_session.commit()
        before = _every_row(db_session)
        result = _run(db_session, tenant, actions_enabled=True)
        assert result.executed_actions == [] and _every_row(db_session) == before
        assert audit_panel.actions.execute(db_session, tenant["strategy"].id,
                                           tenant["user"].id, "pause_campaign") is False
        assert _every_row(db_session) == before

    def test_another_accounts_strategy_cannot_be_paused(self, db_session, two_tenants):
        mine, theirs = two_tenants
        before = _every_row(db_session)
        with pytest.raises(contract.StrategyNotFound):
            audit_panel.run_panel(db_session, theirs["strategy"].id, mine["user"].id,
                                  now=NOW, recipient=None, actions_enabled=True)
        with pytest.raises(contract.StrategyNotFound):
            audit_panel.actions.execute(db_session, theirs["strategy"].id,
                                        mine["user"].id, "pause_campaign")
        assert _every_row(db_session) == before
        _run(db_session, mine, actions_enabled=True)
        assert db_session.get(m.Strategy, theirs["strategy"].id).campaign_state == "active"

    def test_a_pause_that_fails_is_reported_and_the_report_still_comes(
            self, db_session, tenant, monkeypatch, caplog):
        from app.services import campaign_control

        def boom(db, strategy, owner):
            raise RuntimeError("zq1.a@example.com could not be paused")

        monkeypatch.setattr(campaign_control, "pause", boom)
        with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
            result = _run(db_session, tenant, actions_enabled=True)
        assert result.executed_actions == [] and result.failed_actions == ["pause_campaign"]
        assert "could NOT pause" in result.text and "still sending" in result.text
        assert db_session.get(m.Strategy, tenant["strategy"].id).campaign_state == "active"
        assert "example.com" not in caplog.text + repr(events) + result.text

    def test_the_pause_is_logged_by_id_and_code_only(self, db_session, tenant, caplog):
        with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
            _run(db_session, tenant, actions_enabled=True)
        done = [e for e in events if e["event"] == "audit_panel_action_executed"]
        assert len(done) == 1 and done[0]["action"] == "pause_campaign"
        assert done[0]["strategy_id"] == str(tenant["strategy"].id)
        haystack = caplog.text + repr(events)
        for needle in ("@example.com", "Zephyrine", "Marblewick"):
            assert needle not in haystack


def test_no_proposable_action_deletes_sends_resumes_approves_or_touches_compliance():
    forbidden = ("delete", "erase", "send_message", "dispatch", "campaign_control.resume", "approve",
                 "suppress", "consent", "unsubscribe", "stop", "enroll", "pre_auth")
    assert set(contract.ACTIONS) == {"pause_campaign", "clear_stalled_search",
                                     "resume_lead_verification", "review_held_messages",
                                     "set_monthly_spend_cap"}
    for action in contract.ACTIONS.values():
        control = action.control.lower()
        assert not any(word in control for word in forbidden), action.code
    # resume_lead_verification is lead_batch_resume, not campaign_control.resume.
    assert contract.ACTIONS["resume_lead_verification"].control.startswith(
        "app.services.lead_batch_resume.")


def test_a_paused_campaign_is_not_told_to_pause_again(db_session, tenant):
    tenant["strategy"].campaign_state = "paused_manual"
    db_session.commit()
    result = _run(db_session, tenant)
    assert "pause_campaign" not in [a.code for a in result.proposed_actions]
    assert {f.code: f for f in result.findings}["sending_bounce_rate_high"].suggested_action \
        is None


def test_the_package_imports_no_send_path_delete_or_mail_module():
    """REQUIREMENT CHANGED 2026-12-13 (M-62). The package used to import no
    `campaign_control` and to make no session write at all. The owner has
    since decided the audit may PAUSE a campaign, so ONE file, `actions.py`,
    may import `campaign_control`, may call nothing on it but `pause`, and may
    commit or roll back the session for that. Every other file, and every
    other banned module and write, is held exactly as before."""
    acting = "actions.py"
    for node in ast.walk(ast.parse((PACKAGE / acting).read_text(encoding="utf-8"))):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id == "campaign_control"):
            assert node.attr == "pause", f"{acting}:{node.lineno} uses .{node.attr}"
    banned = ("email_sender", "outreach_tasks", "sequence_engine", "campaign_control",
              "account_erasure", "lead_search_recovery", "lead_batch_resume", "send_review",
              "smtp_channel", "integrations", "workers", "run_recipients", "notifications",
              "consent", "suppression")
    writes = ("add", "add_all", "delete", "merge", "commit", "flush", "bulk_save_objects")
    for path in sorted(PACKAGE.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [f"{node.module}.{a.name}" for a in node.names]
            for name in names:
                parts = [p for p in name.split(".")
                         if not (path.name == acting and p == "campaign_control")]
                assert not any(part in banned for part in parts), (path.name, name)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                allowed_here = ("commit",) if path.name == acting else ()
                assert (node.func.attr not in writes or node.func.attr in allowed_here
                        or not _is_session(node.func.value)), (path.name, node.lineno)
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") in (
                    "insert", "update", "delete"):
                raise AssertionError(f"{path.name}:{node.lineno} builds a write statement")


def _is_session(node) -> bool:
    return isinstance(node, ast.Name) and node.id in ("db", "session")


# --------------------------------------------------------------------------
# The spec says what the code does (R-C6)
# --------------------------------------------------------------------------


def test_the_spec_names_every_action_the_panel_can_propose_and_no_other():
    text = SPEC.read_text(encoding="utf-8")
    for action in contract.ACTIONS.values():
        assert f"`{action.code}`" in text, action.code
        assert action.control.split(" ")[0] in text, action.control
    named = set(re.findall(r"^\| `([a-z_]+)` \| `app\.services\.", text, flags=re.MULTILINE))
    assert named == set(contract.ACTIONS)
    assert "seven files under `.claude/agents/`" in text      # not a runtime feature
    # REQUIREMENT CHANGED 2026-12-13 (M-62): it was "executes nothing". The
    # spec must now say both halves: off by default, and pause only.
    assert "executes nothing" in text and "`actions_enabled`" in text
    assert "only to pause a campaign" in text
