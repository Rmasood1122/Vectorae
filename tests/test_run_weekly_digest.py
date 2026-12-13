"""The weekly update the kickoff mail promises
(docs/features/run-pipeline-v2-run-notice.md; P2.5 of
docs/program/run-pipeline-v2/STEPS.yaml).

Offline and deterministic: `now` is always passed, every timestamp a count
depends on is written by the test (M-69), mail lands in the in-process
`mailbox` (R-S6), addresses are synthetic (R-S5).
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
from app.services import run_weekly_digest as wd

STARTED = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
RUN_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


def _strategy(db, owner, name="Synthetic plumbing outreach"):
    product = m.Product(user_id=owner.id, name=name, description="d", type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.flush()
    return strategy


def _lead(db, strategy, n, status, created):
    lead = m.Lead(strategy_id=strategy.id, source="manual", full_name=f"Lead Person{n}",
                  email=f"lead{n}@leads.example", status=status, created_at=created)
    db.add(lead)
    db.flush()
    return lead


def _message(db, sequence, lead, status, sent_at=None):
    db.add(m.Message(sequence_id=sequence.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
                     step_no=1, template="brief", subject="Synthetic subject", body="body",
                     status=status, sent_at=sent_at))


@pytest.fixture()
def world(db_session):
    db = db_session
    owner = _user(db, "owner@example.com", full_name="Olive Owner")
    manager = _user(db, "manager@example.com", full_name="Max Manager")
    ws = m.Workspace(name="Synthetic workspace", slug="synthetic", owner_user_id=owner.id)
    db.add(ws)
    db.flush()
    for user, role in ((owner, "owner"), (manager, "manager")):
        db.add(m.WorkspaceMember(workspace_id=ws.id, user_id=user.id, role=role,
                                 created_at=STARTED - timedelta(days=30)))
    strategy = _strategy(db, owner)
    sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL, name="Seq",
                          status=m.SequenceStatus.ACTIVE)
    db.add(sequence)
    db.flush()
    in_week = STARTED + timedelta(days=2)
    before = STARTED - timedelta(days=3)
    leads = [_lead(db, strategy, 1, m.LeadStatus.VERIFIED, in_week),
             _lead(db, strategy, 2, m.LeadStatus.CONTACTED, in_week),
             _lead(db, strategy, 3, m.LeadStatus.REPLIED, before),
             _lead(db, strategy, 4, m.LeadStatus.MEETING_BOOKED, before)]
    _message(db, sequence, leads[1], m.MessageStatus.SENT, sent_at=in_week)
    _message(db, sequence, leads[2], m.MessageStatus.SENT, sent_at=before)
    _message(db, sequence, leads[0], m.MessageStatus.AWAITING_REVIEW)

    # Another account, with more of everything: none of it may be counted.
    stranger = _user(db, "stranger@example.com")
    theirs = _strategy(db, stranger, "Their product")
    their_seq = m.Sequence(strategy_id=theirs.id, channel=m.ChannelType.EMAIL, name="T",
                           status=m.SequenceStatus.ACTIVE)
    db.add(their_seq)
    db.flush()
    for n in range(10, 16):
        lead = _lead(db, theirs, n, m.LeadStatus.MEETING_BOOKED, in_week)
        _message(db, their_seq, lead, m.MessageStatus.SENT, sent_at=in_week)
    db.commit()
    return {"db": db, "owner": owner, "manager": manager, "stranger": stranger,
            "strategy": strategy, "theirs": theirs}


def _send(world, now, **kw):
    args = {"run_id": RUN_ID, "started_at": STARTED, "now": now, "enabled": True}
    args.update(kw)
    return wd.send_weekly(world["db"], world["strategy"], **args)


# -- when a week is due ------------------------------------------------------


def test_no_update_is_due_before_a_full_week_has_passed():
    assert wd.week_due(STARTED, STARTED + timedelta(days=6, hours=23)) is None
    assert wd.week_due(STARTED, STARTED + timedelta(days=7)) == 1


def test_a_run_gets_one_weekly_update_until_it_ends(world, mailbox):
    claimed: set[tuple[str, str]] = set()

    def claim(run_id, key):
        if (run_id, key) in claimed:
            return False
        claimed.add((run_id, key))
        return True

    ends = STARTED + timedelta(days=15)
    sent_weeks, last = [], 0
    for day in range(0, 30):                      # an hourly sweep would do the same
        now = STARTED + timedelta(days=day, hours=1)
        out = _send(world, now, last_week_sent=last, ends_at=ends, claim=claim)
        if out["status"] == rn.SENT:
            sent_weeks.append(out["week"])
            last = out["week"]
        # the same sweep again, with a stale `last_week_sent`: the claim holds
        again = _send(world, now, last_week_sent=0, ends_at=ends, claim=claim)
        assert again["status"] in (wd.NOT_DUE, rn.ALREADY_SENT)

    assert sent_weeks == [1, 2], "one per week, and none after the run ended on day 15"
    assert len(mailbox) == 4, "owner and manager, twice"


def test_missed_weeks_are_not_sent_as_a_burst():
    assert wd.week_due(STARTED, STARTED + timedelta(days=30), last_week_sent=1) == 4


def test_a_naive_start_time_from_sqlite_is_read_as_utc():
    assert wd.week_due(STARTED.replace(tzinfo=None), STARTED + timedelta(days=8)) == 1


# -- who gets it -------------------------------------------------------------


def test_the_digest_recipients_are_the_kickoff_recipients(world, mailbox):
    rn.send_kickoff(world["db"], world["strategy"], run_id=RUN_ID, started_at=STARTED,
                    started_by=world["owner"], enabled=True)
    kickoff = sorted(msg["to"] for msg in mailbox)
    mailbox.clear()
    out = _send(world, STARTED + timedelta(days=7, hours=1))
    assert out["status"] == rn.SENT and out["week"] == 1
    assert sorted(msg["to"] for msg in mailbox) == kickoff == [
        "manager@example.com", "owner@example.com"]
    subjects = {msg["to"]: msg["subject"] for msg in mailbox}
    assert subjects["owner@example.com"] != subjects["manager@example.com"]


def test_it_is_off_unless_the_caller_says_it_is_on(world, mailbox):
    out = wd.send_weekly(world["db"], world["strategy"], run_id=RUN_ID, started_at=STARTED,
                         now=STARTED + timedelta(days=8))
    assert out["status"] == rn.OFF and mailbox == []


# -- what it says ------------------------------------------------------------


def test_counts_are_this_strategys_only_and_owner_filtered(world):
    since, until = wd.period(STARTED, 1)
    counts = wd.counts_for(world["db"], world["strategy"], since=since, until=until)
    assert counts == {"leads_added": 2, "messages_sent": 1, "leads_total": 4,
                      "leads_verified": 1, "leads_contacted": 1, "leads_replied": 1,
                      "meetings_booked": 1, "messages_awaiting_review": 1}


def test_a_strategy_that_is_not_the_stated_owners_counts_nothing(world):
    """R-C4: the owner filter is in the query, not assumed from the argument."""
    since, until = wd.period(STARTED, 1)
    counts = wd.counts_for(world["db"], world["theirs"], since=since, until=until,
                           owner_user_id=world["owner"].id)
    assert set(counts.values()) == {0}


def test_the_update_states_the_week_the_counts_and_what_to_do(world, mailbox):
    _send(world, STARTED + timedelta(days=7, hours=1))
    for msg in mailbox:
        text = msg["text"]
        assert RUN_ID in text and "Synthetic plumbing outreach" in text
        assert "Week 1" in text
        assert "1 December 2026 at 09:00 (UTC)" in text
        assert "8 December 2026 at 09:00 (UTC)" in text
        assert "New leads this week: 2" in text
        assert "Messages sent this week: 1" in text
        assert "Meetings booked so far: 1" in text
        assert "Messages waiting for approval now: 1" in text
        assert "Your next steps" in text
        for part in (msg["subject"], text, msg["html"]):
            for private in ("Person", "leads.example", "Synthetic subject"):
                assert private not in part


def test_counts_passed_in_are_used_as_given_and_nothing_else_is_read(world, mailbox):
    _send(world, STARTED + timedelta(days=7, hours=1),
          counts={"leads_added": 7, "messages_sent": 9, "note": "Lead Person1 replied"})
    text = mailbox[0]["text"]
    assert "New leads this week: 7" in text and "Messages sent this week: 9" in text
    assert "Meetings booked so far: 0" in text
    assert "Person1" not in text


# -- the promise and its mechanism -------------------------------------------


def test_the_promise_sentence_has_a_sender():
    """M-86: a promise in text is not a mechanism. If the kickoff template
    promises a weekly update, the module that sends one must exist."""
    with open(os.path.join(ROOT, "app", "services", "run_notice_template.py"),
              encoding="utf-8") as fh:
        source = fh.read()
    assert "weekly update" in source
    assert "weekly update" in tpl.WEEKLY_PROMISE
    assert callable(wd.send_weekly) and callable(wd.week_due)


def test_a_failed_update_is_reported_and_gives_its_claim_back(world, monkeypatch, mailbox):
    from app.services.email_sender import EmailSendError

    claimed: set[tuple[str, str]] = set()

    def claim(run_id, key):
        claimed.add((run_id, key))
        return True

    def boom(**kw):
        raise EmailSendError("smtp send failed: SMTPServerDisconnected")

    monkeypatch.setattr(rn, "send_email", boom)
    out = _send(world, STARTED + timedelta(days=8), claim=claim,
                release=lambda r, k: claimed.discard((r, k)))
    assert out["status"] == rn.FAILED and claimed == set() and mailbox == []


def test_nothing_private_reaches_a_log_line(world, caplog):
    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        _send(world, STARTED + timedelta(days=8))
    lines = ([r.getMessage().lower() for r in caplog.records]
             + [repr(e).lower() for e in events])
    assert any("run_notice" in line or "run_weekly" in line for line in lines)
    for line in lines:
        assert "@" not in line and "example.com" not in line, line
        for private in ("olive", "max manager", "synthetic plumbing", "person"):
            assert private not in line, line


# -- every manager is mailed (owner decision 2026-12-13) ----------------------


def test_the_weekly_update_goes_to_every_manager_with_a_claim_each(world, mailbox):
    db = world["db"]
    second = _user(db, "manager2@example.com", full_name="Mina Manager")
    ws = db.query(m.Workspace).one()
    db.add(m.WorkspaceMember(workspace_id=ws.id, user_id=second.id, role="manager",
                             created_at=STARTED - timedelta(days=3)))
    db.commit()
    claimed: set[tuple[str, str]] = set()

    def claim(run_id, key):
        if (run_id, key) in claimed:
            return False
        claimed.add((run_id, key))
        return True

    out = _send(world, STARTED + timedelta(days=8), claim=claim)
    assert out["status"] == rn.SENT and out["week"] == 1
    assert sorted(msg["to"] for msg in mailbox) == [
        "manager2@example.com", "manager@example.com", "owner@example.com"]
    assert {key for _, key in claimed} == {
        "weekly:1:owner", f"weekly:1:manager:{world['manager'].id}",
        f"weekly:1:manager:{second.id}"}
    assert all(len(key) <= rn.CLAIM_KEY_MAX for _, key in claimed)
