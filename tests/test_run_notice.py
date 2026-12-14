"""The two kickoff mails of a Run Pipeline: one for the owner, one for the
manager (docs/features/run-pipeline-v2-run-notice.md; P2.3 and P2.4 of
docs/program/run-pipeline-v2/STEPS.yaml).

Read from the in-process `mailbox` (EMAIL_PROVIDER=memory): nothing leaves the
process (R-S6). Clocks are pinned (R-G6, M-69); addresses are synthetic
(R-S5); log assertions read caplog AND structlog (M-108).
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

import pytest
import structlog

from app.config import settings
from app.db import models as m
from app.services import run_notice as rn
from app.services import run_notice_template as tpl
from app.services.email_sender import EmailSendError

STARTED = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
RUN_ID = "11111111-2222-3333-4444-555555555555"
FRONTEND_APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "frontend", "src", "app", "(app)")

RESULT = {
    "sourcing": "started", "sourcing_requested_leads": 50, "sourcing_reason": None,
    "sourcing_message": None, "standing_sequence": True,
    "enrollment": {"enrolled": 4, "held_back": 0}, "autopilot": "off",
    "messages_dispatched_now": 3, "messages_held_for_next_sweep": 2, "errors": [],
}


@pytest.fixture(autouse=True)
def _memory_transport(monkeypatch):
    monkeypatch.setattr(settings, "email_provider", "memory")
    monkeypatch.setattr(settings, "frontend_url", "https://app.example.com")


def _user(db, email, **fields):
    values = {"email": email, "password_hash": "x", "email_verified": True}
    values.update(fields)
    user = m.User(**values)
    db.add(user)
    db.flush()
    return user


@pytest.fixture()
def world(db_session):
    """An owner, a manager, an SDR, and one strategy with one lead."""
    db = db_session
    owner = _user(db, "owner@example.com", full_name="Olive Owner")
    manager = _user(db, "manager@example.com", full_name="Max Manager")
    sdr = _user(db, "sdr@example.com")
    ws = m.Workspace(name="Synthetic workspace", slug="synthetic", owner_user_id=owner.id)
    db.add(ws)
    db.flush()
    for user, role, days in ((owner, "owner", 90), (manager, "manager", 30), (sdr, "sdr", 5)):
        db.add(m.WorkspaceMember(workspace_id=ws.id, user_id=user.id, role=role,
                                 created_at=STARTED - timedelta(days=days)))
    product = m.Product(user_id=owner.id, name="Synthetic HVAC outreach", description="d",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.flush()
    db.add(m.Lead(strategy_id=strategy.id, source="manual", full_name="Lena Leadperson",
                  company="Leadco Heating", email="lena@leadco.example",
                  status=m.LeadStatus.VERIFIED))
    db.commit()
    return {"db": db, "owner": owner, "manager": manager, "sdr": sdr, "ws": ws,
            "strategy": strategy}


def _send(world, **kw):
    args = {"run_id": RUN_ID, "started_at": STARTED, "started_by": world["owner"],
            "trigger": "manual", "result": RESULT, "enabled": True}
    args.update(kw)
    return rn.send_kickoff(world["db"], world["strategy"], **args)


def _by_to(mailbox):
    return {msg["to"]: msg for msg in mailbox}


# -- off by default ----------------------------------------------------------


def test_it_is_off_unless_the_caller_says_it_is_on(world, mailbox):
    out = rn.send_kickoff(world["db"], world["strategy"], run_id=RUN_ID, started_at=STARTED,
                          started_by=world["owner"])
    assert out["status"] == rn.OFF
    assert mailbox == []


# -- two tailored mails ------------------------------------------------------


def test_two_tailored_mails_one_for_the_owner_one_for_the_manager(world, mailbox):
    out = _send(world)
    assert out["status"] == rn.SENT
    assert out["owner"] == rn.SENT and out["manager"] == rn.SENT
    mails = _by_to(mailbox)
    assert set(mails) == {"owner@example.com", "manager@example.com"}, "never the SDR"
    owner, manager = mails["owner@example.com"], mails["manager@example.com"]
    assert owner["text"] != manager["text"] and owner["subject"] != manager["subject"]
    assert "Hi Olive Owner," in owner["text"] and "Hi Max Manager," in manager["text"]
    assert "as the owner" in owner["text"] and "as the manager" in manager["text"]


def test_the_body_carries_full_details_what_happened_and_when(world, mailbox):
    _send(world)
    for msg in mailbox:
        for body in (msg["text"], msg["html"]):
            assert RUN_ID in body
            assert "Synthetic HVAC outreach" in body
            assert "13 December 2026 at 09:00 (UTC)" in body
            assert "Olive Owner" in body and "pressing Run Pipeline" in body
            assert "search for up to 50 new leads" in body
            assert "4 verified lead(s) were enrolled" in body
            assert "3 due message(s) were handed to sending" in body
            assert "2 message(s) wait for the next sending sweep" in body
        for heading in ("What happened", "When", "Who started it", "What happens next",
                        "Your next steps"):
            assert heading in msg["text"], heading
        assert tpl.WEEKLY_PROMISE in msg["text"] and tpl.WEEKLY_PROMISE in msg["html"]


def test_when_is_shown_in_the_readers_own_time_zone(world, mailbox):
    world["manager"].timezone = "America/New_York"
    world["db"].commit()
    _send(world)
    mails = _by_to(mailbox)
    assert "13 December 2026 at 04:00 (America/New_York)" in mails["manager@example.com"]["text"]
    assert "13 December 2026 at 09:00 (UTC)" in mails["owner@example.com"]["text"]


def test_the_body_carries_next_steps_for_the_owner_and_for_the_manager(world, mailbox):
    _send(world)
    mails = _by_to(mailbox)
    owner, manager = mails["owner@example.com"], mails["manager@example.com"]
    for label, path in tpl.NEXT_STEPS[tpl.OWNER]:
        assert label in owner["text"] and f"https://app.example.com{path}" in owner["text"]
    for label, path in tpl.NEXT_STEPS[tpl.MANAGER]:
        assert label in manager["text"] and f"https://app.example.com{path}" in manager["text"]
    owner_only = set(tpl.NEXT_STEPS[tpl.OWNER]) - set(tpl.NEXT_STEPS[tpl.MANAGER])
    assert owner_only, "the two lists must differ, or the mails are not tailored"
    for label, _ in owner_only:
        assert label not in manager["text"]


def test_every_next_step_link_is_a_route_the_web_app_has():
    for role in (tpl.OWNER, tpl.MANAGER):
        for _, path in tpl.NEXT_STEPS[role]:
            page = path.split("?", 1)[0].strip("/")
            assert os.path.isdir(os.path.join(FRONTEND_APP, page)), path


def test_with_no_manager_the_owner_gets_one_mail_carrying_the_managers_steps(world, mailbox):
    member = world["db"].query(m.WorkspaceMember).filter_by(
        user_id=world["manager"].id).one()
    member.role = "viewer"
    world["db"].commit()

    out = _send(world)
    assert out["manager_fallback"] is True
    assert out["owner"] == rn.SENT and out["manager"] == rn.NO_MANAGER
    assert [msg["to"] for msg in mailbox] == ["owner@example.com"]
    text = mailbox[0]["text"]
    assert "has no manager" in text
    for label, _ in tpl.NEXT_STEPS[tpl.OWNER] + tpl.NEXT_STEPS[tpl.MANAGER]:
        assert label in text


def test_the_body_claims_only_steps_this_run_actually_attempted(world, mailbox):
    """D1/D4: a step that was off, refused or failed gets no sentence saying it ran."""
    result = {"sourcing": "refused", "sourcing_requested_leads": None,
              "standing_sequence": False, "enrollment": None, "autopilot": "off",
              "messages_dispatched_now": 0, "messages_held_for_next_sweep": 0,
              "errors": ["dispatch"]}
    _send(world, result=result)
    text = mailbox[0]["text"]
    assert "No lead search was started" in text
    assert "search for up to" not in text
    assert "were enrolled" not in text and "no standing sequence" in text
    assert "handed to sending" not in text, "dispatch FAILED: nothing is said to have been sent"
    assert "Autopilot" not in text
    assert "failed" in text and "dispatch" in text


def test_a_run_with_no_result_yet_claims_nothing_happened(world, mailbox):
    _send(world, result=None)
    text = mailbox[0]["text"]
    assert "Nothing else had finished" in text
    for claim in ("were enrolled", "handed to sending", "search for up to"):
        assert claim not in text


def test_no_lead_name_or_address_appears_in_the_body(world, mailbox):
    hostile = dict(RESULT, summary="Lena Leadperson at Leadco Heating lena@leadco.example",
                   sourcing_message="Lena Leadperson", errors=["Lena Leadperson <x@y.example>"])
    _send(world, result=hostile)
    assert mailbox
    for msg in mailbox:
        for part in (msg["subject"], msg["text"], msg["html"]):
            for private in ("Lena", "Leadperson", "Leadco", "lena@leadco.example", "y.example"):
                assert private not in part
            assert "owner@example.com" not in part and "manager@example.com" not in part


def test_text_from_the_account_cannot_break_the_subject_or_the_html(world, mailbox):
    product = world["db"].get(m.Product, world["strategy"].product_id)
    product.name = "Evil\r\nBcc: x@example.com <script>alert(1)</script>"
    world["owner"].full_name = "<b>Olive</b>"
    world["db"].commit()
    _send(world)
    for msg in mailbox:
        assert "\r" not in msg["subject"] and "\n" not in msg["subject"]
        assert "<script>" not in msg["html"] and "<b>Olive</b>" not in msg["html"]


def test_who_started_it_never_shows_an_address(world, mailbox):
    _send(world, started_by=world["sdr"])          # the SDR has no display name
    for msg in mailbox:
        assert "sdr@example.com" not in msg["text"]
        assert "A workspace member" in msg["text"]


def test_a_scheduled_run_names_no_person(world, mailbox):
    _send(world, started_by=None, trigger="schedule")
    assert "the daily schedule" in mailbox[0]["text"]


# -- sending: non-blocking, claimed once per run -----------------------------


def test_a_failed_notice_is_reported_by_name_and_the_run_continues(world, monkeypatch, mailbox):
    def boom(*, to, subject, html, text):
        if to == "manager@example.com":
            raise EmailSendError("smtp send failed: SMTPRecipientsRefused (SMTP 550)")
        mailbox.append({"to": to, "subject": subject, "html": html, "text": text})
        return "ok"

    monkeypatch.setattr(rn, "send_email", boom)
    out = _send(world)                                # does not raise
    assert out["status"] == rn.PARTIAL
    assert out["owner"] == rn.SENT and out["manager"] == rn.FAILED
    assert out["failed"] == ["manager"]
    assert [msg["to"] for msg in mailbox] == ["owner@example.com"]


def test_a_recipient_lookup_that_fails_is_reported_and_does_not_raise(world, monkeypatch, mailbox):
    def boom(db, strategy):
        raise RuntimeError("database went away")

    monkeypatch.setattr(rn.run_recipients, "recipients_for", boom)
    out = _send(world)
    assert out["status"] == rn.FAILED and mailbox == []


def test_one_notice_per_run_even_when_the_run_is_repeated(world, mailbox):
    """The claim is taken BEFORE the send (M-110) and is the caller's to store."""
    claimed: set[tuple[str, str]] = set()
    order: list[str] = []

    def claim(run_id, key):
        order.append(f"claim:{key}:{len(mailbox)}")
        if (run_id, key) in claimed:
            return False
        claimed.add((run_id, key))
        return True

    first = _send(world, claim=claim, release=lambda r, k: claimed.discard((r, k)))
    second = _send(world, claim=claim, release=lambda r, k: claimed.discard((r, k)))

    assert first["status"] == rn.SENT
    assert second["status"] == rn.ALREADY_SENT
    assert len(mailbox) == 2, "two mails for the run, not four"
    assert order[0] == "claim:kickoff:owner:0", "claimed before anything was sent"
    # REQUIREMENT CHANGED 2026-12-13 (M-62): every manager is mailed, so a
    # manager's claim key names WHICH manager. It was "kickoff:manager".
    assert claimed == {(RUN_ID, "kickoff:owner"),
                       (RUN_ID, f"kickoff:manager:{world['manager'].id}")}


def test_a_failed_send_gives_its_claim_back_so_a_retry_can_send(world, monkeypatch, mailbox):
    claimed: set[tuple[str, str]] = set()

    def claim(run_id, key):
        if (run_id, key) in claimed:
            return False
        claimed.add((run_id, key))
        return True

    def release(run_id, key):
        claimed.discard((run_id, key))

    def boom(**kw):
        raise EmailSendError("resend request failed: ConnectTimeout")

    monkeypatch.setattr(rn, "send_email", boom)
    assert _send(world, claim=claim, release=release)["status"] == rn.FAILED
    assert claimed == set()
    monkeypatch.undo()
    monkeypatch.setattr(settings, "email_provider", "memory")
    assert _send(world, claim=claim, release=release)["status"] == rn.SENT
    assert len(mailbox) == 2


def test_an_unverified_or_suspended_owner_is_not_mailed(world, mailbox):
    world["owner"].is_suspended = True
    world["db"].commit()
    out = _send(world)
    assert out["owner"] == rn.NOT_ELIGIBLE and out["manager"] == rn.SENT
    assert [msg["to"] for msg in mailbox] == ["manager@example.com"]


def test_nothing_private_reaches_a_log_line(world, monkeypatch, caplog, mailbox):
    def boom(*, to, subject, html, text):
        if to == "manager@example.com":
            raise EmailSendError("rejected manager@example.com")
        return "ok"

    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        _send(world)                                   # a clean send
        monkeypatch.setattr(rn, "send_email", boom)
        _send(world)                                   # and a failing one

    lines = ([r.getMessage().lower() for r in caplog.records]
             + [repr(e).lower() for e in events])
    assert any("run_notice" in line for line in lines), "the send logged nothing"
    for line in lines:
        assert "@" not in line and "example.com" not in line, line
        for private in ("olive", "max manager", "synthetic hvac", "run pipeline started",
                        "what happened", "lena"):
            assert private not in line, line


# -- every manager is mailed (owner decision 2026-12-13) ----------------------


def _second_manager(world, email="manager2@example.com", days=10, **fields):
    db = world["db"]
    user = _user(db, email, full_name="Mina Manager", **fields)
    db.add(m.WorkspaceMember(workspace_id=world["ws"].id, user_id=user.id, role="manager",
                             created_at=STARTED - timedelta(days=days)))
    db.commit()
    return user


def _claims():
    claimed: set[tuple[str, str]] = set()

    def claim(run_id, key):
        if (run_id, key) in claimed:
            return False
        claimed.add((run_id, key))
        return True

    return claimed, claim, lambda run_id, key: claimed.discard((run_id, key))


def test_two_managers_get_a_mail_each_and_a_claim_each(world, mailbox):
    second = _second_manager(world)
    claimed, claim, release = _claims()
    out = _send(world, claim=claim, release=release)
    assert out["status"] == rn.SENT and out["manager"] == rn.SENT
    assert sorted(msg["to"] for msg in mailbox) == [
        "manager2@example.com", "manager@example.com", "owner@example.com"]
    assert out["managers"] == {str(world["manager"].id): rn.SENT, str(second.id): rn.SENT}
    assert claimed == {(RUN_ID, "kickoff:owner"),
                       (RUN_ID, f"kickoff:manager:{world['manager'].id}"),
                       (RUN_ID, f"kickoff:manager:{second.id}")}
    for msg in mailbox:
        if msg["to"] != "owner@example.com":
            assert "as the manager" in msg["text"]
    assert "Hi Mina Manager," in _by_to(mailbox)["manager2@example.com"]["text"]


def test_a_manager_who_cannot_be_mailed_is_skipped_and_the_other_is_mailed(world, mailbox):
    _second_manager(world, email="suspended@example.com", is_suspended=True)
    _second_manager(world, email="unverified@example.com", days=8, email_verified=False)
    claimed, claim, release = _claims()
    out = _send(world, claim=claim, release=release)
    assert out["status"] == rn.SENT
    assert sorted(msg["to"] for msg in mailbox) == ["manager@example.com", "owner@example.com"]
    assert list(out["managers"]) == [str(world["manager"].id)]
    assert len(claimed) == 2, "no claim is taken for someone who is not mailed"


def test_a_retry_after_a_partial_failure_mails_only_the_one_that_failed(
        world, monkeypatch, mailbox):
    second = _second_manager(world)
    claimed, claim, release = _claims()

    def flaky(*, to, subject, html, text):
        if to == "manager2@example.com":
            raise EmailSendError("smtp send failed: SMTPServerDisconnected")
        mailbox.append({"to": to, "subject": subject, "html": html, "text": text})
        return "ok"

    monkeypatch.setattr(rn, "send_email", flaky)
    first = _send(world, claim=claim, release=release)
    assert first["status"] == rn.PARTIAL and first["manager"] == rn.PARTIAL
    assert first["owner"] == rn.SENT and first["failed"] == ["manager"]
    assert first["managers"] == {str(world["manager"].id): rn.SENT, str(second.id): rn.FAILED}
    assert (RUN_ID, f"kickoff:manager:{second.id}") not in claimed
    assert (RUN_ID, f"kickoff:manager:{world['manager'].id}") in claimed

    monkeypatch.undo()
    monkeypatch.setattr(settings, "email_provider", "memory")
    mailbox.clear()
    retry = _send(world, claim=claim, release=release)
    assert [msg["to"] for msg in mailbox] == ["manager2@example.com"], "nobody mailed twice"
    assert retry["status"] == rn.SENT
    assert retry["owner"] == rn.ALREADY_SENT
    assert retry["managers"] == {str(world["manager"].id): rn.ALREADY_SENT,
                                 str(second.id): rn.SENT}


def test_no_manager_still_means_the_owner_alone(world, mailbox):
    world["db"].query(m.WorkspaceMember).filter_by(role="manager").delete()
    world["db"].commit()
    out = _send(world)
    assert [msg["to"] for msg in mailbox] == ["owner@example.com"]
    assert out["manager"] == rn.NO_MANAGER and out["managers"] == {}


def test_every_claim_key_fits_the_60_character_column(world):
    import uuid

    longest = rn.claim_key("weekly:9999", tpl.MANAGER, uuid.uuid4())
    assert len(longest) <= rn.CLAIM_KEY_MAX == 60
    assert rn.claim_key(rn.KICKOFF, tpl.OWNER, uuid.uuid4()) == "kickoff:owner"
    with pytest.raises(ValueError):
        rn.claim_key("k" * 40, tpl.MANAGER, uuid.uuid4())
