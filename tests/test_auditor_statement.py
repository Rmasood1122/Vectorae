"""Statement completion: "200 mails sent with no reply" -> a verified sentence.

The owner's example. The engine fills six slots from observed state,
re-derives every number with a SECOND derivation, and refuses to assert when
the two disagree or the window holds no data.

The distinction the whole thing is for: zero replies supports exactly one of
two statements, and they are different findings with different fixes --
"nobody replied", which is only assertable when every mailbox that carried
the window's sends was being READ for replies across it, and "we cannot see
replies", which is the honest answer otherwise.
"""
from __future__ import annotations

import pytest

from auditor import statement as st


def _facts(**kw):
    base = dict(
        sent=200, sent_verification=200, window_days=7, scope_label="TopLine",
        bounced=0, rejected_downstream=0, awaiting_review=0,
        inbound_replies=0, attributed_replies=0,
        mailboxes=[st.Mailbox("mb-1", "carla@example.com", polled=True, error=None)],
        sends_by_mailbox={"mb-1": 200},
    )
    base.update(kw)
    return st.Facts(**base)


class TestTheSlots:
    def test_a_vague_observation_starts_with_unknowns(self):
        slots = st.slots_from({"metric": "sent", "count": 200, "negative": "no_reply"})
        assert slots["count"] == 200
        assert slots["window"] is None and slots["scope"] is None
        assert slots["comparison"] is None

    def test_no_slot_is_invented(self):
        slots = st.slots_from({"metric": "sent", "count": 200})
        assert not any(v == "" for v in slots.values())

    def test_sent_means_transmitted_not_just_SENT(self):
        """A bounced message WAS transmitted. Counting MessageStatus.SENT
        alone undercounts "mails sent" by exactly the bounces -- the first
        place a naive implementation gets the owner's number wrong."""
        assert set(st.TRANSMITTED) == {"sent", "bounced", "rejected_downstream"}


class TestVerification:
    def test_two_agreeing_derivations_assert(self):
        out = st.complete(_facts())
        assert out.verdict == "asserted", out.why

    def test_disagreeing_derivations_refuse(self):
        out = st.complete(_facts(sent=200, sent_verification=187))
        assert out.verdict == "insufficient_evidence"
        assert "200" in out.why and "187" in out.why

    def test_an_empty_window_is_not_nobody_replied(self):
        out = st.complete(_facts(sent=0, sent_verification=0))
        assert out.verdict == "insufficient_evidence"
        assert "no mail" in out.why.lower()

    def test_a_refusal_names_the_rule_and_both_numbers(self):
        out = st.complete(_facts(sent=200, sent_verification=187))
        assert out.rule is not None and out.rule > 0


class TestReplyObservability:
    def test_an_unpolled_mailbox_means_we_CANNOT_SEE_replies(self):
        out = st.complete(_facts(mailboxes=[
            st.Mailbox("mb-1", "carla@example.com", polled=False, error=None)]))
        assert out.reply_observability == "blind"
        assert "cannot see" in out.statement.lower()
        assert "nobody replied" not in out.statement.lower()

    def test_a_mailbox_with_an_imap_error_is_blind_too(self):
        out = st.complete(_facts(mailboxes=[
            st.Mailbox("mb-1", "c@example.com", polled=True, error="IMAP login rejected")]))
        assert out.reply_observability == "blind"

    def test_a_polled_mailbox_and_zero_replies_IS_nobody_replied(self):
        out = st.complete(_facts())
        assert out.reply_observability == "observed"
        assert "nobody replied" in out.statement.lower()

    def test_a_mixed_pool_is_partial_and_counts_the_blind_sends(self):
        out = st.complete(_facts(
            mailboxes=[st.Mailbox("mb-1", "a@example.com", polled=True, error=None),
                       st.Mailbox("mb-2", "b@example.com", polled=False, error=None)],
            sends_by_mailbox={"mb-1": 120, "mb-2": 80}))
        assert out.reply_observability == "partial"
        assert "80" in out.statement

    def test_even_observed_carries_the_permanent_floor(self):
        """A reply answered from the owner's phone, or to a mailbox we never
        read, leaves no row anywhere. Nothing records it, so the no-reply
        claim has a floor that must be stated, not inferred."""
        out = st.complete(_facts())
        assert "outside" in out.floor.lower()


class TestInboundThatIsNotADisagreement:
    def test_an_out_of_office_without_an_outcome_is_reconciled(self):
        """_route_inbound stores an InboundReply for EVERY inbound, then
        returns before writing Outcome(REPLIED) for automated_response,
        unsubscribe_request, bounce and out_of_office. So
        count(inbound) > count(REPLIED) is NORMAL and is not a data
        disagreement."""
        out = st.complete(_facts(inbound_replies=3, attributed_replies=0))
        assert out.verdict == "asserted", out.why
        assert "3" in out.statement


class TestWhyNotEnumeratesOnlyMeasuredCauses:
    def test_a_cause_with_a_zero_count_is_absent(self):
        out = st.complete(_facts(bounced=0, rejected_downstream=0))
        assert all(c.count > 0 for c in out.causes)

    def test_a_reputation_rejection_is_reported_as_OUR_standing(self):
        out = st.complete(_facts(rejected_downstream=102))
        codes = {c.code: c for c in out.causes}
        assert "sender_reputation_rejection" in codes
        assert "our" in codes["sender_reputation_rejection"].detail.lower()

    def test_held_in_review_is_a_shortfall_not_a_silence(self):
        """Those were never sent, so they cannot be part of a 'sent' count."""
        out = st.complete(_facts(awaiting_review=354))
        codes = {c.code for c in out.causes}
        assert "held_in_review_queue" in codes

    def test_spam_placement_is_never_asserted(self):
        """Not measurable. Proxies only, and a proxy is not evidence."""
        out = st.complete(_facts())
        assert "spam_placement" not in {c.code for c in out.causes}
        assert "spam_placement" in out.unmeasured


class TestWhenThePollStateItselfCannotBeRead:
    """A third answer, and this deployment's real one.

    `list_smtp_accounts` returns id, address, display name, host, port, tls,
    daily limit, is_active, sends_today and created_at -- and NO
    `last_poll_at` and NO `imap_last_error`. So through the read-only
    connector the auditor cannot tell whether any mailbox is being read for
    replies at all.

    That is NOT the same as "no mailbox was being read", and conflating the
    two is how a tool ends up asserting something it merely could not see.
    """

    def test_an_unreadable_poll_state_is_its_own_verdict(self):
        out = st.complete(_facts(poll_state_readable=False))
        assert out.reply_observability == "unknown"

    def test_it_says_the_poll_state_is_unreadable_not_that_nobody_read_it(self):
        out = st.complete(_facts(poll_state_readable=False))
        low = out.statement.lower()
        assert "cannot tell" in low
        assert "nobody replied" not in low
        assert "no mailbox that carried them was being read" not in low

    def test_it_never_claims_zero_replies_from_an_unreadable_surface(self):
        out = st.complete(_facts(poll_state_readable=False, inbound_replies=0))
        assert "nobody replied" not in out.statement.lower()

    def test_a_readable_poll_state_is_unaffected(self):
        out = st.complete(_facts())
        assert out.reply_observability == "observed"
