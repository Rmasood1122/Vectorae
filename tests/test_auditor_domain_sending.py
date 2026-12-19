"""The sending domain: what left, from which mailbox, under whose approval.

Fixtures are this account's MEASURED shape on 2026-12-18 -- nine mailboxes,
eight active, every display name null or empty, 183 sent, both strategies
paused -- with synthetic addresses (R-S5).
"""
from __future__ import annotations

import pytest

from auditor import collect as c
from auditor import readonly as ro
from auditor.domains import sending

NINE_MAILBOXES = {
    "summary": "9 SMTP mailbox(es), 8 active.", "count": 9, "active_count": 8,
    "accounts": [
        {"id": "mb-1", "email_address": "akash@example.com", "display_name": None,
         "daily_limit": 25, "is_active": True, "sends_today": 2,
         "created_at": "2026-12-13T19:04:24+00:00"},
        {"id": "mb-2", "email_address": "carla@example.com", "display_name": None,
         "daily_limit": 25, "is_active": True, "sends_today": 2,
         "created_at": "2026-12-15T18:44:10+00:00"},
        {"id": "mb-3", "email_address": "john@example.com", "display_name": "",
         "daily_limit": 25, "is_active": True, "sends_today": 1,
         "created_at": "2026-12-16T17:24:04+00:00"},
        {"id": "mb-9", "email_address": "CarlaDuggan@example.com", "display_name": "",
         "daily_limit": 25, "is_active": False, "sends_today": 0,
         "created_at": "2026-12-16T17:28:39+00:00"},
    ],
}

NO_HOLDS = {"total": 0, "limit": 50, "offset": 0, "has_more": False, "items": []}

APPROVAL_OK = {"status": "approved", "valid_until": "2026-12-18T23:59:59+00:00",
               "approved_channels": ["email"], "queued": {}, "queued_total": 0}


def _run(**override):
    data = {"list_smtp_accounts": NINE_MAILBOXES,
            "list_messages": NO_HOLDS,
            "get_send_approval_state": APPROVAL_OK,
            "get_pre_auth": {"active": False}}
    data.update(override)
    view = c.view_for(c.FixtureCollector(data=data), reads=sending.READS)
    return sending.run(view, now="2026-12-18T19:00:00+00:00")


def _codes(obs):
    return {o.check_id for o in obs}


class TestTheBoundary:
    def test_it_declares_only_allowlisted_reads(self):
        for tool in sending.READS:
            ro.guard(tool)

    def test_it_does_not_reach_into_another_domain(self):
        assert "list_leads" not in sending.READS
        assert "list_sequences" not in sending.READS


class TestTheLiveDefect:
    def test_empty_display_names_are_found(self):
        obs = _run()
        assert "mailbox_display_name_missing" in _codes(obs)

    def test_null_and_empty_string_both_count(self):
        """Measured: two are null and the rest are "". A check that tested
        only `is None` would have reported 2 of 9 and read as minor."""
        found = [o for o in _run() if o.check_id == "mailbox_display_name_missing"][0]
        # Anchored, not a substring: the first version asserted `"3" in
        # statement`, which matched the "of 3" and so could not fail --
        # sabotaging the check to `is None` left it green. GAP-OUT-24's
        # shape, an assertion that cannot fail.
        assert found.statement.startswith("3 of 3 active"), found.statement

    def test_it_reaches_every_future_message_so_it_is_major(self):
        from auditor.record import ALL_FUTURE, severity
        found = [o for o in _run() if o.check_id == "mailbox_display_name_missing"][0]
        assert found.recipients_affected == ALL_FUTURE
        assert severity(found.money_at_risk_cents, found.recipients_affected,
                        found.legal_exposure) == "major"

    def test_the_escalation_asks_a_decidable_question_with_a_do_nothing(self):
        found = [o for o in _run() if o.check_id == "mailbox_display_name_missing"][0]
        assert found.escalation is not None
        assert len(found.escalation.options) >= 2
        assert any("nothing" in o.id for o in found.escalation.options)

    def test_a_named_mailbox_is_not_reported(self):
        named = {**NINE_MAILBOXES, "accounts": [
            {**a, "display_name": "Real Person"} for a in NINE_MAILBOXES["accounts"]]}
        assert "mailbox_display_name_missing" not in _codes(
            _run(list_smtp_accounts=named))


class TestWarmUp:
    def test_a_young_mailbox_above_the_ramp_is_reported(self):
        """GAP-OUT-28 flattened the ladder to 20/day for days 1-28; a cap of
        25 on a mailbox created days ago exceeds it."""
        assert "mailbox_cap_above_warmup" in _codes(_run())

    def test_an_old_mailbox_is_not(self):
        old = {**NINE_MAILBOXES, "accounts": [
            {**a, "created_at": "2025-01-01T00:00:00+00:00"}
            for a in NINE_MAILBOXES["accounts"]]}
        assert "mailbox_cap_above_warmup" not in _codes(_run(list_smtp_accounts=old))


class TestPoolExhaustion:
    def test_every_active_mailbox_at_its_cap_is_reported(self):
        capped = {**NINE_MAILBOXES, "accounts": [
            {**a, "sends_today": a["daily_limit"]} for a in NINE_MAILBOXES["accounts"]]}
        assert "sender_pool_at_cap" in _codes(_run(list_smtp_accounts=capped))

    def test_a_pool_with_headroom_is_not(self):
        assert "sender_pool_at_cap" not in _codes(_run())

    def test_no_active_mailbox_at_all_is_reported(self):
        off = {**NINE_MAILBOXES, "active_count": 0, "accounts": [
            {**a, "is_active": False} for a in NINE_MAILBOXES["accounts"]]}
        codes = _codes(_run(list_smtp_accounts=off))
        assert "no_active_mailbox" in codes
        # and the per-mailbox checks must not also fire on a dead pool
        assert "sender_pool_at_cap" not in codes


class TestApproval:
    def test_a_long_dated_approval_with_no_pre_auth_diverges(self):
        """GAP-LV-09's shape: a cancelled pre-auth whose long-dated daily
        record returned the next day."""
        codes = _codes(_run(get_send_approval_state={
            **APPROVAL_OK, "valid_until": "2026-12-31T23:59:59+00:00"}))
        assert "send_approval_diverged" in codes

    def test_todays_approval_is_not_a_divergence(self):
        assert "send_approval_diverged" not in _codes(_run())

    def test_mail_queued_on_an_unapproved_channel_is_reported(self):
        codes = _codes(_run(get_send_approval_state={
            **APPROVAL_OK, "status": "pending", "approved_channels": [],
            "queued": {"email": 196}, "queued_total": 196}))
        assert "queued_on_unapproved_channel" in codes

    def test_the_queued_counts_are_read_from_the_right_key(self):
        """get_send_approval_state's own summary line reads `queued_counts`,
        a key the service never returns -- it writes `queued` -- so the
        summary always prints `Queued: {}`. A model reading only the summary
        sees nothing queued. Read the field, never the sentence."""
        found = [o for o in _run(get_send_approval_state={
            **APPROVAL_OK, "status": "pending", "approved_channels": [],
            "queued": {"email": 196}, "queued_total": 196})
            if o.check_id == "queued_on_unapproved_channel"][0]
        assert "196" in found.statement


class TestStuckSending:
    def test_a_message_stuck_in_sending_is_reported(self):
        stuck = {"total": 1, "limit": 50, "offset": 0, "has_more": False,
                 "items": [{"id": "m-1", "status": "sending",
                            "scheduled_at": "2026-12-18T09:00:00+00:00"}]}
        assert "messages_stuck_sending" in _codes(_run(list_messages=stuck))


class TestEveryFindingIsEvidenced:
    def test_each_carries_a_live_handle_and_no_address(self):
        from auditor import supervisors as sup
        for obs in _run():
            v = sup.check_evidence(obs)
            assert v.passed, f"{obs.check_id}: {v.reason}"


class TestAFailedReadIsNotSilence:
    def test_a_missing_answer_raises_rather_than_reporting_nothing(self):
        view = c.view_for(c.FixtureCollector(data={}), reads=sending.READS)
        with pytest.raises(c.CollectionFailed):
            sending.run(view, now="2026-12-18T19:00:00+00:00")


class TestTheCompletedStatement:
    """The owner's own question, wired. The engine had NO caller before
    this -- a working engine nobody could reach, which is the defect family
    this whole service exists to find, and it was true of my own code.
    """

    def _with_mail(self, sent=183, bounced=0):
        def page(n):
            return {"total": n, "limit": 50, "offset": 0, "has_more": False,
                    "items": [{"id": f"m-{i}", "status": "sent"} for i in range(n)]}
        return {"list_smtp_accounts": NINE_MAILBOXES,
                "list_messages": NO_HOLDS,                     # sending, etc.
                "list_messages:status=sent": page(sent),
                "list_messages:status=bounced": page(bounced),
                "get_send_approval_state": APPROVAL_OK,
                "get_pre_auth": {"active": False}}

    def _run(self, **over):
        data = self._with_mail()
        data.update(over)
        view = c.view_for(c.FixtureCollector(data=data), reads=sending.READS)
        return sending.run(view, now="2026-12-18T19:00:00+00:00")

    def test_the_statement_is_produced_when_mail_has_been_sent(self):
        found = [o for o in self._run()
                 if o.check_id == "reply_silence_cannot_be_explained"]
        assert found, "the statement engine still has no caller"

    def test_it_counts_transmitted_mail_not_just_SENT(self):
        """A bounced message WAS transmitted."""
        data = self._with_mail(sent=180, bounced=3)
        found = [o for o in self._run(**data)
                 if o.check_id == "reply_silence_cannot_be_explained"][0]
        assert found.statement.startswith("183 emails"), found.statement

    def test_it_refuses_to_say_nobody_replied(self):
        found = [o for o in self._run()
                 if o.check_id == "reply_silence_cannot_be_explained"][0]
        low = found.statement.lower()
        assert "cannot tell" in low
        assert "nobody replied" not in low

    def test_it_names_the_missing_field_as_the_remedy(self):
        found = [o for o in self._run()
                 if o.check_id == "reply_silence_cannot_be_explained"][0]
        assert "poll state" in found.suggested_fix.lower()
        assert any("last_poll_at" in e.ref for e in found.evidence)

    def test_no_mail_means_no_statement(self):
        """An empty window is a statement about SENDING, not about replies."""
        quiet = self._with_mail()
        quiet["list_messages:status=sent"] = NO_HOLDS
        quiet["list_messages:status=bounced"] = NO_HOLDS
        assert "reply_silence_cannot_be_explained" not in _codes(self._run(**quiet))

    def test_the_status_filters_are_really_distinguished(self):
        """Guards the fixture change itself: before it, one page answered
        every status, so a non-empty sent page also tripped the stuck-sending
        check and this whole class would have been measuring nothing."""
        codes = _codes(self._run())
        assert "messages_stuck_sending" not in codes
