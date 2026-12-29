"""Resend a rejected email from a different mailbox (GAP-OUT-29).

The distinction this feature rests on, and it is the whole feature:

  * `MessageStatus.BOUNCED` -- the RECIPIENT's address was rejected
    (RFC 3463 class 5.1.x and friends). `record_bounce` drops the lead, stops
    every enrollment and feeds the bounce-rate pause. Resending that to the
    same address from a different mailbox achieves nothing and is exactly how
    a sending domain gets burnt.
  * `MessageStatus.REJECTED_DOWNSTREAM` -- OUR sender reputation or policy
    standing (RFC 3463 class X.7.y, e.g. Microsoft's `550 5.7.708`).
    `record_policy_rejection` leaves the lead, the enrollment and the bounce
    rate alone because the recipient was never the problem. **Resending from
    a different mailbox is the correct remedy**, and until now there was no
    way to do it.

So resend is offered for a policy rejection and REFUSED for a real bounce.

Nothing here sends: the message goes back to SCHEDULED and the ordinary
dispatch path carries it, with every compliance check intact (R-L1).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from app.db import models as m
from app.services import bounce_resend as svc
from tests.conftest import NOW


def _smtp(db, strategy, name="one", domain="mail.example.com", **kwargs):
    from app.core.crypto import encrypt

    product = db.get(m.Product, strategy.product_id)
    address = f"{name}@{domain}"
    account = m.CustomSmtpAccount(
        user_id=product.user_id, email_address=address, smtp_port=587,
        smtp_username=address,
        **{"smtp_password_ciphertext": encrypt("not-a-real-password"),
           "smtp_host": "smtp.example.com", "daily_limit": 25,
           "is_active": True, **kwargs})
    db.add(account)
    db.commit()
    return account


def _message(db, strategy, lead, *, status, sender_ref, body="Hello there."):
    seq = m.Sequence(strategy_id=strategy.id, name="Outreach",
                     channel=m.ChannelType.EMAIL)
    db.add(seq)
    db.commit()
    msg = m.Message(sequence_id=seq.id, lead_id=lead.id,
                    channel=m.ChannelType.EMAIL, step_no=1,
                    template="brief", subject="Quick question", body=body,
                    status=status, sender_ref=sender_ref,
                    error="550 5.7.708 Access denied",
                    sent_at=datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc))
    db.add(msg)
    db.commit()
    return msg


@pytest.fixture()
def rejected(db_session, verified_strategy, wa_lead):
    first = _smtp(db_session, verified_strategy, name="first")
    _smtp(db_session, verified_strategy, name="second")
    msg = _message(db_session, verified_strategy, wa_lead,
                   status=m.MessageStatus.REJECTED_DOWNSTREAM,
                   sender_ref=f"smtp:{first.id}")
    return {"message": msg, "rejected_mailbox": first}


class TestWhatMayBeResent:
    def test_a_policy_rejection_is_requeued(self, db_session, rejected,
                                            verified_strategy):
        product = db_session.get(m.Product, verified_strategy.product_id)
        user = db_session.get(m.User, product.user_id)

        out = svc.resend(db_session, user, rejected["message"].id)

        db_session.expire_all()
        msg = db_session.get(m.Message, rejected["message"].id)
        assert msg.status is m.MessageStatus.SCHEDULED
        assert msg.error is None
        assert out["resent"] is True
        # the mailbox that was rejected is recorded so it is not chosen again
        assert msg.avoid_sender_ref == f"smtp:{rejected['rejected_mailbox'].id}"

    def test_the_rendered_body_is_reused_not_regenerated(self, db_session,
                                                         rejected,
                                                         verified_strategy):
        """A resend must carry the copy that was approved and sent, not a
        fresh render: re-rendering makes it a different email (M-71)."""
        product = db_session.get(m.Product, verified_strategy.product_id)
        user = db_session.get(m.User, product.user_id)
        before = rejected["message"].body

        svc.resend(db_session, user, rejected["message"].id)

        db_session.expire_all()
        assert db_session.get(m.Message, rejected["message"].id).body == before

    def test_a_real_bounce_is_REFUSED(self, db_session, verified_strategy,
                                      wa_lead):
        """The defect this feature must not become: resending a hard bounce
        to the same dead address from another mailbox."""
        first = _smtp(db_session, verified_strategy, name="first")
        _smtp(db_session, verified_strategy, name="second")
        msg = _message(db_session, verified_strategy, wa_lead,
                       status=m.MessageStatus.BOUNCED,
                       sender_ref=f"smtp:{first.id}")
        product = db_session.get(m.Product, verified_strategy.product_id)
        user = db_session.get(m.User, product.user_id)

        with pytest.raises(svc.ResendError) as exc:
            svc.resend(db_session, user, msg.id)

        assert exc.value.status == 409
        assert "address" in exc.value.detail.lower()
        db_session.expire_all()
        assert db_session.get(m.Message, msg.id).status is m.MessageStatus.BOUNCED

    def test_a_sent_message_is_refused(self, db_session, verified_strategy,
                                       wa_lead):
        first = _smtp(db_session, verified_strategy, name="first")
        msg = _message(db_session, verified_strategy, wa_lead,
                       status=m.MessageStatus.SENT,
                       sender_ref=f"smtp:{first.id}")
        product = db_session.get(m.Product, verified_strategy.product_id)
        user = db_session.get(m.User, product.user_id)

        with pytest.raises(svc.ResendError):
            svc.resend(db_session, user, msg.id)


class TestItNeedsAnotherMailbox:
    def test_the_only_mailbox_being_the_rejected_one_is_refused(
            self, db_session, verified_strategy, wa_lead):
        """Requeueing with nowhere else to send from would pick the same
        mailbox and be rejected again."""
        only = _smtp(db_session, verified_strategy, name="only")
        msg = _message(db_session, verified_strategy, wa_lead,
                       status=m.MessageStatus.REJECTED_DOWNSTREAM,
                       sender_ref=f"smtp:{only.id}")
        product = db_session.get(m.Product, verified_strategy.product_id)
        user = db_session.get(m.User, product.user_id)

        with pytest.raises(svc.ResendError) as exc:
            svc.resend(db_session, user, msg.id)

        # Same requirement, matched on the corrected wording: the refusal
        # must say there is no OTHER mailbox to send from.
        assert "no other active mailbox" in exc.value.detail.lower()


class TestTheSendPathAvoidsThatMailbox:
    def test_the_picker_skips_the_recorded_mailbox(self, db_session,
                                                   verified_strategy):
        from app.workers import outreach_tasks as wired

        first = _smtp(db_session, verified_strategy, name="first")
        second = _smtp(db_session, verified_strategy, name="second")

        picked = wired._account_for_strategy(
            db_session, verified_strategy, avoid_sender_ref=f"smtp:{first.id}",
            now=NOW)      # not a Sunday: a new mailbox rests then (2026-12-29)

        assert picked.id == second.id

    def test_without_an_avoid_the_order_is_unchanged(self, db_session,
                                                     verified_strategy):
        from app.workers import outreach_tasks as wired

        first = _smtp(db_session, verified_strategy, name="first")
        _smtp(db_session, verified_strategy, name="second")

        picked = wired._account_for_strategy(db_session, verified_strategy, now=NOW)

        assert picked.id == first.id


class TestTenancy:
    def test_another_users_message_is_a_404(self, db_session, rejected):
        other = m.User(email="other-resend@example.com", password_hash="x")
        db_session.add(other)
        db_session.commit()

        with pytest.raises(svc.ResendError) as exc:
            svc.resend(db_session, other, rejected["message"].id)

        assert exc.value.status == 404

    def test_a_missing_message_is_a_404(self, db_session, verified_strategy):
        product = db_session.get(m.Product, verified_strategy.product_id)
        user = db_session.get(m.User, product.user_id)

        with pytest.raises(svc.ResendError) as exc:
            svc.resend(db_session, user, uuid.uuid4())

        assert exc.value.status == 404
