"""Reply detection — classification routing, OOO pause, outcomes, no auto-reply."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db import models as m
from app.integrations.outreach_base import InboundMessage
from app.services import sequence_engine as engine
from app.workers.outreach_tasks import (
    poll_account_replies_impl,
    route_inbound_impl,
    send_message_impl,
)
from tests.conftest import NOW


def _sent_first_message(db, sequence, lead, channel):
    msg = db.execute(select(m.Message).where(m.Message.lead_id == lead.id)).scalar_one()
    assert send_message_impl(db, msg.id, channel=channel, now=NOW) == "sent"
    return msg


def _inbound(lead, body, thread_ref=None, subject="Re: hello"):
    return InboundMessage(
        provider_message_id="in1", thread_ref=thread_ref,
        from_address=lead.email, to_address="sender@leadpilot.dev",
        subject=subject, body=body, received_at=NOW,
    )


def _enrollment(db, lead):
    return db.execute(select(m.SequenceEnrollment).where(
        m.SequenceEnrollment.lead_id == lead.id)).scalar_one()


class TestClassificationRouting:
    def test_interested_stops_and_records(self, db_session, enrolled, verified_leads,
                                          fake_channel, fake_claude, gmail_account):
        lead = verified_leads[0]
        msg = _sent_first_message(db_session, enrolled, lead, fake_channel)
        fake_claude.reply_verdicts["sounds great"] = "interested"

        out = route_inbound_impl(db_session, _inbound(lead, "sounds great, tell me more",
                                                      thread_ref=msg.thread_ref), gmail_account)
        assert out == "interested"
        assert lead.status is m.LeadStatus.REPLIED
        assert _enrollment(db_session, lead).status is m.EnrollmentStatus.STOPPED
        reply = db_session.execute(select(m.InboundReply)).scalar_one()
        assert reply.classification == "interested" and reply.lead_id == lead.id
        assert reply.message_id == msg.id, "matched via thread_ref"
        outcomes = {o.event for o in db_session.execute(
            select(m.Outcome).where(m.Outcome.lead_id == lead.id)).scalars()}
        assert m.OutcomeEvent.REPLIED in outcomes and m.OutcomeEvent.SENT in outcomes

    def test_unsubscribe_request_is_instant_suppression(self, db_session, enrolled,
                                                        verified_leads, fake_channel,
                                                        fake_claude, gmail_account):
        lead = verified_leads[1]
        _sent_first_message(db_session, enrolled, lead, fake_channel)
        fake_claude.reply_verdicts["stop emailing me"] = "unsubscribe_request"

        out = route_inbound_impl(db_session, _inbound(lead, "stop emailing me please"),
                                 gmail_account)
        assert out == "unsubscribe_request"
        assert any(s.email == lead.email for s in
                   db_session.execute(select(m.SuppressionEntry)).scalars())
        assert _enrollment(db_session, lead).status is m.EnrollmentStatus.STOPPED
        events = {o.event for o in db_session.execute(
            select(m.Outcome).where(m.Outcome.lead_id == lead.id)).scalars()}
        assert m.OutcomeEvent.UNSUBSCRIBED in events

    def test_bounce_reply_records_and_checks_rate(self, db_session, enrolled,
                                                  verified_leads, fake_channel,
                                                  fake_claude, gmail_account):
        lead = verified_leads[2]
        msg = _sent_first_message(db_session, enrolled, lead, fake_channel)
        fake_claude.reply_verdicts["address not found"] = "bounce"

        out = route_inbound_impl(
            db_session,
            InboundMessage(provider_message_id="b1", thread_ref=msg.thread_ref,
                           from_address="mailer-daemon@googlemail.com", to_address=None,
                           subject="Delivery Status Notification",
                           body="address not found", received_at=NOW),
            gmail_account)
        assert out == "bounce"
        assert lead.status is m.LeadStatus.DROPPED
        assert msg.status is m.MessageStatus.BOUNCED
        events = [o.event for o in db_session.execute(
            select(m.Outcome).where(m.Outcome.lead_id == lead.id)).scalars()]
        assert m.OutcomeEvent.BOUNCED in events

    def test_out_of_office_pauses_and_resumes(self, db_session, enrolled, verified_leads,
                                              fake_channel, fake_claude, gmail_account):
        lead = verified_leads[0]
        _sent_first_message(db_session, enrolled, lead, fake_channel)
        fake_claude.reply_verdicts["annual leave"] = "out_of_office"

        out = route_inbound_impl(db_session,
                                 _inbound(lead, "I am on annual leave until next month"),
                                 gmail_account)
        assert out == "out_of_office"
        e = _enrollment(db_session, lead)
        assert e.status is m.EnrollmentStatus.PAUSED, "pauses, does not stop"
        assert e.paused_until is not None
        followup = db_session.execute(select(m.Message).where(
            m.Message.lead_id == lead.id, m.Message.step_no == 2)).scalar_one()
        assert followup.scheduled_at >= e.paused_until, "pending message rescheduled"

        # After paused_until passes, the dispatcher resumes it.
        engine.resume_due_enrollments(db_session, now=e.paused_until + timedelta(hours=1))
        assert e.status is m.EnrollmentStatus.ACTIVE

    def test_no_auto_reply_to_humans(self, db_session, enrolled, verified_leads,
                                     fake_channel, gmail_account):
        lead = verified_leads[0]
        _sent_first_message(db_session, enrolled, lead, fake_channel)
        sends_before = len(fake_channel.sent)
        route_inbound_impl(db_session, _inbound(lead, "interesting, what does it cost?"),
                           gmail_account)
        assert len(fake_channel.sent) == sends_before, "M3 never auto-replies"

    def test_unmatched_inbound_is_stored_not_dropped(self, db_session, enrolled,
                                                     gmail_account):
        stranger = InboundMessage(provider_message_id="s1", thread_ref=None,
                                  from_address="stranger@nowhere.com", to_address=None,
                                  subject="hi", body="who is this?", received_at=NOW)
        out = route_inbound_impl(db_session, stranger, gmail_account)
        assert out.startswith("unmatched_")
        reply = db_session.execute(select(m.InboundReply)).scalar_one()
        assert reply.lead_id is None and reply.from_address == "stranger@nowhere.com"


class TestPolling:
    def test_poll_routes_all_and_advances_cursor(self, db_session, enrolled,
                                                 verified_leads, fake_channel,
                                                 fake_claude, gmail_account):
        lead = verified_leads[0]
        _sent_first_message(db_session, enrolled, lead, fake_channel)
        fake_channel.inbox = [_inbound(lead, "sounds great")]
        handled = poll_account_replies_impl(db_session, gmail_account,
                                            channel=fake_channel, now=NOW)
        assert handled == 1
        assert gmail_account.last_poll_at == NOW


class TestPolicyBounceClassification:
    """GAP-OUT-25: a delivery-status notice refused by Exchange/Microsoft for
    OUR sender reputation or policy standing (RFC 3463 class X.7.y, e.g.
    550 5.7.708) is NOT the recipient's fault, and must not be treated like
    a hard bounce: the lead keeps sending, its enrollment is not stopped,
    and the campaign's bounce rate never counts it. A genuine address-class
    bounce (X.1.y and everything else) is unaffected -- see
    TestClassificationRouting.test_bounce_reply_records_and_checks_rate for
    the no-status-at-all case, which already proves the fallback path."""

    def _ndr(self, lead, msg, *, status, recipient=None):
        return InboundMessage(
            provider_message_id="b1", thread_ref=msg.thread_ref,
            from_address="mailer-daemon@googlemail.com", to_address=None,
            subject="Delivery Status Notification",
            body="delivery failed", received_at=NOW,
            raw={"bounce": {"status": status,
                            "recipient": recipient or lead.email}},
        )

    def test_reputation_bounce_spares_the_lead(self, db_session, enrolled,
                                               verified_leads, fake_channel,
                                               fake_claude, gmail_account):
        lead = verified_leads[2]
        msg = _sent_first_message(db_session, enrolled, lead, fake_channel)
        fake_claude.reply_verdicts["delivery failed"] = "bounce"
        strategy_state_before = enrolled.strategy.campaign_state

        out = route_inbound_impl(db_session, self._ndr(lead, msg, status="5.7.708"),
                                 gmail_account)

        assert out == "policy_bounce"
        assert lead.status is not m.LeadStatus.DROPPED, \
            "the lead's own address was never at fault"
        assert _enrollment(db_session, lead).status is m.EnrollmentStatus.ACTIVE
        assert msg.status is m.MessageStatus.REJECTED_DOWNSTREAM, \
            "not SENT (it was not delivered) and not BOUNCED (not the lead's fault)"
        events = [o.event for o in db_session.execute(
            select(m.Outcome).where(m.Outcome.lead_id == lead.id)).scalars()]
        assert m.OutcomeEvent.DELIVERY_REJECTED in events
        assert m.OutcomeEvent.BOUNCED not in events, \
            "must never feed check_bounce_rate's numerator"
        assert enrolled.strategy.campaign_state == strategy_state_before

    def test_transient_policy_bounce_also_spares_the_lead(
            self, db_session, enrolled, verified_leads, fake_channel,
            fake_claude, gmail_account):
        """Class 4 (persistent transient failure) with subject 7 is still a
        policy/reputation code, not an address problem -- the SUBJECT digit
        is what matters, not the class digit."""
        lead = verified_leads[1]
        msg = _sent_first_message(db_session, enrolled, lead, fake_channel)
        fake_claude.reply_verdicts["delivery failed"] = "bounce"

        out = route_inbound_impl(db_session, self._ndr(lead, msg, status="4.7.1"),
                                 gmail_account)

        assert out == "policy_bounce"
        assert msg.status is m.MessageStatus.REJECTED_DOWNSTREAM

    def test_address_bounce_with_a_status_code_is_unaffected(
            self, db_session, enrolled, verified_leads, fake_channel,
            fake_claude, gmail_account):
        """Regression: a bounce whose DSN DOES carry a status, but one whose
        subject digit names the recipient's ADDRESS (X.1.y), must still be
        treated exactly as before this fix."""
        lead = verified_leads[0]
        msg = _sent_first_message(db_session, enrolled, lead, fake_channel)
        fake_claude.reply_verdicts["delivery failed"] = "bounce"

        out = route_inbound_impl(db_session, self._ndr(lead, msg, status="5.1.1"),
                                 gmail_account)

        assert out == "bounce"
        assert lead.status is m.LeadStatus.DROPPED
        assert _enrollment(db_session, lead).status is m.EnrollmentStatus.STOPPED
        assert msg.status is m.MessageStatus.BOUNCED
        events = [o.event for o in db_session.execute(
            select(m.Outcome).where(m.Outcome.lead_id == lead.id)).scalars()]
        assert m.OutcomeEvent.BOUNCED in events


class TestIsPolicyClassBounce:
    """Unit coverage for the RFC 3463 subject-digit check itself, isolated
    from routing so the boundary cases are cheap to assert."""

    @pytest.mark.parametrize("status", ["5.7.708", "4.7.1", "5.7.1", "2.7.0"])
    def test_subject_seven_is_policy(self, status):
        assert engine.is_policy_class_bounce(status) is True

    @pytest.mark.parametrize("status", [
        "5.1.1",   # bad address
        "5.2.1",   # mailbox full/disabled
        "5.0.0",   # unspecified
        None,
        "",
        "not-a-code",
        "5.7",     # missing the detail digit -- not a valid 3-part code
    ])
    def test_everything_else_is_not_policy(self, status):
        assert engine.is_policy_class_bounce(status) is False
