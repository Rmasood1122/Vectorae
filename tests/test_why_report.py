"""GET /why: every reason is known, counted once, and matches its own list.

A wrong number here does not throw, it tells an owner a wrong story about their
mail. So every group is counted against hand-placed rows with pinned times
(M-69), a second account's rows sit beside them (R-C4), and the reasons the code
writes are read out of the SOURCE, so a new one without an entry fails here.
"""

from __future__ import annotations

import ast
import importlib
import itertools
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import event as sa_event

from app.db import models as m
from app.services import lead_recovery, sequence_completion, sequence_engine, workspaces
from app.services import unsubscribe_events as events
from app.services import why_reasons as why
from app.services import why_report
from tests.conftest import auth_headers

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
S = m.MessageStatus
_serial = itertools.count(1)


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(why_report, "_now", lambda: NOW)


def ago(**kw) -> datetime:
    return NOW - timedelta(**kw)


def account(db, email: str) -> m.User:
    user = m.User(email=email, email_verified=True)
    db.add(user)
    db.commit()
    return user


def campaign(db, user, *, state="active", why_paused=None, seq_status=m.SequenceStatus.ACTIVE):
    product = m.Product(user_id=user.id, name="P", description="synthetic",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          campaign_state=state, campaign_pause_reason=why_paused)
    db.add(strategy)
    db.flush()
    seq = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL, name="S",
                     status=seq_status)
    db.add(seq)
    db.commit()
    return seq


def lead(db, seq, **kw) -> m.Lead:
    n = next(_serial)
    at = kw.pop("at", ago(days=2))
    row = m.Lead(**{"strategy_id": seq.strategy_id, "source": "manual", "external_id": f"w{n}",
                    "full_name": f"Synthetic {n}", "company": f"Company {n}",
                    "email": f"why{n}@example.com", "status": m.LeadStatus.CONTACTED,
                    "created_at": at, "updated_at": at, **kw})
    db.add(row)
    db.flush()
    return row


def message(db, seq, person=None, **kw) -> m.Message:
    person = person or lead(db, seq)
    at = kw.pop("at", ago(days=1))
    row = m.Message(**{"sequence_id": seq.id, "lead_id": person.id, "channel": seq.channel,
                       "step_no": 1, "template": "b", "subject": "Hello", "status": S.SENT,
                       "created_at": at, "updated_at": at, **kw})
    db.add(row)
    db.flush()
    return row


def outcome(db, person, kind, *, ts=None, message_id=None, channel="email", **meta):
    db.add(m.Outcome(lead_id=person.id, strategy_id=person.strategy_id, event=kind,
                     channel=channel, ts=ts or ago(days=1), message_id=message_id,
                     meta_json=meta or None))
    db.flush()


def used(db, user, person, verdict, method, *, at=None, reasons=(), family=None):
    db.add(m.UnsubscribeEvent(user_id=user.id, lead_id=person.id, verdict=verdict,
                              method=method, reasons_json=list(reasons), agent_family=family,
                              created_at=at or ago(days=1)))
    db.flush()


def why_of(client, days="30") -> dict:
    answer = client.get("/why", params={"days": days})
    assert answer.status_code == 200, answer.text
    return answer.json()


def group(body: dict, key: str) -> dict:
    return next(g for g in body["groups"] if g["key"] == key)


def codes(body: dict, key: str) -> dict:
    return {r["code"]: r["count"] for r in group(body, key)["reasons"]}


def items(client, **params) -> dict:
    answer = client.get("/why/items", params=params)
    assert answer.status_code == 200, answer.text
    return answer.json()


# --------------------------------------------------------------------------
# Unsent
# --------------------------------------------------------------------------


def test_mail_waiting_for_its_time_is_not_unsent(client, db_session, test_user):
    seq = campaign(db_session, test_user)
    message(db_session, seq, status=S.SCHEDULED, scheduled_at=NOW + timedelta(days=2))
    message(db_session, seq, status=S.SCHEDULED, scheduled_at=ago(minutes=20))   # next sweep
    paused = campaign(db_session, test_user, state="paused_manual")
    message(db_session, paused, status=S.SCHEDULED, scheduled_at=NOW + timedelta(days=2))
    message(db_session, seq, status=S.SENT, sent_at=ago(days=1))
    db_session.commit()
    assert group(why_of(client), "unsent") == {"key": "unsent", "total": 0, "reasons": []}


def test_every_unsent_state_has_its_own_reason(client, db_session, test_user):
    db = db_session
    seq = campaign(db, test_user)
    late = {"status": S.SCHEDULED, "scheduled_at": ago(hours=5)}
    message(db, seq, status=S.FAILED, error="generated copy is not an email (refusal): x")
    message(db, seq, status=S.CANCELLED, error="enrollment stopped: replied_interested")
    message(db, seq, status=S.SKIPPED, error="skipped_no_optin")
    message(db, seq, status=S.NEEDS_TEMPLATE, error="24h customer-service window closed before")
    message(db, seq, status=S.AWAITING_REVIEW, scheduled_at=ago(days=90))   # stuck NOW
    message(db, seq, status=S.REJECTED_DOWNSTREAM, sent_at=ago(days=1))
    message(db, seq, status=S.SENDING, at=ago(hours=3))
    message(db, seq, **late)
    message(db, seq, status=S.SCHEDULED, scheduled_at=NOW + timedelta(days=1),
            error="daily sending limit: used up")
    message(db, seq, status=S.SCHEDULED, scheduled_at=NOW + timedelta(days=1),
            error="unsubscribe_check_failed: status 500")
    for state, reason, code in (("paused_manual", None, "campaign_paused_manual"),
                                ("paused_manual", "paused by the strategy audit",
                                 "campaign_paused_audit"),
                                ("paused_new_thing", "x", "campaign_paused_other")):
        message(db, campaign(db, test_user, state=state, why_paused=reason),
                error="daily sending limit: an older try", **late)
    message(db, campaign(db, test_user, seq_status=m.SequenceStatus.PAUSED), **late)
    away = message(db, seq, **late)
    db.add(m.SequenceEnrollment(sequence_id=seq.id, lead_id=away.lead_id,
                                status=m.EnrollmentStatus.PAUSED))
    db.commit()
    assert codes(why_of(client), "unsent") == dict.fromkeys((
        "copy_not_an_email", "lead_replied", "no_whatsapp_opt_in", "whatsapp_window_closed",
        "awaiting_review", "receiver_refused_sender", "send_interrupted", "overdue",
        "mailbox_limit", "unsubscribe_check_failed", "campaign_paused_manual",
        "campaign_paused_audit", "campaign_paused_other", "sequence_paused", "lead_paused"), 1)


def test_a_bare_stop_takes_its_reason_from_the_enrollment(client, db_session, test_user):
    seq = campaign(db_session, test_user)
    msg = message(db_session, seq, status=S.CANCELLED, error="enrollment stopped")
    db_session.add(m.SequenceEnrollment(sequence_id=seq.id, lead_id=msg.lead_id,
                                        status=m.EnrollmentStatus.STOPPED,
                                        stop_reason="meeting_booked"))
    message(db_session, seq, status=S.CANCELLED, error="enrollment stopped")   # no enrollment
    db_session.commit()
    assert codes(why_of(client), "unsent") == {"meeting_booked": 1, "other": 1}


def test_unknown_text_is_shown_not_dropped(client, db_session, test_user):
    seq = campaign(db_session, test_user)
    message(db_session, seq, status=S.FAILED,
            error="zorp\x07 failure\n\nfor someone@example.com " + "y" * 500)
    message(db_session, seq, status=S.FAILED, error=None)
    db_session.commit()
    body = why_of(client)
    assert codes(body, "unsent") == {"other": 2} and body["unexplained_total"] == 2
    details = [i["detail"] for i in items(client, group="unsent", reason="other")["items"]]
    shown = next(d for d in details if d.startswith("zorp"))
    assert shown.startswith("zorp failure for [email] yyy") and len(shown) <= 300
    assert why_report.NO_REASON in details


def _sample(rule: why.Rule):
    status = S(rule.statuses[0]) if rule.statuses else S.CANCELLED
    if rule.statuses == ("scheduled",):
        return
    for text in (*(p + "zzz" for p in rule.prefixes), *rule.exact,
                 *(f"q {c} q" for c in rule.contains)):
        yield text, status


def test_the_database_and_python_choose_the_same_reason(client, db_session, test_user):
    """Every rule, run as SQL: a rule the database reads differently would put
    an item under one heading and count it under another."""
    seq = campaign(db_session, test_user)
    expected = {}
    for text, status in {s for rule in why.MESSAGE_RULES for s in _sample(rule)}:
        row = message(db_session, seq, status=status, error=text)
        expected[str(row.id)] = why.message_reason(text, status.value)
    db_session.commit()
    assert len(expected) > 100
    got = {}
    for offset in range(0, len(expected) + 100, 100):
        page = items(client, group="unsent", limit=100, offset=offset)
        assert page["total"] == len(expected)
        got.update({i["message_id"]: i["reason"] for i in page["items"]})
    assert got == expected


# --------------------------------------------------------------------------
# Bounced, dropped
# --------------------------------------------------------------------------


def _notice_mail(db, person, body, message_id=None):
    db.add(m.InboundReply(lead_id=person.id, message_id=message_id, classification="bounce",
                          from_address="mailer-daemon@example.com", body=body,
                          received_at=ago(hours=5)))
    db.flush()


def test_bounces_say_why_and_a_loose_notice_counts_once(client, db_session, test_user):
    db, seq = db_session, campaign(db_session, test_user)
    for body in ("550 5.7.708 Service unavailable, sender refused",
                 "550 5.1.1 user unknown", "552 5.2.2 mailbox full", "something else"):
        msg = message(db, seq, status=S.BOUNCED, sent_at=ago(days=1))
        _notice_mail(db, m_lead(db, msg), body, msg.id)
        outcome(db, m_lead(db, msg), m.OutcomeEvent.BOUNCED, message_id=msg.id)
    # The notice named the person, not the email: the email still says `sent`.
    loose = message(db, seq, status=S.SENT, sent_at=ago(days=1))
    outcome(db, m_lead(db, loose), m.OutcomeEvent.BOUNCED)
    outcome(db, m_lead(db, loose), m.OutcomeEvent.BOUNCED)
    # Both: the email itself is the item, never a second one for the lead.
    both = message(db, seq, status=S.BOUNCED, sent_at=ago(days=1))
    outcome(db, m_lead(db, both), m.OutcomeEvent.BOUNCED)
    db.commit()
    body = why_of(client)
    assert codes(body, "bounced") == {
        "bounce_sender_refused": 1, "bounce_bad_address": 1, "bounce_mailbox_full": 1,
        "bounce_unspecified": 3}
    listed = items(client, group="bounced")["items"]
    assert [i["lead_id"] for i in listed if i["message_id"] is None] == [str(loose.lead_id)]


def test_a_notice_on_an_old_email_does_not_hide_a_later_bounce(client, db_session, test_user):
    """The later return names the person only. It belongs to the last email that
    went out before it, and nobody has explained that one."""
    db, seq = db_session, campaign(db_session, test_user)
    old = message(db, seq, status=S.BOUNCED, sent_at=ago(days=9))
    person = m_lead(db, old)
    new = message(db, seq, person, step_no=2, sent_at=ago(days=2))
    outcome(db, person, m.OutcomeEvent.BOUNCED, ts=ago(days=8))      # about the old one
    db.commit()
    assert group(why_of(client), "bounced")["total"] == 1
    explained = client.post("/delivery-notices", json={
        "title": "Blocked", "note": "Fixed.", "cause": "sender_blocked",
        "message_ids": [str(old.id)], "dry_run": False})
    assert explained.status_code in (200, 201), explained.text
    assert group(why_of(client), "bounced")["total"] == 0

    outcome(db, person, m.OutcomeEvent.BOUNCED, ts=ago(days=1))
    outcome(db, person, m.OutcomeEvent.BOUNCED, ts=ago(hours=20))
    db.commit()
    assert group(why_of(client), "bounced")["total"] == 1
    row, = items(client, group="bounced")["items"]
    assert (row["lead_id"], row["message_id"], row["status"]) == (str(person.id), None, None)
    # Explaining the later one too hides it again.
    client.post("/delivery-notices", json={
        "title": "Again", "note": "Fixed.", "cause": "other",
        "message_ids": [str(new.id)], "dry_run": False})
    assert group(why_of(client), "bounced")["total"] == 0


def test_an_item_says_what_state_its_email_is_in(client, db_session, test_user):
    """So a screen offers a notice only where the server would accept one."""
    db, seq = db_session, campaign(db_session, test_user)
    rows = {str(message(db, seq, status=s, error="x").id): s.value
            for s in (S.FAILED, S.CANCELLED, S.SCHEDULED, S.AWAITING_REVIEW,
                      S.REJECTED_DOWNSTREAM)}
    db.commit()
    listed = items(client, group="unsent")["items"]
    assert {i["message_id"]: i["status"] for i in listed} == rows
    for message_id, status in rows.items():
        answer = client.post("/delivery-notices", json={
            "title": "T", "note": "N", "cause": "other", "message_ids": [message_id],
            "dry_run": True})
        assert (answer.status_code < 400) == (status in {
            s.value for s in why_report.NOTICE_STATUSES}), status


@pytest.mark.parametrize("reasons,verdict,code", [
    (["click_confirm"], events.HUMAN, "click_confirm"),
    (["no_script"], events.UNVERIFIED, "no_script"),
    (["no_script"], events.HUMAN, "no_script"),          # recorded before 2026-12-28
    ([], events.UNVERIFIED, "unverified"),
    ([], events.HUMAN, "human"),
    (["click_confirm", "untrusted_event"], events.AUTOMATION_SUSPECTED, "automation_suspected"),
])
def test_an_opt_out_without_holding_is_its_own_reason(client, db_session, test_user, reasons,
                                                      verdict, code):
    seq = campaign(db_session, test_user)
    person = lead(db_session, seq, status=m.LeadStatus.UNSUBSCRIBED)
    used(db_session, test_user, person, verdict, events.PAGE, reasons=reasons)
    db_session.commit()
    assert codes(why_of(client), "unsubscribed") == {code: 1}
    assert why.REASONS[code].explanation


def m_lead(db, msg) -> m.Lead:
    return db.get(m.Lead, msg.lead_id)


def test_dropped_leads_say_why(client, db_session, test_user):
    db, seq = db_session, campaign(db_session, test_user)
    gone = {"status": m.LeadStatus.DROPPED}
    for reason in why.DROP_REASONS:
        lead(db, seq, enrichment_json={"dropped_reason": reason}, **gone)
    lead(db, seq, enrichment_json={"dropped_reason": "brand_new"}, **gone)
    lead(db, seq, enrichment_json={"gdpr_deleted": True}, **gone)
    lead(db, seq, enrichment_json={"verification": {"status": "undeliverable"}}, **gone)
    lead(db, seq, **gone)
    outcome(db, lead(db, seq, **gone), m.OutcomeEvent.BOUNCED)
    for stop in ("lead_removed_mcp", "lead_removed_do_not_call"):
        db.add(m.SequenceEnrollment(sequence_id=seq.id, lead_id=lead(db, seq, **gone).id,
                                    status=m.EnrollmentStatus.STOPPED, stop_reason=stop))
    lead(db, seq)                                     # not dropped
    lead(db, seq, at=ago(days=60), **gone)            # outside the window
    db.commit()
    body = why_of(client)
    assert codes(body, "dropped") == {
        **dict.fromkeys(why.DROP_REASONS.values(), 1), "other": 2, "dropped_erased": 1,
        "dropped_undeliverable": 1, "dropped_bounced": 1, "dropped_by_you": 1,
        "dropped_do_not_call": 1}
    assert group(why_of(client, "all"), "dropped")["total"] == group(body, "dropped")["total"] + 1
    assert {i["detail"] for i in items(client, group="dropped", reason="other")["items"]} == {
        "brand_new", why_report.NO_DROP_REASON}


# --------------------------------------------------------------------------
# Unsubscribed and blocked attempts
# --------------------------------------------------------------------------


def _opted_out(db, seq, source="link", *, after_send: timedelta | None = None, **meta):
    person = lead(db, seq)
    when = ago(days=1)
    if after_send is not None:
        message(db, seq, person, sent_at=when - after_send)
    outcome(db, person, m.OutcomeEvent.UNSUBSCRIBED, ts=when, source=source, **meta)
    return person


def test_an_old_opt_out_right_after_the_send_is_only_probably_a_scanner(
        client, db_session, test_user):
    db, seq = db_session, campaign(db_session, test_user)
    fast = _opted_out(db, seq, after_send=timedelta(seconds=119))
    _opted_out(db, seq, after_send=timedelta(seconds=121))
    _opted_out(db, seq)                                         # no send on record
    twice = _opted_out(db, seq, after_send=timedelta(seconds=30))
    outcome(db, twice, m.OutcomeEvent.UNSUBSCRIBED, ts=ago(hours=2), source="link")
    db.commit()
    body = why_of(client)
    assert codes(body, "unsubscribed") == {"unverified_scanner": 1, "unverified": 3}
    entry = next(r for r in group(body, "unsubscribed")["reasons"]
                 if r["code"] == "unverified_scanner")
    words = (entry["title"] + " " + entry["explanation"]).lower()
    assert "probably" in entry["title"].lower() and "cannot be sure" in words
    listed = items(client, group="unsubscribed", reason="unverified_scanner")["items"]
    assert [i["lead_id"] for i in listed] == [str(fast.id)]


def test_opt_outs_are_split_by_how_sure_we_are(client, db_session, test_user):
    db, seq = db_session, campaign(db_session, test_user)
    for verdict, method in ((events.HUMAN, events.PAGE), (events.MAIL_APP, events.ONE_CLICK),
                            (events.AUTOMATION_SUSPECTED, events.PAGE),
                            (events.UNVERIFIED, events.LEGACY_LINK)):
        used(db, test_user, _opted_out(db, seq), verdict, method)
    for source in ("reply", "whatsapp_stop", "call_stop_request", "manual", "carrier_pigeon"):
        _opted_out(db, seq, source)
    lead(db, seq, status=m.LeadStatus.UNSUBSCRIBED)             # moved by hand
    db.commit()
    assert codes(why_of(client), "unsubscribed") == {
        "human": 1, "mail_app": 1, "automation_suspected": 1, "unverified": 1, "reply": 2,
        "call": 1, "manual": 2, "other": 1}


def test_blocked_attempts_list_the_lead_until_it_is_honoured(client, db_session, test_user):
    db, seq = db_session, campaign(db_session, test_user)
    person = lead(db, seq)
    for hours in (5, 3):
        used(db, test_user, person, events.AUTOMATION_BLOCKED, events.PAGE,
             at=ago(hours=hours), reasons=["hold_too_short"], family="HeadlessChrome")
    used(db, test_user, lead(db, seq), events.PAGE_VIEWED, events.PAGE)     # decided nothing
    done = _opted_out(db, seq)
    used(db, test_user, done, events.AUTOMATION_BLOCKED, events.PAGE)       # opted out anyway
    db.commit()
    assert codes(why_of(client), "unsubscribe_attempts") == {"automation_blocked": 1}
    [item] = items(client, group="unsubscribe_attempts")["items"]
    assert item["lead_id"] == str(person.id)
    assert item["detail"] == "2 blocked attempts; HeadlessChrome; hold too short"

    path = f"/why/unsubscribe-attempts/{person.id}/honour"
    assert client.post(path).json() == {
        "lead_id": str(person.id), "unsubscribed": True, "already_unsubscribed": False}
    assert client.post(path).json()["already_unsubscribed"] is True
    from app.workers.lead_tasks import is_suppressed
    assert is_suppressed(db, email=person.email)
    assert db.query(m.Outcome).filter_by(
        lead_id=person.id, event=m.OutcomeEvent.UNSUBSCRIBED).count() == 1
    assert [(e.verdict, e.method) for e in db.query(m.UnsubscribeEvent).filter_by(
        lead_id=person.id).filter(m.UnsubscribeEvent.method == events.MANUAL)] == [
            (events.HUMAN, events.MANUAL)]
    body = why_of(client, "all")
    assert group(body, "unsubscribe_attempts")["total"] == 0
    assert codes(body, "unsubscribed") == {"manual": 1, "unverified": 1}


# --------------------------------------------------------------------------
# The report as a whole
# --------------------------------------------------------------------------


@pytest.fixture()
def mixed(db_session, test_user):
    """Some of everything for two accounts; the same rows for each."""
    other = account(db_session, "why-other@leadpilot.dev")
    out = {}
    for user in (test_user, other):
        db, seq = db_session, campaign(db_session, user)
        msg = message(db, seq, status=S.BOUNCED, sent_at=ago(days=1))
        message(db, seq, status=S.FAILED, error="mystery")
        message(db, seq, status=S.AWAITING_REVIEW, scheduled_at=ago(hours=1))
        lead(db, seq, status=m.LeadStatus.DROPPED,
             enrichment_json={"dropped_reason": "no_domain"})
        _opted_out(db, seq)
        blocked = lead(db, seq)
        used(db, user, blocked, events.AUTOMATION_BLOCKED, events.PAGE)
        out[user.id] = {"message": msg, "blocked": blocked}
    db_session.commit()
    return other, out


def test_reasons_add_up_and_match_their_lists(client, mixed):
    body = why_of(client)
    assert [g["key"] for g in body["groups"]] == list(why.GROUPS)
    assert {g["key"]: g["total"] for g in body["groups"]} == {
        "bounced": 1, "unsent": 2, "dropped": 1, "unsubscribed": 1, "unsubscribe_attempts": 1}
    assert body["unexplained_total"] == 1 and body["notices"] == []
    for g in body["groups"]:
        assert g["total"] == sum(r["count"] for r in g["reasons"])
        assert items(client, group=g["key"])["total"] == g["total"]
        for r in g["reasons"]:
            assert items(client, group=g["key"], reason=r["code"])["total"] == r["count"]
            assert r["title"] and r["explanation"]


def test_another_account_sees_none_of_it(client, db_session, mixed, test_user):
    other, rows = mixed
    mine, theirs = auth_headers(test_user), auth_headers(other)
    seen = {}
    for name, headers in (("mine", mine), ("theirs", theirs)):
        seen[name] = {i["lead_id"] for key in why.GROUPS
                      for i in client.get("/why/items", params={"group": key},
                                          headers=headers).json()["items"]}
    assert len(seen["mine"]) == len(seen["theirs"]) == 6
    assert not seen["mine"] & seen["theirs"]
    victim = rows[other.id]["blocked"]
    answer = client.post(f"/why/unsubscribe-attempts/{victim.id}/honour", headers=mine)
    unknown = client.post(f"/why/unsubscribe-attempts/{uuid.uuid4()}/honour", headers=mine)
    assert answer.status_code == unknown.status_code == 404
    assert answer.json() == unknown.json()
    assert db_session.query(m.SuppressionEntry).filter_by(email=victim.email).count() == 0


def test_a_viewer_reads_and_cannot_honour(client, db_session, mixed, test_user):
    ws = workspaces.personal_workspace(db_session, test_user)
    viewer = account(db_session, "why-viewer@leadpilot.dev")
    db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=viewer.id, role="viewer"))
    db_session.commit()
    headers = {**auth_headers(viewer), "X-Workspace-Id": str(ws.id)}
    body = client.get("/why", headers=headers)
    assert body.status_code == 200 and group(body.json(), "unsent")["total"] == 2
    blocked = mixed[1][test_user.id]["blocked"]
    path = f"/why/unsubscribe-attempts/{blocked.id}/honour"
    assert client.post(path, headers=headers).status_code == 403
    assert db_session.query(m.SuppressionEntry).count() == 0


@pytest.mark.parametrize("params", [
    {}, {"group": "bounced", "notice_id": str(uuid.uuid4())},
    {"group": "bounced", "reason": "no_such_reason"},
    {"notice_id": str(uuid.uuid4()), "reason": "other"}])
def test_an_unclear_selection_is_refused(client, params):
    answer = client.get("/why/items", params=params)
    assert answer.status_code == 422
    assert answer.json()["detail"]["error"] == "why_selection_invalid"


@pytest.mark.parametrize("path,params", [
    ("/why", {"days": "0"}), ("/why", {"days": "ever"}), ("/why", {"days": "366"}),
    ("/why/items", {"group": "nope"}), ("/why/items", {"group": "unsent", "limit": "101"})])
def test_bad_parameters_are_refused(client, path, params):
    assert client.get(path, params=params).status_code == 422


def test_pages_join_up_without_a_gap(client, db_session, test_user):
    seq = campaign(db_session, test_user)
    made = {str(message(db_session, seq, status=S.FAILED, error="x").id) for _ in range(7)}
    db_session.commit()
    pages = [items(client, group="unsent", limit=3, offset=o) for o in (0, 3, 6, 9)]
    assert [p["total"] for p in pages] == [7] * 4
    assert [len(p["items"]) for p in pages] == [3, 3, 1, 0]
    assert {i["message_id"] for p in pages for i in p["items"]} == made


def test_the_number_of_queries_does_not_grow(client, db_session, test_user, mixed):
    def count() -> tuple[int, int]:
        seen: list[str] = []
        bind = db_session.get_bind()

        def note(conn, cursor, statement, *rest):
            seen.append(statement)
        sa_event.listen(bind, "before_cursor_execute", note)
        try:
            why_report.report(db_session, test_user.id, "all")
            first = len(seen)
            why_report.items(db_session, test_user.id, group="unsubscribe_attempts", days="all")
        finally:
            sa_event.remove(bind, "before_cursor_execute", note)
        return first, len(seen) - first

    before = count()
    seq = campaign(db_session, test_user)
    for _ in range(25):
        message(db_session, seq, status=S.FAILED, error="x")
        used(db_session, test_user, lead(db_session, seq), events.AUTOMATION_BLOCKED,
             events.PAGE)
    db_session.commit()
    assert count() == before == (6, 3)


# --------------------------------------------------------------------------
# Structure: a reason the code writes and the catalogue does not know
# --------------------------------------------------------------------------


UNKNOWN = object()


def _modules():
    for path in sorted((ROOT / "app").rglob("*.py")):
        yield path, ast.parse(path.read_text(encoding="utf-8"))


class _Names:
    """What a name in this file means: the module's own names, and those
    imported inside a function (the send path imports most of them there)."""

    def __init__(self, path: Path, tree) -> None:
        self._module = _import(path)
        self._local = {alias.asname or alias.name: (node.module, alias.name)
                       for node in ast.walk(tree)
                       if isinstance(node, ast.ImportFrom) and node.module
                       for alias in node.names}

    def __getattr__(self, name: str):
        if hasattr(self._module, name) or name not in self._local:
            return getattr(self._module, name)
        source, original = self._local[name]
        module = importlib.import_module(source)
        return getattr(module, original) if hasattr(module, original) else \
            importlib.import_module(f"{source}.{original}")


def _value(node, module):
    """The text an expression starts with, or UNKNOWN when it begins with a
    value only known at run time."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.Name, ast.Attribute)):
        target = module
        for part in ast.unparse(node).split("."):
            if not hasattr(target, part):
                return UNKNOWN
            target = getattr(target, part)
        return target if isinstance(target, str) else UNKNOWN
    if isinstance(node, ast.JoinedStr):
        parts = [_value(p.value if isinstance(p, ast.FormattedValue) else p, module)
                 for p in node.values]
        if not parts or parts[0] is UNKNOWN:
            return UNKNOWN
        return "".join("zzz" if p is UNKNOWN else str(p) for p in parts)
    if isinstance(node, ast.Subscript):
        return _value(node.value, module)
    return UNKNOWN


def _import(path: Path):
    return importlib.import_module(".".join(path.relative_to(ROOT).with_suffix("").parts))


#: Assignments whose text is made elsewhere. Each was read, and its texts are
#: in the catalogue. A new line here means: read where the text comes from,
#: add its reasons, then add the line.
DYNAMIC_ERRORS = {
    ("app/api/webhooks_whatsapp.py", "'; '.join("),      # then BOUNCED: bounce_whatsapp
    ("app/services/champion_tracker.py", "_left_error(move)"),
    ("app/services/reply_copilot.py", "reason"),
    ("app/services/sequence_engine.py", "note"),         # "enrollment stopped: ..."
    ("app/services/sequence_engine.py", "reason"),       # skip_message, checked below
    ("app/workers/outreach_tasks.py", "ap_hold"),
    ("app/workers/outreach_tasks.py", "lead_hygiene.ERRORS["),    # tests/test_lead_hygiene.py
    ("app/workers/outreach_tasks.py", "before"),
    ("app/workers/outreach_tasks.py", "approval_hold.error"),
    ("app/workers/outreach_tasks.py", "first_touch_guard.error_text("),
    ("app/workers/outreach_tasks.py", "first_touch_guard.race_error_text("),
    ("app/workers/outreach_tasks.py", "result.error"),   # what the mail service said
    ("app/workers/outreach_tasks.py", "text"),            # "<exception>: ...", read as send_retry
    ("app/workers/outreach_tasks.py", 'f"{text} -- the mail service '),   # send_unconfirmed
    ("app/services/interrupted_sends.py", "f'{error} -- "),               # send_retry
    ("app/workers/outreach_tasks.py", "wait.reason"),     # contact_gap.ERROR_PREFIX + why
    ("app/workers/outreach_tasks.py", "reason"),         # _fail, checked below
}
_MESSAGE_NAMES = {"message", "msg", "touch", "local"}


def _error_writes(tree):
    """(value) of every `<message>.error = value` and bulk update of messages."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                parts = target.elts if isinstance(target, ast.Tuple) else [target]
                if any(isinstance(p, ast.Attribute) and p.attr == "error"
                       and isinstance(p.value, ast.Name) and p.value.id in _MESSAGE_NAMES
                       for p in parts):
                    values = [node.value]
                    if isinstance(node.value, ast.IfExp):
                        values = [node.value.body, node.value.orelse]
                    elif isinstance(node.value, ast.BoolOp):
                        values = node.value.values
                    yield from values
        elif isinstance(node, ast.Call):
            named = {k.arg: k.value for k in node.keywords}
            if "error" in named and "MessageStatus." in ast.unparse(
                    named.get("status", ast.Constant(None))):
                yield named["error"]
            if getattr(node.func, "id", None) == "_fail" and len(node.args) == 2 \
                    and str(getattr(node.args[0], "value", "")).startswith("failed_"):
                yield node.args[1]


def test_every_message_error_in_the_code_has_a_reason():
    checked, unknown, dynamic = 0, [], set()
    for path, tree in _modules():
        name = str(path.relative_to(ROOT))
        writes = list(_error_writes(tree))
        if not writes or name in ("app/services/spend_guard.py",
                                  "app/services/network_messages.py",       # LinkedIn drafts
                                  "app/services/email_network_messages.py"):
            continue
        module = _Names(path, tree)
        for node in writes:
            text = _value(node, module)
            if text is None:
                continue
            if text is UNKNOWN or not text:
                source = ast.unparse(node)
                known = [d for d in DYNAMIC_ERRORS if d[0] == name and source.startswith(d[1])]
                dynamic.update(known)
                if not known:
                    unknown.append(f"{name}:{node.lineno} {source[:80]}")
                continue
            checked += 1
            if text == why.STOPPED_TEXT:        # the reason is on the enrollment
                continue
            if {why.message_reason(t, s) for t in (text, text + "zzz")
                    for s in (None, "scheduled", "failed")} == {why.OTHER}:
                unknown.append(f"{name}:{node.lineno} {text!r}")
    assert unknown == [], "add these to app/services/why_reasons.py: " + "; ".join(unknown)
    assert checked > 35, "the scan stopped finding the assignments"
    assert dynamic == DYNAMIC_ERRORS, "stale lines in DYNAMIC_ERRORS"


def test_every_error_prefix_constant_has_a_reason():
    names = ("ERROR_PREFIX", "HOLD_PREFIX", "SEND_FAILED_PREFIX", "_POOL_DEFERRED")
    found = {}
    for path, tree in _modules():
        for node in tree.body:
            for target in getattr(node, "targets", []):
                if isinstance(target, ast.Name) and target.id.endswith(names):
                    found[f"{path.name}:{target.id}"] = getattr(_import(path), target.id)
    from app.services import send_holds
    for name in ("HOLD_PREFIXES", "SENDER_DEFERRAL_PREFIXES"):
        for prefix in getattr(send_holds, name):
            found[f"send_holds.{name}:{prefix}"] = prefix
    assert len(found) > 15
    missing = [name for name, prefix in found.items() if why.OTHER == why.message_reason(
        prefix + "zzz", "scheduled")]
    assert missing == []


def test_every_stop_and_skip_reason_has_an_entry():
    unknown, checked = [], 0
    stops = {"stop_enrollment", "stop_live_enrollments", "_stop_live_enrollments",
             "stop_for_status"}
    for path, tree in _modules():
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(
            n.func, "attr", getattr(n.func, "id", None)) in stops | {"skip_message"}]
        for call in calls:
            reason = next((k.value for k in call.keywords if k.arg == "reason"), None)
            text = UNKNOWN if reason is None else _value(reason, _Names(path, tree))
            if text is UNKNOWN or not text:
                continue
            checked += 1
            skipping = "skip_message" in ast.unparse(call.func)
            code = why.message_reason(text) if skipping else why.stop_reason(text)
            if code == why.OTHER:
                unknown.append(f"{path.name}:{call.lineno} {text!r}")
    assert unknown == [] and checked > 15
    # The vocabulary the engine itself recognises.
    assert [p for p, _ in sequence_completion._PREFIXES if why.stop_reason(p) == why.OTHER] == []


def test_every_drop_reason_is_named():
    assert set(why.DROP_REASONS) == set(lead_recovery.RECOVERABLE) | set(lead_recovery.TERMINAL)
    written = set()
    for path, tree in _modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and key.value == "dropped_reason":
                        for part in ([value.body, value.orelse]
                                     if isinstance(value, ast.IfExp) else [value]):
                            text = _value(part, _Names(path, tree))
                            if text is not UNKNOWN:
                                written.add(text)
    assert len(written) >= 5 and written <= set(why.DROP_REASONS)


def test_every_campaign_and_sequence_pause_is_named():
    states, pauses = set(), set()
    for path, tree in _modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Attribute) \
                    and node.targets[0].attr == "campaign_state":
                states.add(_value(node.value, _Names(path, tree)))
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == \
                    "_set_campaign_state":
                states.update(_value(a, _Names(path, tree)) for a in node.args[2:4])
    states.discard(UNKNOWN)
    assert states - {"active"} == set(why.CAMPAIGN_STATES)
    pauses = {s.value for s in sequence_engine.STOPPED_SEQUENCE_STATUSES}
    assert pauses == set(why.SEQUENCE_STATES)
    from app.services.audit_panel import actions
    assert actions.PAUSE_REASON == why.AUDIT_PAUSE_REASON


def test_every_opt_out_source_is_known():
    known = {why.LINK_SOURCE, *why.MANUAL_SOURCES, *why.CALL_SOURCES, *why.REPLY_SOURCES}
    sources = set()
    for path, tree in _modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(
                    node.func, "attr", getattr(node.func, "id", None)) == "unsubscribe_lead":
                for keyword in node.keywords:
                    if keyword.arg == "source":
                        sources.add(_value(keyword.value, _Names(path, tree)))
    assert len(sources) >= 6 and sources <= known


def test_reply_copilot_and_departure_texts_are_known():
    from app.services import reply_copilot
    for status in m.LeadStatus:
        text = reply_copilot.lead_status_block(m.Lead(status=status))
        assert text is None or why.message_reason(text) == "reply_draft_cancelled"
    archived = m.Lead(status=m.LeadStatus.REPLIED, engagement_state="archived")
    assert why.message_reason(reply_copilot.lead_status_block(archived)) == \
        "reply_draft_cancelled"
    source = (ROOT / "app/services/reply_copilot.py").read_text(encoding="utf-8")
    rule = next(r for r in why.MESSAGE_RULES if r.code == "reply_draft_cancelled")
    assert [t for t in rule.exact if t not in source] == []


def test_every_entry_is_used_and_every_rule_has_an_entry():
    rules = {r.code for r in (*why.STOP_RULES, *why.MESSAGE_RULES, *why.BOUNCE_RULES)}
    named = rules | set(why.DROP_REASONS.values()) | set(why.CAMPAIGN_STATES.values()) | set(
        why.SEQUENCE_STATES.values())
    source = (ROOT / "app/services/why_report.py").read_text(encoding="utf-8")
    named |= {code for code in why.REASONS if f'"{code}"' in source} | {why.OTHER}
    assert named == set(why.REASONS)
