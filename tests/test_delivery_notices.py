"""Delivery notices: the owner explains a group of emails that did not arrive.

The first test is the case it was built for. The rest hold the promise that
makes it safe: a notice changes REPORTING only, so the bounce-rate pause, the
leads and the suppression list are the same with and without it (R-L1), and no
account can see, select or change another's (R-C4).
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from structlog.testing import capture_logs

from app.db import models as m
from app.services import delivery_notices as notices
from app.services import sequence_engine, why_report, workspaces
from tests.conftest import auth_headers
from tests.test_why_report import (
    NOW, S, account, ago, campaign, codes, group, items, message, outcome, why_of,
)

BLOCKED = {"title": "Outlook blocked", "note": "Our Microsoft mailbox was blocked that week.",
           "cause": "sender_blocked"}


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(why_report, "_now", lambda: NOW)


def smtp(db, user, address, host, *, removed=False) -> str:
    row = m.CustomSmtpAccount(user_id=user.id, email_address=address, smtp_host=host,
                              smtp_username=address, is_active=not removed,
                              smtp_password_ciphertext=None if removed else "synthetic",
                              removed_at=ago(days=3) if removed else None)
    db.add(row)
    db.commit()
    return f"smtp:{row.id}"


def post(client, headers=None, **body):
    return client.post("/delivery-notices", json={**BLOCKED, "dry_run": False, **body},
                       headers=headers)


def week(**kw) -> dict:
    return {"sent_from": "2026-12-08", "sent_to": "2026-12-14", **kw}


def sent(db, seq, ref, *, at=datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc), status=S.SENT):
    return message(db, seq, sender_ref=ref, sent_at=at, status=status)


def saved(db) -> tuple[int, int]:
    return db.query(m.DeliveryNotice).count(), db.query(m.DeliveryNoticeMessage).count()


# --------------------------------------------------------------------------
# The case
# --------------------------------------------------------------------------


def test_eighty_seven_emails_from_a_blocked_microsoft_mailbox(client, db_session, test_user):
    db, seq = db_session, campaign(db_session, test_user)
    outlook = smtp(db, test_user, "sales@contoso.example.com", "smtp.office365.com",
                   removed=True)
    private = smtp(db, test_user, "sales@other.example.com", "mail.example.com")
    mail = [sent(db, seq, outlook) for _ in range(82)]
    mail += [sent(db, seq, outlook, status=S.BOUNCED) for _ in range(2)]
    mail += [sent(db, seq, outlook, status=S.REJECTED_DOWNSTREAM) for _ in range(3)]
    # A notice that named the person only: `sent`, with an outcome that has no email.
    outcome(db, db.get(m.Lead, mail[0].lead_id), m.OutcomeEvent.BOUNCED)
    sent(db, seq, outlook, at=datetime(2026, 12, 15, 0, 1, tzinfo=timezone.utc))   # next day
    sent(db, seq, private)
    real = sent(db, seq, private, status=S.BOUNCED)
    db.commit()
    before = why_of(client)
    assert group(before, "bounced")["total"] == 4      # 2 + the loose one + the real one

    chosen = {"filter": week(sending_host_contains="office365")}
    dry = post(client, dry_run=True, **chosen)
    assert dry.status_code == 200, dry.text
    assert (dry.json()["count"], dry.json()["matched"], dry.json()["notice"]) == (87, 87, None)
    assert dry.json()["message"] == "87 emails would be added."
    assert len(dry.json()["sample"]) == 10
    assert dry.json()["sample"][0]["mailbox"] == {
        "label": "sales@contoso.example.com (removed)", "kind": "smtp",
        "address": "sales@contoso.example.com", "host": "smtp.office365.com",
        "state": "removed"}
    assert saved(db) == (0, 0)                         # a dry run saves nothing

    made = post(client, **chosen).json()
    assert (made["count"], made["already_covered"]) == (87, 0)
    assert made["notice"]["cause"] == "sender_blocked" and made["notice"]["count"] == 87
    assert saved(db) == (1, 87)

    after = why_of(client)
    assert after["notices"] == [{"id": made["notice"]["id"], **BLOCKED, "count": 87}]
    listed = items(client, group="bounced")["items"]
    assert [i["message_id"] for i in listed] == [str(real.id)]
    assert "receiver_refused_sender" not in codes(after, "unsent")
    page = items(client, notice_id=made["notice"]["id"], limit=100)
    assert page["total"] == len(page["items"]) == 87
    assert {i["message_id"] for i in page["items"]} == {str(row.id) for row in mail}
    assert page["items"][0]["reason_title"] == "The other side blocked our mailbox"
    assert page["items"][0]["notice_id"] == made["notice"]["id"]

    again = post(client, **chosen).json()
    assert (again["count"], again["matched"], again["already_covered"]) == (0, 87, 87)
    assert again["notice"] is None
    assert again["message"] == "Nothing was added. 87 emails are already in a notice."
    assert saved(db) == (1, 87)


def test_a_notice_changes_reporting_only(client, db_session, test_user, monkeypatch):
    db, seq = db_session, campaign(db_session, test_user)
    monkeypatch.setattr(sequence_engine.settings, "bounce_min_sends", 5)
    ref = smtp(db, test_user, "a@contoso.example.com", "smtp.office365.com")
    rows = [sent(db, seq, ref) for _ in range(8)]
    rows += [sent(db, seq, ref, status=S.BOUNCED) for _ in range(2)]
    for row in rows[-2:]:
        person = db.get(m.Lead, row.lead_id)
        person.status = m.LeadStatus.DROPPED
        outcome(db, person, m.OutcomeEvent.BOUNCED, message_id=row.id)
    db.add(m.SuppressionEntry(email="kept@example.com", reason="unsubscribed_link"))
    db.commit()

    def state():
        db.expire_all()
        return ({r.id: (r.status, r.updated_at, r.error) for r in db.query(m.Message)},
                {r.id: (r.status, r.updated_at) for r in db.query(m.Lead)},
                db.query(m.Outcome).count(), db.query(m.SuppressionEntry).count(),
                db.get(m.Strategy, seq.strategy_id).campaign_state)

    before = state()
    assert post(client, filter=week()).json()["count"] == 10
    assert group(why_of(client), "bounced")["total"] == 0
    assert state() == before
    # The safety pause still sees 2 bounces in 10 emails and still pauses.
    assert sequence_engine.check_bounce_rate(db, db.get(m.Strategy, seq.strategy_id)) is True
    assert db.get(m.Strategy, seq.strategy_id).campaign_state == "paused_bounce_rate"


# --------------------------------------------------------------------------
# Which mailbox
# --------------------------------------------------------------------------


def test_mailboxes_are_found_and_labelled_even_when_gone(client, db_session, test_user):
    db, seq = db_session, campaign(db_session, test_user)
    live = m.Microsoft365Account(user_id=test_user.id, email_address="m@contoso.example.com",
                                 token_ciphertext="synthetic")
    db.add(live)
    db.commit()
    refs = {"live": f"ms365:{live.id}", "gone": f"ms365:{uuid.uuid4()}",
            "outlook": smtp(db, test_user, "o@contoso.example.com", "smtp-mail.outlook.com"),
            "gmail": str(uuid.uuid4()), "lost": f"smtp:{uuid.uuid4()}", "none": None,
            "own": smtp(db, test_user, "p@fabrikam.example.com", "mail.example.com")}
    ids = {str(sent(db, seq, ref).id): name for name, ref in refs.items()}
    db.commit()

    def found(**params) -> dict:
        answer = client.get("/delivery-notices/candidates", params=params)
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert body["total"] == len(body["items"])
        return {ids[i["message_id"]]: i["mailbox"] for i in body["items"]}

    everything = found()
    assert set(everything) == set(refs)
    assert everything["live"]["label"] == "m@contoso.example.com"
    assert (everything["gone"]["label"], everything["gone"]["state"]) == (
        "Microsoft 365 mailbox (disconnected, address not kept)", "disconnected")
    assert everything["gmail"]["label"].startswith("Gmail mailbox (disconnected")
    assert everything["lost"]["label"].startswith("Deleted mailbox")
    assert everything["none"]["state"] == "unknown"
    for word in ("microsoft", "Office365", "outlook"):
        assert set(found(sending_host_contains=word)) == {"live", "gone", "outlook"}
    assert set(found(sending_host_contains="gmail")) == {"gmail"}
    assert set(found(mailbox_domain="@contoso.example.com")) == {"live", "outlook"}
    assert set(found(mailbox_domain="contoso.example.com",
                     sending_host_contains="smtp-mail")) == {"outlook"}
    assert found(sending_host_contains="zoho") == {}


def test_candidates_leave_out_what_cannot_be_explained(client, db_session, test_user):
    db, seq = db_session, campaign(db_session, test_user)
    for status in (S.SCHEDULED, S.CANCELLED, S.AWAITING_REVIEW, S.SKIPPED):
        message(db, seq, status=status)
    message(db, seq, channel=m.ChannelType.WHATSAPP, sent_at=ago(days=1))
    made = [message(db, seq, sent_at=ago(days=d)) for d in range(1, 6)]
    failed = message(db, seq, status=S.FAILED, sent_at=ago(days=9))
    db.commit()
    pages = [client.get("/delivery-notices/candidates",
                        params={"limit": 4, "offset": o}).json() for o in (0, 4)]
    assert [p["total"] for p in pages] == [6, 6]
    assert [i["message_id"] for p in pages for i in p["items"]] == [
        str(row.id) for row in (*made, failed)]                             # newest first
    only = client.get("/delivery-notices/candidates", params={"statuses": ["failed"]}).json()
    assert [i["message_id"] for i in only["items"]] == [str(failed.id)]


def test_dates_are_whole_days_where_the_account_is(client, db_session, test_user):
    db, seq = db_session, campaign(db_session, test_user)
    test_user.timezone = "America/Chicago"            # UTC-6 in December
    inside = [sent(db, seq, None, at=datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)),
              sent(db, seq, None, at=datetime(2026, 12, 11, 5, 59, tzinfo=timezone.utc))]
    sent(db, seq, None, at=datetime(2026, 12, 10, 5, 59, tzinfo=timezone.utc))
    sent(db, seq, None, at=datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc))
    db.commit()
    day = {"sent_from": "2026-12-10", "sent_to": "2026-12-10"}
    found = client.get("/delivery-notices/candidates", params=day).json()
    assert {i["message_id"] for i in found["items"]} == {str(row.id) for row in inside}
    exact = {"sent_from": "2026-12-10T05:59:00Z", "sent_to": "2026-12-10T06:00:00+00:00"}
    assert client.get("/delivery-notices/candidates", params=exact).json()["total"] == 2


# --------------------------------------------------------------------------
# Choosing by hand, changing, undoing
# --------------------------------------------------------------------------


def test_choosing_by_hand_then_changing_and_undoing(client, db_session, test_user):
    db, seq = db_session, campaign(db_session, test_user)
    rows = [message(db, seq, status=S.BOUNCED, sent_at=ago(days=1)) for _ in range(3)]
    db.commit()
    first = post(client, message_ids=[str(rows[0].id), str(rows[0].id)]).json()
    assert (first["count"], first["matched"]) == (1, 1)
    second = post(client, message_ids=[str(r.id) for r in rows]).json()
    assert (second["count"], second["already_covered"]) == (2, 1)
    assert second["message"] == "2 emails added. 1 email is already in a notice."
    notice = second["notice"]["id"]
    listing = client.get("/delivery-notices", params={"limit": 1}).json()
    assert listing["total"] == 2 and len(listing["items"]) == 1
    assert {n["count"] for n in client.get("/delivery-notices").json()["items"]} == {1, 2}

    changed = client.patch(f"/delivery-notices/{notice}", json={"cause": "wrong_address"}).json()
    assert (changed["cause"], changed["title"], changed["note"], changed["count"]) == (
        "wrong_address", BLOCKED["title"], BLOCKED["note"], 2)

    path = f"/delivery-notices/{notice}/messages/{rows[1].id}"
    assert client.delete(path).json() == {"removed": True, "count": 1}
    gone = client.delete(path)
    assert gone.status_code == 404
    assert gone.json()["detail"]["error"] == "delivery_notice_message_not_found"
    assert group(why_of(client), "bounced")["total"] == 1

    assert client.delete(f"/delivery-notices/{notice}").json() == {
        "deleted": True, "released": 1}
    assert group(why_of(client), "bounced")["total"] == 2
    assert saved(db) == (1, 1) and db.query(m.Message).count() == 3
    assert client.delete(f"/delivery-notices/{notice}").status_code == 404


def test_a_resent_email_waits_again_and_is_counted_once(client, db_session, test_user):
    db, seq = db_session, campaign(db_session, test_user)
    row = message(db, seq, status=S.REJECTED_DOWNSTREAM, sent_at=ago(days=1))
    db.commit()
    post(client, message_ids=[str(row.id)])
    row.status, row.scheduled_at = S.SCHEDULED, ago(days=1)
    db.commit()
    body = why_of(client)
    assert body["notices"] == [] and codes(body, "unsent") == {"overdue": 1}


def test_losing_a_race_adds_the_rest(db_session, test_user, monkeypatch):
    """Another request covers one of the emails after ours chose them."""
    db, seq = db_session, campaign(db_session, test_user)
    rows = [message(db, seq, sent_at=ago(days=1)) for _ in range(3)]
    rival = m.DeliveryNotice(user_id=test_user.id, title="t", note="n", cause="other")
    db.add(rival)
    db.flush()
    db.add(m.DeliveryNoticeMessage(notice_id=rival.id, message_id=rows[0].id))
    db.commit()
    real, stale = notices._new_ids, [[r.id for r in rows]]
    monkeypatch.setattr(notices, "_new_ids",
                        lambda *a: stale.pop() if stale else real(*a))
    made = notices.create(db, test_user.id, **BLOCKED, message_ids=[r.id for r in rows],
                          filters=None, dry_run=False)
    assert (made["count"], made["already_covered"]) == (2, 1)
    assert saved(db) == (2, 3)


# --------------------------------------------------------------------------
# Refusals
# --------------------------------------------------------------------------


@pytest.mark.parametrize("body,code", [
    ({}, "delivery_notice_selection_invalid"),
    ({"message_ids": [str(uuid.uuid4())], "filter": week()},
     "delivery_notice_selection_invalid"),
    ({"filter": {"sent_from": "2026-12-14", "sent_to": "2026-12-08"}},
     "delivery_notice_selection_invalid"),
    ({"filter": {"sent_from": "14/12/2026", "sent_to": "2026-12-08"}},
     "delivery_notice_selection_invalid")])
def test_a_wrong_selection_is_refused_with_a_reason(client, db_session, body, code):
    answer = post(client, **body)
    assert answer.status_code == 422 and answer.json()["detail"]["error"] == code
    assert saved(db_session) == (0, 0)


@pytest.mark.parametrize("body", [
    {"title": " "}, {"title": "x" * 121}, {"note": ""}, {"note": "x" * 2001},
    {"cause": "aliens"}, {"message_ids": []}, {"surprise": 1},
    {"message_ids": [str(uuid.uuid4()) for _ in range(501)], "filter": None},
    {"filter": {**week(), "statuses": ["scheduled"]}},
    {"filter": {**week(), "statuses": []}},
    {"filter": {**week(), "sending_host_contains": "o"}}])
def test_a_malformed_notice_is_refused(client, db_session, body):
    assert post(client, **{"filter": week(), **body}).status_code == 422
    assert saved(db_session) == (0, 0)


def test_dry_run_must_be_said(client):
    assert client.post("/delivery-notices",
                       json={**BLOCKED, "filter": week()}).status_code == 422


@pytest.mark.parametrize("body", [{}, {"title": None}, {"cause": "aliens"}, {"count": 4}])
def test_an_empty_or_wrong_change_is_refused(client, body):
    assert client.patch(f"/delivery-notices/{uuid.uuid4()}", json=body).status_code == 422


def test_waiting_mail_cannot_be_explained(client, db_session, test_user):
    row = message(db_session, campaign(db_session, test_user), status=S.SCHEDULED)
    db_session.commit()
    answer = post(client, message_ids=[str(row.id)])
    assert answer.status_code == 422
    assert answer.json()["detail"]["error"] == "delivery_notice_selection_invalid"


def test_too_many_emails_or_notices(client, db_session, test_user, monkeypatch):
    seq = campaign(db_session, test_user)
    for _ in range(3):
        sent(db_session, seq, None)
    db_session.commit()
    monkeypatch.setattr(notices, "MAX_SELECTED", 2)
    refused = post(client, filter=week(), dry_run=True)
    assert (refused.status_code, refused.json()["detail"]["error"]) == (
        422, "delivery_notice_selection_invalid")
    monkeypatch.setattr(notices, "MAX_SELECTED", 3)
    monkeypatch.setattr(notices, "MAX_NOTICES", 0)
    refused = post(client, filter=week())
    assert (refused.status_code, refused.json()["detail"]["error"]) == (
        409, "delivery_notice_limit")
    assert saved(db_session) == (0, 0)


# --------------------------------------------------------------------------
# Whose
# --------------------------------------------------------------------------


@pytest.fixture()
def theirs(client, db_session):
    """Another account with one email in a notice and one outside it."""
    other = account(db_session, "notice-other@leadpilot.dev")
    seq = campaign(db_session, other)
    ref = smtp(db_session, other, "x@contoso.example.com", "smtp.office365.com")
    rows = [sent(db_session, seq, ref) for _ in range(2)]
    db_session.commit()
    made = post(client, auth_headers(other), message_ids=[str(rows[0].id)]).json()
    assert made["count"] == 1
    return other, made["notice"]["id"], rows


def test_another_accounts_notices_and_emails_do_not_exist(client, db_session, theirs):
    _other, notice, rows = theirs
    unknown = str(uuid.uuid4())
    for method, path, body in (
            ("PATCH", "/delivery-notices/{}", {"title": "mine now"}),
            ("DELETE", "/delivery-notices/{}", None),
            ("DELETE", f"/delivery-notices/{{}}/messages/{rows[0].id}", None),
            ("GET", "/why/items?notice_id={}", None)):
        foreign = client.request(method, path.format(notice), json=body)
        missing = client.request(method, path.format(unknown), json=body)
        assert foreign.status_code == missing.status_code == 404, path
        assert foreign.json() == missing.json()
    for dry_run in (True, False):
        answer = post(client, message_ids=[str(rows[1].id)], dry_run=dry_run)
        assert answer.status_code == 404
        assert answer.json()["detail"]["error"] == "delivery_notice_message_not_found"
        assert post(client, filter=week(), dry_run=dry_run).json()["matched"] == 0
    assert client.get("/delivery-notices").json()["total"] == 0
    assert client.get("/delivery-notices/candidates").json()["total"] == 0
    assert why_of(client, "all")["notices"] == []
    assert saved(db_session) == (1, 1)
    assert db_session.get(m.DeliveryNotice, uuid.UUID(notice)).title == BLOCKED["title"]


def test_an_owner_cannot_pull_a_strangers_email_into_their_notice(client, db_session,
                                                                 test_user, theirs):
    mine = sent(db_session, campaign(db_session, test_user), None)
    db_session.commit()
    answer = post(client, message_ids=[str(mine.id), str(theirs[2][1].id)])
    assert answer.status_code == 404 and saved(db_session) == (1, 1)


def test_roles_viewer_reads_and_sdr_does_not_delete(client, db_session, test_user):
    db, seq = db_session, campaign(db_session, test_user)
    row = sent(db, seq, None)
    db.commit()
    notice = post(client, message_ids=[str(row.id)]).json()["notice"]["id"]
    ws = workspaces.personal_workspace(db, test_user)
    headers = {}
    for role in ("viewer", "sdr", "manager"):
        user = account(db, f"notice-{role}@leadpilot.dev")
        db.add(m.WorkspaceMember(workspace_id=ws.id, user_id=user.id, role=role))
        headers[role] = {**auth_headers(user), "X-Workspace-Id": str(ws.id)}
    db.commit()
    one, inside = f"/delivery-notices/{notice}", f"/delivery-notices/{notice}/messages/{row.id}"
    for path in ("/delivery-notices", "/delivery-notices/candidates"):
        assert client.get(path, headers=headers["viewer"]).json()["total"] == 1
    assert post(client, headers["viewer"], filter=week(), dry_run=True).status_code == 403
    assert client.patch(one, json={"title": "x"}, headers=headers["viewer"]).status_code == 403
    for role in ("viewer", "sdr"):
        assert client.delete(one, headers=headers[role]).status_code == 403
        assert client.delete(inside, headers=headers[role]).status_code == 403
    assert saved(db) == (1, 1)
    assert client.patch(one, json={"title": "x"}, headers=headers["sdr"]).status_code == 200
    assert client.delete(inside, headers=headers["manager"]).status_code == 200
    assert client.delete(one, headers=headers["manager"]).status_code == 200


def test_no_address_is_logged(client, db_session, test_user, caplog):
    ref = smtp(db_session, test_user, "secret@contoso.example.com", "smtp.office365.com")
    row = sent(db_session, campaign(db_session, test_user), ref)
    db_session.commit()
    address = db_session.get(m.Lead, row.lead_id).email
    with caplog.at_level(logging.DEBUG), capture_logs() as structured:
        assert post(client, filter=week()).json()["count"] == 1
        why_of(client)
    text = caplog.text + repr(structured)
    assert "delivery_notice_created" in text
    assert address not in text and "secret@contoso" not in text


def test_reads_stay_bounded(db_session, test_user):
    from sqlalchemy import event as sa_event

    seq = campaign(db_session, test_user)

    def count() -> int:
        seen: list = []
        bind = db_session.get_bind()

        def note(*args):
            seen.append(args[2])
        sa_event.listen(bind, "before_cursor_execute", note)
        try:
            notices.candidates(db_session, test_user.id, limit=100, offset=0)
            notices.listing(db_session, test_user.id, limit=100, offset=0)
        finally:
            sa_event.remove(bind, "before_cursor_execute", note)
        return len(seen)

    sent(db_session, seq, None)
    db_session.commit()
    before = count()
    for n in range(20):
        ref = smtp(db_session, test_user, f"b{n}@contoso.example.com", "mail.example.com")
        row = sent(db_session, seq, ref, at=NOW - timedelta(hours=n))
        notices.create(db_session, test_user.id, **BLOCKED, message_ids=[row.id], filters=None,
                       dry_run=False)
    db_session.commit()
    assert count() == before == 7
