"""The seam the IMAP poller routes through (docs/features/smtp-inbox-reading.md):
migration 0117, and `route_inbound_impl` accepting a CustomSmtpAccount, a send
resolved by the caller (`matched_message`) and an already stored reply (`stored`).
The Gmail path is pinned by tests/test_replies.py, which this does not touch."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from app.db import models as m
from app.integrations.outreach_base import InboundMessage
from app.workers import outreach_tasks
from app.workers.outreach_tasks import route_inbound_impl, send_message_impl
from tests.conftest import NOW

ROOT = Path(__file__).resolve().parents[1]
NEW_COLUMNS = {"imap_host", "imap_port", "imap_uidvalidity", "imap_last_uid",
               "last_poll_at", "last_read_at", "imap_last_error"}


def _smtp_account(db, user_id):
    account = m.CustomSmtpAccount(
        user_id=user_id, email_address="one@mail.example.com", smtp_host="smtp.example.com",
        smtp_port=587, smtp_username="one@mail.example.com", smtp_password_ciphertext="x")
    db.add(account)
    db.commit()
    return account


def _sent(db, lead, channel):
    msg = db.execute(select(m.Message).where(m.Message.lead_id == lead.id)).scalar_one()
    assert send_message_impl(db, msg.id, channel=channel, now=NOW) == "sent"
    return msg


def _inbound(address="colleague@elsewhere.example.com"):
    return InboundMessage(provider_message_id="imap:1", thread_ref=None, from_address=address,
                          to_address="one@mail.example.com", subject="Re: hello",
                          body="sounds great", received_at=NOW,
                          rfc_message_id="<reply-1@mail.example.com>")


def _count(db, model, **where):
    return len(db.execute(select(model).filter_by(**where)).scalars().all())


def test_smtp_mailbox_reply_uses_the_callers_match_and_an_smtp_account_ref(
        db_session, enrolled, verified_leads, fake_channel, fake_claude, gmail_account):
    lead = verified_leads[0]
    msg = _sent(db_session, lead, fake_channel)
    account = _smtp_account(db_session, gmail_account.user_id)
    assert route_inbound_impl(db_session, _inbound(), account,
                              matched_message=msg) == "interested"
    reply = db_session.execute(select(m.InboundReply)).scalar_one()
    assert reply.account_ref == f"smtp:{account.id}" and reply.message_id == msg.id
    assert reply.lead_id == lead.id and lead.status is m.LeadStatus.REPLIED
    route_inbound_impl(db_session, _inbound(verified_leads[1].email), gmail_account)
    assert _count(db_session, m.InboundReply, account_ref=str(gmail_account.id)) == 1


def test_a_matched_message_of_another_tenant_is_ignored(
        db_session, enrolled, verified_leads, fake_channel, fake_claude, gmail_account):
    lead = verified_leads[0]
    msg = _sent(db_session, lead, fake_channel)
    stranger = m.User(email="other@leadpilot.dev", email_verified=True)
    db_session.add(stranger)
    db_session.commit()
    account = _smtp_account(db_session, stranger.id)
    out = route_inbound_impl(db_session, _inbound(), account, matched_message=msg)
    assert out == "unmatched_interested" and lead.status is m.LeadStatus.CONTACTED
    reply = db_session.execute(select(m.InboundReply)).scalar_one()
    assert reply.lead_id is None and reply.message_id is None


def test_a_stored_reply_is_resumed_not_repeated(
        db_session, enrolled, verified_leads, fake_channel, fake_claude, gmail_account,
        monkeypatch):
    from app.workers import reply_tasks

    lead = verified_leads[0]
    msg = _sent(db_session, lead, fake_channel)
    account = _smtp_account(db_session, gmail_account.user_id)
    stored = m.InboundReply(lead_id=lead.id, message_id=msg.id, account_ref=f"smtp:{account.id}",
                            from_address="colleague@elsewhere.example.com", body="sounds great",
                            classification="interested")
    db_session.add(stored)             # committed by a run that died before routing
    db_session.commit()
    notified = []
    monkeypatch.setattr(outreach_tasks, "_notify_new_reply",
                        lambda s, lead, *a: notified.append(lead.id))
    for hook in ("classify_reply", "enqueue"):
        monkeypatch.setattr(outreach_tasks if hook == "classify_reply" else reply_tasks, hook,
                            lambda *a, **k: (_ for _ in ()).throw(AssertionError(hook)))
    for _ in range(2):                 # the second pass finds the outcome and does nothing
        assert route_inbound_impl(db_session, _inbound(), account, matched_message=msg,
                                  stored=stored) == "interested"
    assert _count(db_session, m.InboundReply) == 1 and notified == [lead.id]
    assert _count(db_session, m.Outcome, lead_id=lead.id, event=m.OutcomeEvent.REPLIED) == 1
    assert lead.status is m.LeadStatus.REPLIED
    enrollment = db_session.execute(select(m.SequenceEnrollment).where(
        m.SequenceEnrollment.lead_id == lead.id)).scalar_one()
    assert enrollment.status is m.EnrollmentStatus.STOPPED


def test_migration_0117_adds_exactly_the_model_columns_and_downgrades(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "m0117", ROOT / "alembic" / "versions" / "0117_smtp_inbox_reading.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.down_revision == "0116_merge_0115_heads"
    table = m.CustomSmtpAccount.__table__
    assert NEW_COLUMNS <= set(table.c.keys())
    engine_ = sa.create_engine(f"sqlite:///{tmp_path / 'before.db'}")
    meta = sa.MetaData()
    sa.Table("custom_smtp_accounts", meta,
             *[sa.Column(c.name, c.type, nullable=c.nullable) for c in table.c
               if c.name not in NEW_COLUMNS])
    meta.create_all(engine_)

    def columns(step):
        with engine_.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                step()
        return {c["name"]: (str(c["type"]), c["nullable"])
                for c in sa.inspect(engine_).get_columns("custom_smtp_accounts")}

    after = columns(migration.upgrade)
    assert set(after) == set(table.c.keys())
    for name in NEW_COLUMNS:
        assert after[name] == (str(table.c[name].type.compile(engine_.dialect)), True), name
    assert set(columns(migration.downgrade)) == set(table.c.keys()) - NEW_COLUMNS


def test_a_forced_classification_bypasses_the_model_and_cannot_opt_out(
        db_session, enrolled, verified_leads, fake_channel, fake_claude, gmail_account,
        monkeypatch):
    """A structural delivery report is a bounce whatever its text says: the
    model is not asked, so the text cannot turn it into an opt-out or a reply."""
    lead = verified_leads[0]
    msg = _sent(db_session, lead, fake_channel)
    account = _smtp_account(db_session, gmail_account.user_id)
    monkeypatch.setattr(outreach_tasks, "classify_reply",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("model asked")))
    report = _inbound("MAILER-DAEMON@mx.example.com")
    report.body = "stop emailing me, unsubscribe, sounds great"
    assert route_inbound_impl(db_session, report, account, matched_message=msg,
                              forced_classification="bounce") == "bounce"
    assert msg.status is m.MessageStatus.BOUNCED and lead.status is m.LeadStatus.DROPPED
    assert _count(db_session, m.SuppressionEntry) == 0
    assert _count(db_session, m.Outcome, lead_id=lead.id, event=m.OutcomeEvent.REPLIED) == 0
    assert db_session.execute(select(m.InboundReply)).scalar_one().classification == "bounce"
