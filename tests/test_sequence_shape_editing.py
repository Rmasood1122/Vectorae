"""DELETE /sequences/{id}/steps/{step_no}, POST /sequences/{id}/steps/reorder
and the extended PATCH /sequences/{id}
(docs/features/sequence-step-shape-editing.md).

The rule under test is the split between a sequence's CONTENT and its SHAPE.
Content -- a step's brief, its delays, the sequence's name and booking link --
is editable at any status, because the body is rendered at SEND time, so a
correction reaches every message not yet sent. SHAPE is not: `Message.step_no`
is a plain int with no foreign key, and `outreach_tasks._step_of` re-reads the
LIVE step by (sequence_id, step_no), so renumbering under a queued message
rewrites what that prospect receives. Both halves are pinned here; a future
tightening that locked content too would turn the TestContentStaysOpen class
red, which is the point of it.

Offline and deterministic (R-G6): no network, no model, no sleep, no reliance
on test order. Every timestamp this file writes is the pinned NOW constant and
nothing is compared against a DB-supplied `onupdate` value (M-69).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.config import settings
from app.db import models as m
from app.services import send_holds, sequence_admin
from tests.conftest import auth_headers

NOW = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
BRIEF = "Share one short customer story and ask whether a call next week suits."

ACTIVE, PAUSED = m.EnrollmentStatus.ACTIVE, m.EnrollmentStatus.PAUSED
COMPLETED = m.EnrollmentStatus.COMPLETED

#: Read from the send path's own definition rather than listed here, so this
#: file cannot drift from `send_holds.pending_clause()` -- the clause
#: `sequence_admin.pending_count` actually runs. Asserted non-trivial below:
#: the gate has to hold for more than SCHEDULED or the brief's requirement
#: ("assert at least one status beyond SCHEDULED") would be vacuous.
PENDING_STATUSES = send_holds.PENDING_STATUSES


def test_the_pending_definition_this_file_reads_covers_more_than_scheduled():
    """A guard for the parametrize below: if `pending_clause()` were ever cut
    back to SCHEDULED alone, the AWAITING_REVIEW and SENDING cases would
    silently stop being tested instead of failing."""
    assert m.MessageStatus.SCHEDULED in PENDING_STATUSES
    assert set(PENDING_STATUSES) - {m.MessageStatus.SCHEDULED}
    assert m.MessageStatus.AWAITING_REVIEW in PENDING_STATUSES


# --- helpers ---------------------------------------------------------------


def _remove(client, seq, step_no, **kwargs):
    return client.delete(f"/sequences/{seq.id}/steps/{step_no}", **kwargs)


def _reorder(client, seq, order, **kwargs):
    return client.post(f"/sequences/{seq.id}/steps/reorder",
                       json={"order": list(order)}, **kwargs)


def _patch(client, seq, body, **kwargs):
    return client.patch(f"/sequences/{seq.id}", json=body, **kwargs)


def _steps(db, seq) -> list[m.SequenceStep]:
    db.expire_all()
    return sorted(db.get(m.Sequence, seq.id).steps, key=lambda s: s.step_no)


def _shape(db, seq) -> list[tuple[int, str]]:
    """(step_no, template) for every step, in order -- the thing a reorder or
    a removal has to actually move. Numbers alone would pass a no-op."""
    return [(s.step_no, s.template) for s in _steps(db, seq)]


def _message(db, seq, lead, step_no=1, *, status=m.MessageStatus.SENT, error=None):
    """One message on the sequence. `sent_at` is the pinned NOW, never the
    clock, so nothing in this file depends on when it runs (M-69)."""
    row = m.Message(sequence_id=seq.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
                    step_no=step_no, template="brief", subject="Hi", body="body",
                    status=status, error=error,
                    sent_at=NOW if status is m.MessageStatus.SENT else None)
    db.add(row)
    db.commit()
    return row


def _held_message(db, seq, lead, step_no=1):
    """A message a copy guard parked: FAILED status plus the guard's prefix.
    Not a failure -- `send_holds.held_clause()` counts it as still to go out,
    and releasing it sends it."""
    return _message(db, seq, lead, step_no, status=m.MessageStatus.FAILED,
                    error=send_holds.BOUNCE_SHIELD_PREFIX + "bounce rate above the ceiling")


def _enrollment(db, seq, lead, status, *, planned_steps=3, current_step=1):
    row = m.SequenceEnrollment(sequence_id=seq.id, lead_id=lead.id, status=status,
                               current_step=current_step, planned_steps=planned_steps)
    db.add(row)
    db.commit()
    return row


def _extra_lead(db, strategy_id, tag="X"):
    lead = m.Lead(strategy_id=strategy_id, source="apollo", external_id=f"L-{tag}",
                  full_name=f"Lead {tag}", title="Owner", company=f"Co {tag}",
                  email=f"lead{tag}@example.com".lower(), status=m.LeadStatus.VERIFIED)
    db.add(lead)
    db.commit()
    return lead


def _other_user(db):
    other = m.User(email="other@leadpilot.dev", email_verified=True)
    db.add(other)
    db.commit()
    return other


# --- the shape gate --------------------------------------------------------


class TestTheShapeGateOpensOnlyWhenNoMailIsAtStake:
    def test_removing_a_step_succeeds_with_nothing_sent_and_nothing_queued(
            self, client, db_session, email_sequence):
        """The open case: an ACTIVE sequence that has mailed nobody yet."""
        r = _remove(client, email_sequence, 2)
        assert r.status_code == 200, r.text
        assert r.json()["removed_step_no"] == 2 and r.json()["step_count"] == 2
        assert _shape(db_session, email_sequence) == [(1, "Step 1 brief"), (2, "Step 3 brief")]

    def test_reordering_succeeds_with_nothing_sent_and_nothing_queued(
            self, client, db_session, email_sequence):
        r = _reorder(client, email_sequence, [3, 1, 2])
        assert r.status_code == 200, r.text
        assert r.json()["step_count"] == 3

    @pytest.mark.parametrize("status", PENDING_STATUSES, ids=lambda s: s.value)
    def test_a_message_still_to_go_out_locks_both_routes_409(
            self, client, db_session, email_sequence, verified_leads, status):
        """Every status `send_holds.pending_clause()` calls pending locks the
        shape, not just SCHEDULED: a message waiting in the review queue or
        mid-dispatch records its step by number too."""
        _message(db_session, email_sequence, verified_leads[0], 2, status=status)
        before = _shape(db_session, email_sequence)
        for response in (_remove(client, email_sequence, 2),
                         _reorder(client, email_sequence, [3, 1, 2])):
            assert response.status_code == 409, response.text
            detail = response.json()["detail"]
            assert detail["error"] == "sequence_shape_locked"
            assert (detail["sent"], detail["pending"]) == (0, 1)
        assert _shape(db_session, email_sequence) == before

    def test_a_guard_held_message_locks_the_shape_too(
            self, client, db_session, email_sequence, verified_leads):
        """A held message is stored FAILED, so a naive "is it SCHEDULED?"
        gate would let the shape move under mail that still sends on release."""
        _held_message(db_session, email_sequence, verified_leads[0], 3)
        r = _remove(client, email_sequence, 1)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["pending"] == 1
        assert len(_steps(db_session, email_sequence)) == 3

    def test_a_sent_message_with_nothing_queued_locks_the_shape(
            self, client, db_session, email_sequence, verified_leads):
        """Sent mail alone is enough: the follow-up sweep keys on
        `Message.step_no`, so renumbering strands what was already mailed."""
        _message(db_session, email_sequence, verified_leads[0], 1)
        r = _reorder(client, email_sequence, [2, 1, 3])
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert (detail["sent"], detail["pending"]) == (1, 0)
        assert "already sent 1 message" in detail["message"]
        assert _shape(db_session, email_sequence) == [
            (1, "Step 1 brief"), (2, "Step 2 brief"), (3, "Step 3 brief")]

    def test_the_counts_in_the_refusal_are_both_right_together(
            self, client, db_session, email_sequence, verified_leads):
        """Two sent and one pending: the caller is told which blocked it
        without having to re-count, and a cancelled message is neither."""
        _message(db_session, email_sequence, verified_leads[0], 1)
        _message(db_session, email_sequence, verified_leads[1], 1)
        _message(db_session, email_sequence, verified_leads[2], 2,
                 status=m.MessageStatus.SCHEDULED)
        _message(db_session, email_sequence, verified_leads[2], 3,
                 status=m.MessageStatus.CANCELLED)
        detail = _remove(client, email_sequence, 3).json()["detail"]
        assert (detail["sent"], detail["pending"]) == (2, 1)


class TestContentStaysOpenOnALiveCadence:
    """The other half of the rule. A sent message locks the SHAPE and must
    NOT lock the words: this is the only way to repair a cadence in flight
    (GAP-OUT-05/06/07), so a future tightening has to fail here first."""

    def test_a_step_brief_is_still_editable_after_mail_has_sent(
            self, client, db_session, email_sequence, verified_leads):
        _message(db_session, email_sequence, verified_leads[0], 1)
        assert _remove(client, email_sequence, 3).status_code == 409, "shape IS locked"
        r = client.patch(f"/sequences/{email_sequence.id}/steps/1",
                         json={"template": BRIEF})
        assert r.status_code == 200, r.text
        assert _steps(db_session, email_sequence)[0].template == BRIEF

    def test_appending_is_still_allowed_after_mail_has_sent(
            self, client, db_session, email_sequence, verified_leads):
        """Appending moves no existing step, so no queued message changes
        meaning -- it is deliberately outside the shape gate."""
        _message(db_session, email_sequence, verified_leads[0], 1)
        r = client.post(f"/sequences/{email_sequence.id}/steps",
                        json={"steps": [{"template": BRIEF}]})
        assert r.status_code == 201, r.text
        assert [s.step_no for s in _steps(db_session, email_sequence)] == [1, 2, 3, 4]

    def test_the_sequences_own_details_are_still_editable_after_mail_has_sent(
            self, client, db_session, email_sequence, verified_leads):
        _message(db_session, email_sequence, verified_leads[0], 1)
        r = _patch(client, email_sequence, {"name": "Repaired cadence"})
        assert r.status_code == 200, r.text
        assert r.json()["name"] == "Repaired cadence"


# --- renumbering -----------------------------------------------------------


class TestRenumbering:
    def test_removing_a_middle_step_leaves_the_survivors_contiguous_in_order(
            self, client, db_session, email_sequence):
        r = _remove(client, email_sequence, 1)
        assert r.status_code == 200, r.text
        # Relative order preserved, numbered 1..n with no gap -- creation
        # refuses a gap, and schedule_next_step walks the numbers in order.
        assert _shape(db_session, email_sequence) == [(1, "Step 2 brief"), (2, "Step 3 brief")]
        assert r.json()["renumbered"] == {"2": 1, "3": 2}, "exactly which numbers moved"

    def test_removing_the_last_step_renumbers_nothing(
            self, client, db_session, email_sequence):
        r = _remove(client, email_sequence, 3)
        assert r.status_code == 200, r.text
        assert r.json()["renumbered"] == {}
        assert _shape(db_session, email_sequence) == [(1, "Step 1 brief"), (2, "Step 2 brief")]

    def test_a_reorder_really_moves_the_briefs_not_only_the_numbers(
            self, client, db_session, email_sequence):
        """Asserted on the TEMPLATES: a no-op implementation that returned the
        mapping and moved nothing would pass a numbers-only check."""
        r = _reorder(client, email_sequence, [3, 1, 2])
        assert r.status_code == 200, r.text
        assert _shape(db_session, email_sequence) == [
            (1, "Step 3 brief"), (2, "Step 1 brief"), (3, "Step 2 brief")]
        assert r.json()["mapping"] == {"3": 1, "1": 2, "2": 3}

    def test_a_straight_swap_of_two_steps_works_and_mangles_no_row(
            self, client, db_session, email_sequence):
        """THE TWO-PASS RENUMBER. UniqueConstraint("sequence_id", "step_no",
        name="sequence_step") (`app/db/models.py:1613`) is NOT deferrable, so
        the constraint is checked per statement: writing 1 -> 2 while the old
        step 2 still holds 2 raises IntegrityError, and a single-pass
        implementation cannot swap at all. The service therefore parks every
        moving row in a temporary range (the negative of its target, which no
        real 1-based step_no can collide with) and only then writes the final
        numbers. Behavioural assertion rather than a peek at `_renumber`: the
        swap must land, and no row may be left in the temporary range."""
        r = _reorder(client, email_sequence, [2, 1, 3])
        assert r.status_code == 200, r.text
        assert _shape(db_session, email_sequence) == [
            (1, "Step 2 brief"), (2, "Step 1 brief"), (3, "Step 3 brief")]
        numbers = db_session.execute(
            select(m.SequenceStep.step_no)
            .where(m.SequenceStep.sequence_id == email_sequence.id)).scalars().all()
        assert sorted(numbers) == [1, 2, 3], "no row parked in the temporary range"

    def test_a_full_reversal_is_a_permutation_with_no_fixed_point(
            self, client, db_session, email_sequence):
        """Every row moves at once -- the hardest case for a per-statement
        unique constraint."""
        assert _reorder(client, email_sequence, [3, 2, 1]).status_code == 200
        assert _shape(db_session, email_sequence) == [
            (1, "Step 3 brief"), (2, "Step 2 brief"), (3, "Step 1 brief")]


# --- guards ----------------------------------------------------------------


class TestGuards:
    def test_removing_the_only_remaining_step_is_refused(
            self, client, db_session, email_sequence):
        assert _remove(client, email_sequence, 3).status_code == 200
        assert _remove(client, email_sequence, 2).status_code == 200
        r = _remove(client, email_sequence, 1)
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["error"] == "sequence_step_required"
        assert len(_steps(db_session, email_sequence)) == 1, "the step is kept"

    @pytest.mark.parametrize("order, why", [
        ([1, 2, 2], "a duplicate"),
        ([1, 2], "a missing number"),
        ([1, 2, 4], "a number this sequence does not have"),
    ])
    def test_an_order_that_is_not_a_permutation_is_refused(
            self, client, db_session, email_sequence, order, why):
        r = _reorder(client, email_sequence, order)
        assert r.status_code == 422, f"{why}: {r.text}"
        assert r.json()["detail"]["error"] == "sequence_step_order_invalid"
        assert _shape(db_session, email_sequence) == [
            (1, "Step 1 brief"), (2, "Step 2 brief"), (3, "Step 3 brief")]

    def test_an_unknown_step_no_on_remove_is_404_step_not_found(
            self, client, db_session, email_sequence):
        """The same shape as update_step's own missing step, not a shape error."""
        r = _remove(client, email_sequence, 9)
        assert r.status_code == 404, r.text
        assert r.json()["detail"] == "step not found"
        missing = client.patch(f"/sequences/{email_sequence.id}/steps/9",
                               json={"template": BRIEF})
        assert (missing.status_code, missing.json()["detail"]) == (404, "step not found")
        assert len(_steps(db_session, email_sequence)) == 3

    def test_a_win_back_sequence_refuses_both_the_way_append_does(
            self, client, db_session, email_sequence):
        """Creation applies a legal guard to a customer (win-back) sequence --
        owner-written copy, no automatic follow-up -- so it is refused whole
        rather than half-applied."""
        email_sequence.audience = "customers"
        db_session.commit()
        for response in (_remove(client, email_sequence, 2),
                         _reorder(client, email_sequence, [3, 1, 2])):
            assert response.status_code == 422, response.text
            assert "win-back" in response.text
        assert len(_steps(db_session, email_sequence)) == 3


class TestTenancy:
    """R-C4, the rule that has broken twice in this repo: another account's
    sequence id must answer 404 -- not 403, which confirms the id exists."""

    def test_another_accounts_sequence_is_404_on_remove_reorder_and_patch(
            self, client, db_session, email_sequence):
        theirs = auth_headers(_other_user(db_session))
        unknown = uuid.uuid4()
        calls = [
            (_remove(client, email_sequence, 2, headers=theirs),
             client.delete(f"/sequences/{unknown}/steps/2")),
            (_reorder(client, email_sequence, [3, 1, 2], headers=theirs),
             client.post(f"/sequences/{unknown}/steps/reorder", json={"order": [3, 1, 2]})),
            (_patch(client, email_sequence, {"name": "theirs now"}, headers=theirs),
             client.patch(f"/sequences/{unknown}", json={"name": "theirs now"})),
        ]
        for other_account, missing_id in calls:
            assert other_account.status_code == 404, other_account.text
            # Byte-identical to a missing id, so the response cannot be used
            # to learn which sequence ids exist.
            assert other_account.json() == missing_id.json() == {"detail": "sequence not found"}
        db_session.expire_all()
        sequence = db_session.get(m.Sequence, email_sequence.id)
        assert sequence.name == "Intro sequence"
        assert [(s.step_no, s.template) for s in sorted(
            sequence.steps, key=lambda s: s.step_no)] == [
            (1, "Step 1 brief"), (2, "Step 2 brief"), (3, "Step 3 brief")]


# --- planned_steps (M-94) --------------------------------------------------


class TestPlannedStepsSnapshot:
    """`SequenceEnrollment.planned_steps` is a snapshot `sequence_completion`
    trusts, so any change to a live sequence's LENGTH must move it for running
    enrollments -- the same one write append_steps makes, in the other
    direction (M-94)."""

    def _four(self, db, seq, leads):
        """ACTIVE, PAUSED, COMPLETED and an ACTIVE one with no snapshot."""
        extra = _extra_lead(db, seq.strategy_id, "D")
        return (_enrollment(db, seq, leads[0], ACTIVE),
                _enrollment(db, seq, leads[1], PAUSED),
                _enrollment(db, seq, leads[2], COMPLETED),
                _enrollment(db, seq, extra, ACTIVE, planned_steps=None))

    def test_removing_a_step_lowers_it_for_running_enrollments_only(
            self, client, db_session, email_sequence, verified_leads):
        rows = self._four(db_session, email_sequence, verified_leads)
        r = _remove(client, email_sequence, 2)
        assert r.status_code == 200, r.text
        for row in rows:
            db_session.refresh(row)
        # ACTIVE and PAUSED lowered to the new length; a COMPLETED cadence
        # keeps the snapshot it finished against, and NULL stays NULL.
        assert [row.planned_steps for row in rows] == [2, 2, 3, None]
        assert r.json()["enrollments_updated"] == 2

    def test_a_reorder_leaves_planned_steps_exactly_where_it_was(
            self, client, db_session, email_sequence, verified_leads):
        """The length does not change, so the snapshot must not either -- a
        refactor that moved the count here would be a silent behaviour change."""
        rows = self._four(db_session, email_sequence, verified_leads)
        r = _reorder(client, email_sequence, [3, 1, 2])
        assert r.status_code == 200, r.text
        for row in rows:
            db_session.refresh(row)
        assert [row.planned_steps for row in rows] == [3, 3, 3, None]
        # The write still runs (it sets the same value), so the count the
        # response reports is the rows it matched, not rows it changed.
        assert r.json()["enrollments_updated"] == 2


# --- the sequence's own details -------------------------------------------


class TestSequenceDetailsPatch:
    def test_name_and_booking_url_change_on_an_active_sequence_and_echo_back(
            self, client, db_session, email_sequence):
        r = _patch(client, email_sequence, {"name": "Winter intro",
                                            "booking_url": "https://cal.com/founder/30min"})
        assert r.status_code == 200, r.text
        assert r.json()["name"] == "Winter intro"
        assert r.json()["booking_url"] == "https://cal.com/founder/30min"
        db_session.expire_all()
        stored = db_session.get(m.Sequence, email_sequence.id)
        assert (stored.name, stored.booking_url) == (
            "Winter intro", "https://cal.com/founder/30min")

    def test_an_explicit_null_booking_url_clears_the_link(
            self, client, db_session, email_sequence):
        """GAP-OUT-14: a wrong link had to be correctable, and removable."""
        r = _patch(client, email_sequence, {"booking_url": None})
        assert r.status_code == 200, r.text
        assert r.json()["booking_url"] is None
        db_session.expire_all()
        assert db_session.get(m.Sequence, email_sequence.id).booking_url is None

    def test_a_body_that_omits_booking_url_leaves_it_alone(
            self, client, db_session, email_sequence):
        """M-75: a partial patch must not reset what the caller never
        mentioned. `None` as a default and `None` as a value are told apart by
        model_dump(exclude_unset=True), and nothing else can."""
        original = email_sequence.booking_url
        assert original, "the fixture ships a booking link"
        r = _patch(client, email_sequence, {"name": "Renamed only"})
        assert r.status_code == 200, r.text
        assert r.json()["booking_url"] == original
        db_session.expire_all()
        assert db_session.get(m.Sequence, email_sequence.id).booking_url == original

    def test_an_empty_body_changes_nothing(self, client, db_session, email_sequence):
        before = (email_sequence.name, email_sequence.booking_url, email_sequence.auto_enroll)
        r = _patch(client, email_sequence, {})
        assert r.status_code == 200, r.text
        db_session.expire_all()
        stored = db_session.get(m.Sequence, email_sequence.id)
        assert (stored.name, stored.booking_url, stored.auto_enroll) == before

    def test_an_invalid_booking_url_is_422_and_stores_nothing(
            self, client, db_session, email_sequence):
        original = email_sequence.booking_url
        r = _patch(client, email_sequence, {"name": "Renamed", "booking_url": "notaurl"})
        assert r.status_code == 422, r.text
        db_session.expire_all()
        stored = db_session.get(m.Sequence, email_sequence.id)
        # Refused as one body: the name is not applied either.
        assert (stored.name, stored.booking_url) == ("Intro sequence", original)

    def test_a_name_sent_beside_the_standing_fields_is_still_applied(
            self, client, db_session, email_sequence):
        """`auto_enroll: false` on a sequence that already has it off takes the
        route's early-return branch (`app/api/sequences.py:931-932`), which
        used to `return sequence` before any other field was read -- so the
        name in the same body was silently swallowed."""
        assert email_sequence.auto_enroll is False
        r = _patch(client, email_sequence, {"name": "Both at once", "auto_enroll": False})
        assert r.status_code == 200, r.text
        assert r.json()["name"] == "Both at once"
        db_session.expire_all()
        assert db_session.get(m.Sequence, email_sequence.id).name == "Both at once"


# --- rate limiting ---------------------------------------------------------


class TestRateLimiting:
    """M-22: the `rate_limit` DECORATOR cannot work on this codebase's sync
    routes, so the limit must be called inside the handler. Asserted by
    actually tripping it on the suite's own fakeredis (isolated per test by
    the autouse `isolated_rate_limiter` fixture), not by inspecting source."""

    def test_remove_is_rate_limited_on_the_crm_write_bucket(
            self, client, db_session, email_sequence, monkeypatch):
        monkeypatch.setattr(settings, "RATE_LIMIT_CRM_WRITE", 1)
        assert _remove(client, email_sequence, 3).status_code == 200
        r = _remove(client, email_sequence, 2)
        assert r.status_code == 429, r.text
        assert r.json()["detail"]["error"] == "rate_limit_exceeded"
        assert len(_steps(db_session, email_sequence)) == 2, "the second removal did not run"

    def test_reorder_is_rate_limited_on_the_crm_write_bucket(
            self, client, db_session, email_sequence, monkeypatch):
        monkeypatch.setattr(settings, "RATE_LIMIT_CRM_WRITE", 1)
        assert _reorder(client, email_sequence, [2, 1, 3]).status_code == 200
        r = _reorder(client, email_sequence, [3, 1, 2])
        assert r.status_code == 429, r.text
        assert r.json()["detail"]["error"] == "rate_limit_exceeded"
        assert _shape(db_session, email_sequence) == [
            (1, "Step 2 brief"), (2, "Step 1 brief"), (3, "Step 3 brief")]

    def test_the_two_routes_share_one_bucket_with_the_rest_of_crm_write(
            self, client, email_sequence, monkeypatch):
        """Named so a later change that gave either route its own bucket has
        to say why: the budget is per user, not per route."""
        monkeypatch.setattr(settings, "RATE_LIMIT_CRM_WRITE", 1)
        assert _reorder(client, email_sequence, [2, 1, 3]).status_code == 200
        assert _remove(client, email_sequence, 3).status_code == 429


# --- the service, directly -------------------------------------------------


class TestTheServiceRaisesRatherThanReturning:
    """The route is one caller. A connector tool would be another, so the
    refusals have to live in the service (M-93)."""

    def test_pending_count_and_require_editable_shape_agree(
            self, db_session, email_sequence, verified_leads):
        assert sequence_admin.pending_count(db_session, email_sequence.id) == 0
        sequence_admin.require_editable_shape(db_session, email_sequence)  # does not raise
        _message(db_session, email_sequence, verified_leads[0], 2,
                 status=m.MessageStatus.AWAITING_REVIEW)
        assert sequence_admin.pending_count(db_session, email_sequence.id) == 1
        with pytest.raises(sequence_admin.ShapeLocked) as caught:
            sequence_admin.require_editable_shape(db_session, email_sequence)
        assert (caught.value.sent, caught.value.pending) == (0, 1)

    def test_remove_and_reorder_raise_shape_locked_not_a_return_value(
            self, db_session, email_sequence, verified_leads):
        _message(db_session, email_sequence, verified_leads[0], 1)
        for call in (lambda: sequence_admin.remove_step(db_session, email_sequence, 2),
                     lambda: sequence_admin.reorder_steps(db_session, email_sequence,
                                                          [3, 1, 2])):
            with pytest.raises(sequence_admin.ShapeLocked):
                call()
        assert _shape(db_session, email_sequence) == [
            (1, "Step 1 brief"), (2, "Step 2 brief"), (3, "Step 3 brief")]

    def test_the_last_step_and_a_bad_order_raise_their_own_types(
            self, db_session, email_sequence):
        with pytest.raises(sequence_admin.StepOrderInvalid):
            sequence_admin.reorder_steps(db_session, email_sequence, [1, 2])
        sequence_admin.remove_step(db_session, email_sequence, 3)
        sequence_admin.remove_step(db_session, email_sequence, 2)
        with pytest.raises(sequence_admin.LastStep):
            sequence_admin.remove_step(db_session, email_sequence, 1)
        assert len(_steps(db_session, email_sequence)) == 1


# --- D1: one PATCH is all-or-nothing --------------------------------------


class TestAPatchAppliesAllOfTheBodyOrNoneOfIt:
    """`PATCH /sequences/{id}` carries two kinds of field in one body: the
    sequence's own details (`name`, `booking_url`) and the standing-enrolment
    switch, whose validation can refuse with 422/403/409. Measured defect: the
    details were written and COMMITTED before the standing branch ran, so a
    refused body answered 422 with the rename already on disk -- the caller is
    told the request failed and half of it is applied. The detail fields are
    now staged on the ORM object and committed ONCE: by the standing branch's
    own commit when there is one, and by this route otherwise.
    """

    def test_a_refused_standing_switch_leaves_the_name_unchanged(
            self, client, db_session, email_sequence):
        r = _patch(client, email_sequence, {"name": "RENAMED", "auto_enroll": True})
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["error"] == "standing_confirmation_required"
        db_session.expire_all()
        stored = db_session.get(m.Sequence, email_sequence.id)
        assert stored.name == "Intro sequence", "the rename was applied by a refused request"
        assert stored.auto_enroll is False

    def test_a_refused_duration_change_leaves_the_name_unchanged(
            self, client, db_session, email_sequence):
        """The other early refusal: `auto_enroll_days` for a sequence that has
        automatic enrolment off (422 `standing_duration_invalid`)."""
        r = _patch(client, email_sequence, {"name": "RENAMED", "auto_enroll_days": 7})
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["error"] == "standing_duration_invalid"
        db_session.expire_all()
        assert db_session.get(m.Sequence, email_sequence.id).name == "Intro sequence"

    def test_an_accepted_standing_switch_applies_the_name_in_the_same_commit(
            self, client, db_session, email_sequence, test_user, gmail_account, fake_claude):
        """The other direction: staging the details must not LOSE them when
        the standing branch is the one that commits."""
        from app.services import standing_enrollment as standing

        r = _patch(client, email_sequence, {
            "name": "Standing intro", "auto_enroll": True,
            "auto_enroll_confirmed": True, "auto_enroll_text_version": standing.VERSION})
        assert r.status_code == 200, r.text
        assert r.json()["name"] == "Standing intro"
        db_session.expire_all()
        stored = db_session.get(m.Sequence, email_sequence.id)
        assert (stored.name, stored.auto_enroll) == ("Standing intro", True)


# --- D2: which steps the blocking review re-reads -------------------------


BLOCKED_BRIEF = "Tell them results are guaranteed, act now."


class TestTheBlockingReviewReadsOnlyStepsWhoseNumberChanged:
    """`adversarial_review.content_hash` hashes `step_no` alongside
    `template`, so a step whose NUMBER moved has a changed hash and must be
    re-reviewed -- and a step that did not move was already reviewed under the
    number it still has. Measured defect: both operations passed EVERY
    surviving step number to `_blocking_findings`, so a pre-existing blocked
    brief on a step nobody touched refused the operation, while
    `POST /sequences/{id}/steps` allowed it
    (`tests/test_sequence_append_steps.py::
    test_an_existing_steps_finding_does_not_freeze_the_cadence_again`). The
    two sibling operations disagreed with nothing saying why.
    """

    def _block(self, db, seq, step_no):
        _steps(db, seq)[step_no - 1].template = BLOCKED_BRIEF
        db.commit()

    def test_a_blocked_brief_on_a_step_that_does_not_move_does_not_refuse_a_removal(
            self, client, db_session, email_sequence):
        """Removing the LAST step renumbers nobody, so nothing is re-reviewed."""
        self._block(db_session, email_sequence, 1)
        r = _remove(client, email_sequence, 3)
        assert r.status_code == 200, r.text
        assert r.json()["renumbered"] == {}
        assert [s.step_no for s in _steps(db_session, email_sequence)] == [1, 2]

    def test_a_blocked_brief_on_a_step_that_does_not_move_does_not_refuse_a_reorder(
            self, client, db_session, email_sequence):
        """Step 1 keeps number 1 under [1, 3, 2], so its hash is unchanged."""
        self._block(db_session, email_sequence, 1)
        r = _reorder(client, email_sequence, [1, 3, 2])
        assert r.status_code == 200, r.text
        assert _shape(db_session, email_sequence) == [
            (1, BLOCKED_BRIEF), (2, "Step 3 brief"), (3, "Step 2 brief")]

    def test_a_blocked_brief_on_a_step_whose_number_moves_refuses_the_removal(
            self, client, db_session, email_sequence):
        self._block(db_session, email_sequence, 3)
        r = _remove(client, email_sequence, 1)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["error"] == "sequence_step_review_blocked"
        assert detail["findings"], "the findings name which step blocked it"
        # The refusal must not call a renumbered step a NEW one.
        assert "new step" not in detail["message"]
        assert _shape(db_session, email_sequence) == [
            (1, "Step 1 brief"), (2, "Step 2 brief"), (3, BLOCKED_BRIEF)]

    def test_a_blocked_brief_on_a_step_whose_number_moves_refuses_the_reorder(
            self, client, db_session, email_sequence):
        self._block(db_session, email_sequence, 1)
        r = _reorder(client, email_sequence, [3, 1, 2])
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["error"] == "sequence_step_review_blocked"
        assert _shape(db_session, email_sequence) == [
            (1, BLOCKED_BRIEF), (2, "Step 2 brief"), (3, "Step 3 brief")]


# --- D3: a reorder's delays are reported, not rewritten -------------------


class TestAReorderReportsTheDelaysItLeavesBehind:
    """`delay_days` travels WITH its step. The default cadence is 0/3/4, so
    after `order=[3, 1, 2]` the stored shape is [(1, 4), (2, 0), (3, 3)]: step
    1's delay is ignored at enrolment (`sequence_engine.py` --
    `step.delay_days if step.step_no > 1 else 0`), but the 0 now sitting on
    step 2 IS honoured, so touch 2 is scheduled `base_time + 0 days` after
    touch 1 -- two cold emails to one prospect in the same send window.
    Renumbering the delays alongside the steps would silently rewrite the
    user's own numbers, so the consequence is made VISIBLE instead (R-C1):
    both summaries carry the resulting per-step delays, and a reorder that
    leaves a zero above step 1 logs a WARNING naming the sequence.
    """

    def test_the_delays_in_the_response_match_the_stored_rows(
            self, client, db_session, email_sequence):
        r = _reorder(client, email_sequence, [3, 1, 2])
        assert r.status_code == 200, r.text
        assert r.json()["delays"] == [{"step_no": 1, "delay_days": 4},
                                      {"step_no": 2, "delay_days": 0},
                                      {"step_no": 3, "delay_days": 3}]
        assert [(s.step_no, s.delay_days) for s in _steps(db_session, email_sequence)] == [
            (1, 4), (2, 0), (3, 3)], "reported exactly what was stored"

    def test_a_removal_reports_its_delays_too(self, client, db_session, email_sequence):
        r = _remove(client, email_sequence, 1)
        assert r.status_code == 200, r.text
        assert r.json()["delays"] == [{"step_no": 1, "delay_days": 3},
                                      {"step_no": 2, "delay_days": 4}]

    def test_a_zero_delay_left_above_step_one_logs_a_warning(
            self, client, db_session, email_sequence, caplog):
        import logging as _logging

        with caplog.at_level(_logging.WARNING, logger="app.services.sequence_admin"):
            assert _reorder(client, email_sequence, [3, 1, 2]).status_code == 200
        warnings = [rec.getMessage() for rec in caplog.records
                    if rec.levelno >= _logging.WARNING]
        assert any(str(email_sequence.id) in text and "delay_days=0" in text
                   for text in warnings), warnings

    def test_a_reorder_that_leaves_no_zero_above_step_one_logs_nothing(
            self, client, db_session, email_sequence, caplog):
        """The negative control: [1, 3, 2] keeps the 0 on step 1, where it is
        ignored anyway, so there is nothing to warn about."""
        import logging as _logging

        with caplog.at_level(_logging.WARNING, logger="app.services.sequence_admin"):
            assert _reorder(client, email_sequence, [1, 3, 2]).status_code == 200
        assert not [rec for rec in caplog.records if rec.levelno >= _logging.WARNING]


# --- D4: a one-step sequence gets the documented error envelope -----------


class TestAOneStepOrderUsesTheDocumentedEnvelope:
    """`order` carried `min_length=2`, so `{"order": [1]}` answered FastAPI's
    raw `{"detail": [{"type": "too_short", ...}]}` (M-21) instead of the
    `{"error", "message"}` envelope these codes are documented in -- a client
    reading `detail["error"]` raises TypeError on a list. The permutation
    check now answers instead, which also makes `{"order": [1]}` on a
    one-step sequence the honest 200 no-op it is.
    """

    def test_a_single_step_order_on_a_one_step_sequence_is_a_200_no_op(
            self, client, db_session, email_sequence):
        assert _remove(client, email_sequence, 3).status_code == 200
        assert _remove(client, email_sequence, 2).status_code == 200
        r = _reorder(client, email_sequence, [1])
        assert r.status_code == 200, r.text
        assert r.json()["mapping"] == {"1": 1} and r.json()["step_count"] == 1
        assert _shape(db_session, email_sequence) == [(1, "Step 1 brief")]

    def test_a_single_step_order_on_a_three_step_sequence_is_the_envelope_422(
            self, client, db_session, email_sequence):
        r = _reorder(client, email_sequence, [1])
        assert r.status_code == 422, r.text
        detail = r.json()["detail"]
        assert isinstance(detail, dict), "a list body breaks detail['error']"
        assert detail["error"] == "sequence_step_order_invalid"
        assert _shape(db_session, email_sequence) == [
            (1, "Step 1 brief"), (2, "Step 2 brief"), (3, "Step 3 brief")]

    def test_an_empty_order_is_still_refused_by_the_model(
            self, client, db_session, email_sequence):
        """`min_length=1` stays: an empty list names no step at all, and the
        permutation message would read as if the sequence were empty."""
        assert _reorder(client, email_sequence, []).status_code == 422


# --- the step brief cap, on both paths ------------------------------------


def test_the_step_patch_refuses_a_brief_longer_than_the_append_path_does(
        client, db_session, email_sequence):
    """GAP-OUT-10's named residual, reachable from the web editor for the
    first time: `POST /sequences/{id}/steps` caps a brief at
    `sequence_admin.STEP_BRIEF_MAX_CHARS` while `PATCH .../steps/{step_no}`
    had no cap at all, so the identical-looking field accepted an unbounded
    brief on a LIVE sequence. One cap, both paths."""
    too_long = "a" * (sequence_admin.STEP_BRIEF_MAX_CHARS + 1)
    patched = client.patch(f"/sequences/{email_sequence.id}/steps/1",
                           json={"template": too_long})
    appended = client.post(f"/sequences/{email_sequence.id}/steps",
                           json={"steps": [{"template": too_long}]})
    assert (patched.status_code, appended.status_code) == (422, 422), patched.text
    db_session.expire_all()
    assert _steps(db_session, email_sequence)[0].template == "Step 1 brief"
    at_the_cap = client.patch(f"/sequences/{email_sequence.id}/steps/1",
                              json={"template": "b" * sequence_admin.STEP_BRIEF_MAX_CHARS})
    assert at_the_cap.status_code == 200, "the cap itself is allowed"


# --- the gate is re-read before the commit, not only at the top -----------


def _insert_a_pending_message_inside_the_window(monkeypatch, db, seq, lead):
    """Make a pending message appear BETWEEN `require_editable_shape` and the
    commit, by hanging it off `_blocking_findings` -- which both operations
    call after the renumbering is flushed and before they commit.

    It is a STAND-IN for a concurrent transaction, not one: the offline suite
    is a single in-memory SQLite session (R-G6), so there is no second
    connection to commit from. The row is added and FLUSHED, never committed,
    for the same reason it has to be: a commit here would commit the
    half-done renumbering with it, which is the opposite of what the re-check
    exists to prevent. What is proven is that the second read sees a row the
    first did not, and that the operation then refuses and leaves the
    numbering alone.
    """
    real = sequence_admin._blocking_findings
    state = {"fired": False}

    def once(db_, sequence, new_nos):
        findings = real(db_, sequence, new_nos)
        if not state["fired"]:
            state["fired"] = True
            db_.add(m.Message(sequence_id=seq.id, lead_id=lead.id,
                              channel=m.ChannelType.EMAIL, step_no=1,
                              template="brief", subject="Hi", body="body",
                              status=m.MessageStatus.SCHEDULED))
            db_.flush()
        return findings

    monkeypatch.setattr(sequence_admin, "_blocking_findings", once)
    return state


class TestAnInterleavedSendBetweenTheCheckAndTheCommit:
    """`require_editable_shape` is a CHECK, not a lock: the renumbering, the
    blocking review and the commit all happen after it. A message scheduled
    against the OLD numbering inside that window would have its meaning
    silently rewritten (`outreach_tasks._step_of` re-reads the live step by
    number). The counts are therefore re-read before the commit, so an
    interleaving is a refusal that changes nothing.

    This narrows the window; it does not close it -- a transaction that
    commits after the re-read is still unseen. `sequence_admin._recheck_shape`
    records the bound on that and why no lock is taken (M-99).
    """

    def test_a_removal_refuses_and_renumbers_nothing(
            self, monkeypatch, db_session, email_sequence, verified_leads):
        state = _insert_a_pending_message_inside_the_window(
            monkeypatch, db_session, email_sequence, verified_leads[0])

        with pytest.raises(sequence_admin.ShapeLocked) as caught:
            sequence_admin.remove_step(db_session, email_sequence, 2)

        assert state["fired"], "the window was never entered"
        assert (caught.value.sent, caught.value.pending) == (0, 1)
        assert _shape(db_session, email_sequence) == [
            (1, "Step 1 brief"), (2, "Step 2 brief"), (3, "Step 3 brief")]

    def test_a_reorder_refuses_and_renumbers_nothing(
            self, monkeypatch, db_session, email_sequence, verified_leads):
        state = _insert_a_pending_message_inside_the_window(
            monkeypatch, db_session, email_sequence, verified_leads[0])

        with pytest.raises(sequence_admin.ShapeLocked) as caught:
            sequence_admin.reorder_steps(db_session, email_sequence, [3, 1, 2])

        assert state["fired"], "the window was never entered"
        assert (caught.value.sent, caught.value.pending) == (0, 1)
        assert _shape(db_session, email_sequence) == [
            (1, "Step 1 brief"), (2, "Step 2 brief"), (3, "Step 3 brief")]

    def test_the_route_answers_409_sequence_shape_locked(
            self, monkeypatch, client, db_session, email_sequence, verified_leads):
        """The same refusal through the route, so the interleaving reaches a
        caller as the documented envelope rather than a 500."""
        _insert_a_pending_message_inside_the_window(
            monkeypatch, db_session, email_sequence, verified_leads[0])

        r = _remove(client, email_sequence, 2)

        assert r.status_code == 409, r.text
        assert r.json()["detail"]["error"] == "sequence_shape_locked"
        assert _shape(db_session, email_sequence) == [
            (1, "Step 1 brief"), (2, "Step 2 brief"), (3, "Step 3 brief")]

    def test_the_second_read_is_a_no_op_when_nothing_interleaves(
            self, db_session, email_sequence):
        """Negative control: with no interleaving the re-check must not refuse
        a normal removal -- otherwise the three tests above would pass on a
        gate that refuses everything."""
        summary = sequence_admin.remove_step(db_session, email_sequence, 2)
        assert summary["step_count"] == 2
        assert _shape(db_session, email_sequence) == [
            (1, "Step 1 brief"), (2, "Step 3 brief")]
