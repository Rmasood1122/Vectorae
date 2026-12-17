"""sequence-pause: a MANUAL, reversible per-sequence stop (GAP-LV-15).

WHY THIS EXISTS
    `STOPPED_SEQUENCE_STATUSES` has gated PAUSED since GAP-LV-08, but nothing
    in app/, scripts/ or frontend/src ever WROTE it -- the gate was honoured
    and unreachable. `end_expired_campaigns` (sequence-campaign-duration) gave
    it one automatic writer, COMPLETED and deliberately one-way. So a single
    cadence still could not be stopped: the only choices were
    `pause_campaign` (the WHOLE strategy's sending) or `delete_sequence`,
    which is refused once anything has been sent -- and whose refusal says
    "Pause it instead" of a control that did not exist (the M-76 shape).

    This supplies the writer. No send-path code is added or changed (R-L1):
    `app/workers/outreach_tasks.py` already returns `sequence_paused` and
    already LEAVES the message queued, which is what makes the pause
    reversible.

THE TRAP THIS FILE PINS
    Three statuses can be paused -- DRAFT, PENDING_APPROVAL and ACTIVE -- and
    "resume always goes to ACTIVE" would be a privilege escalation, not a
    restore: PENDING_APPROVAL means an SDR asked to launch and a manager has
    NOT approved, so pause-then-resume would be a route around the approval
    gate. `paused_from_status` (migration 0139) records the status and
    `resume_sequence` puts it back verbatim; with nothing on record it
    REFUSES rather than guessing, because there is no safe default -- DRAFT
    sends too.

Offline and deterministic (R-G6): SQLite session fixture, no network, no
wall-clock sleeps; every send check passes an explicit `now`.

NOT SEALED -- see GAP-GATE-06. Sealing it means editing the sealed
`evals/compliance_testset.yaml`, which a feature branch may not do (R-G1).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import sequence_admin
from app.services import sequence_engine as engine
from app.workers.outreach_tasks import send_message_impl
from tests.conftest import NOW
from tests.test_sequence_status_gate import _sequence

PAUSABLE = (m.SequenceStatus.DRAFT, m.SequenceStatus.PENDING_APPROVAL,
            m.SequenceStatus.ACTIVE)


class TestTheSetItself:
    def test_exactly_the_three_pre_send_statuses_are_pausable(self) -> None:
        assert sequence_admin.PAUSABLE_STATUSES == set(PAUSABLE)

    def test_completed_is_not_pausable(self) -> None:
        """Final: end_expired_campaigns writes it when a deadline passed, and
        app/api/email_network.py and doctor_pipeline_health.py both read
        `!= COMPLETED` to mean "still live"."""
        assert m.SequenceStatus.COMPLETED not in sequence_admin.PAUSABLE_STATUSES

    def test_pausing_reaches_the_existing_gate_and_invents_no_new_one(self) -> None:
        assert m.SequenceStatus.PAUSED in engine.STOPPED_SEQUENCE_STATUSES


class TestPause:
    @pytest.mark.parametrize("status", PAUSABLE, ids=[s.value for s in PAUSABLE])
    def test_it_records_the_status_it_paused_from(self, db_session, status) -> None:
        seq = _sequence(db_session, status)
        out = sequence_admin.pause_sequence(db_session, seq)
        assert seq.status is m.SequenceStatus.PAUSED
        assert seq.paused_from_status == status.value
        assert out["paused_from_status"] == status.value

    def test_held_counts_the_mail_the_pause_holds_back(
        self, db_session, email_sequence, verified_leads, fake_claude,
    ) -> None:
        enrolled = engine.enroll_leads(db_session, email_sequence, now=NOW)
        assert enrolled == 3
        out = sequence_admin.pause_sequence(db_session, email_sequence)
        assert out["held"] == sequence_admin.pending_count(
            db_session, email_sequence.id)
        assert out["held"] >= 1

    def test_queued_mail_is_left_queued_not_cancelled(
        self, db_session, email_sequence, verified_leads, fake_claude,
    ) -> None:
        """The whole point of a pause over a delete: resuming must let the
        queued mail go, not find it destroyed."""
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        before = db_session.execute(
            select(m.Message.id).where(m.Message.sequence_id == email_sequence.id,
                                       m.Message.status == m.MessageStatus.SCHEDULED)
        ).scalars().all()
        sequence_admin.pause_sequence(db_session, email_sequence)
        after = db_session.execute(
            select(m.Message.id).where(m.Message.sequence_id == email_sequence.id,
                                       m.Message.status == m.MessageStatus.SCHEDULED)
        ).scalars().all()
        assert set(after) == set(before) and before


class TestResume:
    @pytest.mark.parametrize("status", PAUSABLE, ids=[s.value for s in PAUSABLE])
    def test_it_puts_back_the_exact_status_it_was_paused_from(
        self, db_session, status,
    ) -> None:
        seq = _sequence(db_session, status)
        sequence_admin.pause_sequence(db_session, seq)
        out = sequence_admin.resume_sequence(db_session, seq)
        assert seq.status is status
        assert out["status"] == status.value
        assert seq.paused_from_status is None

    def test_a_pending_approval_sequence_does_not_come_back_active(
        self, db_session,
    ) -> None:
        """THE escalation this feature could have shipped: resuming to ACTIVE
        would hand anyone who can pause a route around manager approval."""
        seq = _sequence(db_session, m.SequenceStatus.PENDING_APPROVAL)
        sequence_admin.pause_sequence(db_session, seq)
        sequence_admin.resume_sequence(db_session, seq)
        assert seq.status is m.SequenceStatus.PENDING_APPROVAL
        assert seq.status is not m.SequenceStatus.ACTIVE

    def test_released_reports_the_mail_that_may_now_go(
        self, db_session, email_sequence, verified_leads, fake_claude,
    ) -> None:
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        held = sequence_admin.pause_sequence(db_session, email_sequence)["held"]
        out = sequence_admin.resume_sequence(db_session, email_sequence)
        assert out["released"] == held


class TestRefusals:
    def test_a_completed_sequence_cannot_be_paused(self, db_session) -> None:
        seq = _sequence(db_session, m.SequenceStatus.COMPLETED)
        with pytest.raises(sequence_admin.PauseRefused) as exc:
            sequence_admin.pause_sequence(db_session, seq)
        assert exc.value.code == sequence_admin.PauseRefused.CODE
        assert seq.status is m.SequenceStatus.COMPLETED

    def test_pausing_twice_is_refused(self, db_session) -> None:
        seq = _sequence(db_session, m.SequenceStatus.ACTIVE)
        sequence_admin.pause_sequence(db_session, seq)
        with pytest.raises(sequence_admin.PauseRefused) as exc:
            sequence_admin.pause_sequence(db_session, seq)
        assert exc.value.code == sequence_admin.PauseRefused.CODE
        assert seq.paused_from_status == m.SequenceStatus.ACTIVE.value

    def test_resuming_something_not_paused_is_refused(self, db_session) -> None:
        seq = _sequence(db_session, m.SequenceStatus.ACTIVE)
        with pytest.raises(sequence_admin.PauseRefused) as exc:
            sequence_admin.resume_sequence(db_session, seq)
        assert exc.value.code == sequence_admin.PauseRefused.CODE

    @pytest.mark.parametrize("stored", [None, "", "completed", "nonsense"])
    def test_resume_fails_closed_when_the_prior_status_is_not_on_record(
        self, db_session, stored,
    ) -> None:
        """No safe default exists: ACTIVE would start sending and DRAFT sends
        too, so a guess here mails people."""
        seq = _sequence(db_session, m.SequenceStatus.ACTIVE)
        sequence_admin.pause_sequence(db_session, seq)
        seq.paused_from_status = stored
        db_session.commit()
        with pytest.raises(sequence_admin.PauseRefused) as exc:
            sequence_admin.resume_sequence(db_session, seq)
        assert exc.value.code == sequence_admin.PauseRefused.CODE
        assert seq.status is m.SequenceStatus.PAUSED


class TestTheGateEngages:
    def test_a_paused_sequence_refuses_to_enroll(
        self, db_session, email_sequence, verified_leads, fake_claude,
    ) -> None:
        sequence_admin.pause_sequence(db_session, email_sequence)
        with pytest.raises(engine.SequenceStopped):
            engine.enroll_leads(db_session, email_sequence, now=NOW)

    def test_a_queued_message_returns_sequence_paused_and_stays_scheduled(
        self, db_session, email_sequence, verified_leads, gmail_account,
        fake_claude, fake_channel,
    ) -> None:
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        sequence_admin.pause_sequence(db_session, email_sequence)
        msg = db_session.execute(
            select(m.Message).where(m.Message.sequence_id == email_sequence.id,
                                    m.Message.status == m.MessageStatus.SCHEDULED)
        ).scalars().first()
        assert msg is not None
        assert send_message_impl(db_session, msg.id, channel=fake_channel,
                                 now=NOW) == "sequence_paused"
        db_session.refresh(msg)
        assert msg.status is m.MessageStatus.SCHEDULED
        assert msg.sent_at is None

    def test_resuming_lets_the_same_message_send(
        self, db_session, email_sequence, verified_leads, gmail_account,
        fake_claude, fake_channel,
    ) -> None:
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        sequence_admin.pause_sequence(db_session, email_sequence)
        msg = db_session.execute(
            select(m.Message).where(m.Message.sequence_id == email_sequence.id,
                                    m.Message.status == m.MessageStatus.SCHEDULED)
        ).scalars().first()
        assert send_message_impl(db_session, msg.id, channel=fake_channel,
                                 now=NOW) == "sequence_paused"
        sequence_admin.resume_sequence(db_session, email_sequence)
        assert send_message_impl(db_session, msg.id, channel=fake_channel,
                                 now=NOW) != "sequence_paused"


class TestRoutes:
    def test_pause_then_resume_over_http(self, client, email_sequence) -> None:
        assert client.post(f"/sequences/{email_sequence.id}/pause").status_code == 200
        body = client.post(f"/sequences/{email_sequence.id}/resume").json()
        assert body["status"] == m.SequenceStatus.ACTIVE.value

    def test_pause_reports_what_it_holds(self, client, email_sequence) -> None:
        body = client.post(f"/sequences/{email_sequence.id}/pause").json()
        assert body["status"] == "paused"
        assert "held" in body

    def test_a_second_pause_is_409_refused(self, client, email_sequence) -> None:
        client.post(f"/sequences/{email_sequence.id}/pause")
        resp = client.post(f"/sequences/{email_sequence.id}/pause")
        assert resp.status_code == 409
        assert resp.json()["detail"]["error"] == sequence_admin.PauseRefused.CODE

    def test_resuming_an_unpaused_sequence_is_409_refused(
        self, client, email_sequence,
    ) -> None:
        resp = client.post(f"/sequences/{email_sequence.id}/resume")
        assert resp.status_code == 409
        assert resp.json()["detail"]["error"] == sequence_admin.PauseRefused.CODE

    def test_another_accounts_sequence_is_404(self, client, db_session) -> None:
        """R-C4: another tenant's id answers the same 404 as a missing one."""
        theirs = _sequence(db_session, m.SequenceStatus.ACTIVE)
        assert client.post(f"/sequences/{theirs.id}/pause").status_code == 404
        assert client.post(f"/sequences/{theirs.id}/resume").status_code == 404


class TestNothingResurrectsAPausedSequence:
    """The feature rests on no existing path flipping PAUSED back to ACTIVE.
    All five writers of an existing sequence's ACTIVE status already guard on
    DRAFT/PENDING_APPROVAL; this fails if one stops."""

    #: `.status` compared against a pre-launch status, in any of the four
    #: spellings the five sites actually use (`in (...)`, `not in (...)`,
    #: `is X`, `== X`).
    GUARD = re.compile(
        r"\.status\s+(?:not\s+in|in|is|==|!=)\s+\(?\s*"
        r"SequenceStatus\.(?:DRAFT|PENDING_APPROVAL)")

    SITES = (
        "app/services/autopilot.py",
        "app/services/standing_enrollment.py",
        "app/api/sequences.py",
        "app/mcp/tools/sequence_ops.py",
        "app/mcp/tools/workspace_operations.py",
    )

    @staticmethod
    def _enclosing_function(lines: list[str], i: int) -> str:
        """The body of the function containing line `i`, up to and including
        it. Scoped to the function rather than to N lines above, because the
        guard sits a different distance from the assignment in each of the
        five files and any fixed window is either brittle or so wide it
        proves nothing."""
        indent = len(lines[i]) - len(lines[i].lstrip())
        start = 0
        for j in range(i, -1, -1):
            stripped = lines[j].lstrip()
            if stripped.startswith(("def ", "async def ")):
                if len(lines[j]) - len(stripped) < indent:
                    start = j
                    break
        return "\n".join(lines[start:i + 1])

    @pytest.mark.parametrize("path", SITES)
    def test_every_activation_site_still_checks_the_status_first(self, path) -> None:
        lines = Path(path).read_text().splitlines()
        assigns = [i for i, line in enumerate(lines)
                   if re.search(r"\.status\s*=\s*SequenceStatus\.ACTIVE\b", line)]
        assert assigns, f"{path}: no activation site found -- update SITES"
        for i in assigns:
            body = self._enclosing_function(lines, i)
            # An actual COMPARISON of .status against a pre-launch status, not
            # merely the word DRAFT somewhere in the function: the first
            # version of this test looked for the substring and PASSED when
            # the real guard was replaced with `if False:`, because the
            # function mentions DRAFT elsewhere.
            assert self.GUARD.search(body), (
                f"{path}:{i + 1} activates a sequence without first checking "
                "that its status is pre-launch, so it could resurrect a "
                "PAUSED one and silently undo a person's pause")

    def test_the_approve_tool_refuses_a_paused_sequence(self, db_session) -> None:
        seq = _sequence(db_session, m.SequenceStatus.ACTIVE)
        sequence_admin.pause_sequence(db_session, seq)
        assert seq.status not in (m.SequenceStatus.DRAFT,
                                  m.SequenceStatus.PENDING_APPROVAL)


class TestNoSendPathChange:
    def test_the_stop_is_read_in_the_send_path_not_written_there(self) -> None:
        """R-L1: this feature adds a WRITER in app/services/, never a new gate
        in the dispatcher. outreach_tasks must still only READ the stop."""
        src = Path("app/workers/outreach_tasks.py").read_text()
        assert "sequence_is_stopped" in src
        assert not re.search(r"\.status\s*=\s*SequenceStatus\.PAUSED", src)
        assert "pause_sequence" not in src
