"""GAP-OUT-23: a follow-up threads to the previous email by its Message-ID.

`_thread_ref_for_followup` chose the previous email with
`Message.thread_ref.isnot(None)` -- a GMAIL threadId. `SmtpChannel.send`
returns none (`app/services/smtp_channel.py`) and Microsoft Graph answers
`/me/sendMail` with 202 and no body, so for the FIRST-CHOICE sender (custom
SMTP, M-70) the helper returned None before it reached the
`reply_headers(prev.rfc_message_id, prev.rfc_references)` line two below, and
every step-2+ email left with no `In-Reply-To` and no `References`. The
Message-ID was already being stored, so only the predicate was wrong.

Spec: docs/features/followup-threading.md.
"""

from __future__ import annotations

from app.db import models as m
from app.workers.outreach_tasks import _thread_ref_for_followup
from tests.conftest import NOW


def _msg(db, sequence, lead, step_no, *, thread_ref=None, rfc_message_id=None,
         rfc_references=None, channel=m.ChannelType.EMAIL,
         status=m.MessageStatus.SENT):
    msg = m.Message(sequence_id=sequence.id, lead_id=lead.id, channel=channel,
                    step_no=step_no, template=f"Step {step_no} brief",
                    subject=f"Subject {step_no}", body="Body", status=status,
                    thread_ref=thread_ref, rfc_message_id=rfc_message_id,
                    rfc_references=rfc_references, sent_at=NOW)
    db.add(msg)
    db.commit()
    return msg


def _pending(db, sequence, lead, step_no):
    return _msg(db, sequence, lead, step_no, status=m.MessageStatus.SCHEDULED)


def _enrol(db, sequence, lead, current_step=1):
    """The send path cancels a message with no live enrollment
    (`cancelled_stopped`), so an end-to-end follow-up needs one."""
    row = m.SequenceEnrollment(sequence_id=sequence.id, lead_id=lead.id,
                               status=m.EnrollmentStatus.ACTIVE,
                               current_step=current_step, planned_steps=3, steps_sent=1)
    db.add(row)
    db.commit()
    return row


class TestThreadRefForFollowup:
    def test_a_followup_after_an_smtp_send_threads(
            self, db_session, email_sequence, verified_leads):
        """The defect. An SMTP send stores a Message-ID and no threadId."""
        lead = verified_leads[0]
        _msg(db_session, email_sequence, lead, 1,
             rfc_message_id="<step1@mail.example.com>")
        nxt = _pending(db_session, email_sequence, lead, 2)
        headers: dict = {}
        assert _thread_ref_for_followup(db_session, nxt, headers) is None
        assert headers["In-Reply-To"] == "<step1@mail.example.com>"
        assert headers["References"] == "<step1@mail.example.com>"

    def test_a_microsoft_send_threads_the_same_way(
            self, db_session, email_sequence, verified_leads):
        """Graph's 202 carries no id either, so it takes the same path."""
        lead = verified_leads[0]
        _msg(db_session, email_sequence, lead, 1,
             rfc_message_id="<AM0P@eurprd.outlook.com>",
             rfc_references="<earlier@mail.example.com>")
        nxt = _pending(db_session, email_sequence, lead, 2)
        headers: dict = {}
        _thread_ref_for_followup(db_session, nxt, headers)
        assert headers["In-Reply-To"] == "<AM0P@eurprd.outlook.com>"
        assert headers["References"] == ("<earlier@mail.example.com> "
                                         "<AM0P@eurprd.outlook.com>")

    def test_gmail_is_unchanged(self, db_session, email_sequence, verified_leads):
        """Regression guard: Gmail still gets its threadId AND the headers."""
        lead = verified_leads[0]
        _msg(db_session, email_sequence, lead, 1, thread_ref="th-1",
             rfc_message_id="<CAB+step1@mail.gmail.com>")
        nxt = _pending(db_session, email_sequence, lead, 2)
        headers: dict = {}
        assert _thread_ref_for_followup(db_session, nxt, headers) == "th-1"
        assert headers["In-Reply-To"] == "<CAB+step1@mail.gmail.com>"

    def test_a_threadid_with_no_message_id_still_works(
            self, db_session, email_sequence, verified_leads):
        """A Gmail send from before migration 0096: threadId only, as before."""
        lead = verified_leads[0]
        _msg(db_session, email_sequence, lead, 1, thread_ref="th-old")
        nxt = _pending(db_session, email_sequence, lead, 2)
        headers: dict = {}
        assert _thread_ref_for_followup(db_session, nxt, headers) == "th-old"
        assert headers == {}

    def test_control_neither_id_means_no_threading(
            self, db_session, email_sequence, verified_leads):
        """Widening the predicate must not invent a header out of nothing."""
        lead = verified_leads[0]
        _msg(db_session, email_sequence, lead, 1)
        nxt = _pending(db_session, email_sequence, lead, 2)
        headers: dict = {}
        assert _thread_ref_for_followup(db_session, nxt, headers) is None
        assert headers == {}

    def test_a_malformed_message_id_emits_no_header(
            self, db_session, email_sequence, verified_leads):
        """reply_headers fails closed, so a junk id cannot reach the wire."""
        lead = verified_leads[0]
        _msg(db_session, email_sequence, lead, 1, rfc_message_id="not an id")
        nxt = _pending(db_session, email_sequence, lead, 2)
        headers: dict = {}
        assert _thread_ref_for_followup(db_session, nxt, headers) is None
        assert headers == {}

    def test_the_newest_eligible_step_wins_and_an_old_threadid_is_not_resurrected(
            self, db_session, email_sequence, verified_leads):
        """A mailbox change mid-sequence: step 1 Gmail, step 2 SMTP, step 3 asks."""
        lead = verified_leads[0]
        _msg(db_session, email_sequence, lead, 1, thread_ref="th-1",
             rfc_message_id="<step1@mail.gmail.com>")
        _msg(db_session, email_sequence, lead, 2,
             rfc_message_id="<step2@mail.example.com>")
        nxt = _pending(db_session, email_sequence, lead, 3)
        headers: dict = {}
        assert _thread_ref_for_followup(db_session, nxt, headers) is None
        assert headers["In-Reply-To"] == "<step2@mail.example.com>"

    def test_step_one_never_threads(self, db_session, email_sequence, verified_leads):
        lead = verified_leads[0]
        first = _pending(db_session, email_sequence, lead, 1)
        headers: dict = {}
        assert _thread_ref_for_followup(db_session, first, headers) is None
        assert headers == {}

    def test_a_non_email_previous_step_is_ignored(
            self, db_session, email_sequence, verified_leads):
        """A WhatsApp number is not a threadId and not an RFC Message-ID."""
        lead = verified_leads[0]
        _msg(db_session, email_sequence, lead, 1, channel=m.ChannelType.WHATSAPP,
             rfc_message_id="<wa@example.com>")
        nxt = _pending(db_session, email_sequence, lead, 2)
        headers: dict = {}
        assert _thread_ref_for_followup(db_session, nxt, headers) is None
        assert headers == {}

    def test_another_leads_previous_email_is_not_used(
            self, db_session, email_sequence, verified_leads):
        lead, other = verified_leads[0], verified_leads[1]
        _msg(db_session, email_sequence, other, 1,
             rfc_message_id="<other@mail.example.com>")
        nxt = _pending(db_session, email_sequence, lead, 2)
        headers: dict = {}
        assert _thread_ref_for_followup(db_session, nxt, headers) is None
        assert headers == {}

    def test_another_sequences_previous_email_is_not_used(
            self, db_session, email_sequence, verified_strategy, verified_leads):
        lead = verified_leads[0]
        other = m.Sequence(strategy_id=verified_strategy.id,
                           channel=m.ChannelType.EMAIL, name="Other",
                           status=m.SequenceStatus.ACTIVE)
        db_session.add(other)
        db_session.commit()
        _msg(db_session, other, lead, 1, rfc_message_id="<elsewhere@mail.example.com>")
        nxt = _pending(db_session, email_sequence, lead, 2)
        headers: dict = {}
        assert _thread_ref_for_followup(db_session, nxt, headers) is None
        assert headers == {}


class TestTheRealSendPath:
    """The unit tests above pin the predicate. These pin the BYTES: a defect
    that only shows in the predicate's return value is not proof that an email
    leaves with the header on it (M-91 -- a tool whose refusal path is tested
    can still crash on success)."""

    def test_a_followup_after_an_smtp_send_goes_out_threaded(
            self, db_session, email_sequence, verified_leads, gmail_account, fake_channel,
            monkeypatch, fake_claude):
        from app.workers import outreach_tasks

        lead = verified_leads[0]
        # Step 1 as a CUSTOM SMTP mailbox leaves it: a Message-ID, no threadId.
        _msg(db_session, email_sequence, lead, 1,
             rfc_message_id="<step1@mail.example.com>",
             rfc_references="<zero@mail.example.com>")
        _enrol(db_session, email_sequence, lead)
        step2 = _pending(db_session, email_sequence, lead, 2)
        step2.body = "Following up on my note."
        step2.subject = "Re: quick question"
        step2.scheduled_at = NOW
        db_session.commit()

        monkeypatch.setattr(outreach_tasks, "_get_channel", lambda s, a: fake_channel)
        outreach_tasks.send_message_impl(db_session, step2.id, channel=fake_channel, now=NOW)

        assert fake_channel.sent, "nothing was handed to the channel"
        out = fake_channel.sent[-1]
        assert out.headers["In-Reply-To"] == "<step1@mail.example.com>"
        assert out.headers["References"] == ("<zero@mail.example.com> "
                                             "<step1@mail.example.com>")
        # And the bytes an SMTP mailbox would transmit carry them.
        from app.integrations.gmail import build_mime

        mime = build_mime("me@leadpilot.dev", out)
        assert mime["In-Reply-To"] == "<step1@mail.example.com>"
        assert "<step1@mail.example.com>" in mime["References"]

    def test_the_unsubscribe_headers_are_still_on_the_wire(
            self, db_session, email_sequence, verified_leads, gmail_account, fake_channel,
            monkeypatch, fake_claude):
        """R-L2: widening the parent query must not disturb the footer path."""
        from app.workers import outreach_tasks

        lead = verified_leads[1]
        _msg(db_session, email_sequence, lead, 1, rfc_message_id="<s1@mail.example.com>")
        _enrol(db_session, email_sequence, lead)
        step2 = _pending(db_session, email_sequence, lead, 2)
        step2.body = "Following up."
        step2.scheduled_at = NOW
        db_session.commit()

        monkeypatch.setattr(outreach_tasks, "_get_channel", lambda s, a: fake_channel)
        outreach_tasks.send_message_impl(db_session, step2.id, channel=fake_channel, now=NOW)

        out = fake_channel.sent[-1]
        assert "List-Unsubscribe" in out.headers
        assert out.headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
        assert out.headers["In-Reply-To"] == "<s1@mail.example.com>"
