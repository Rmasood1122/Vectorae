"""app/services/lead_status.py: the transition table and what a move does.

WHY THIS FILE EXISTS
    The table and the move were router-private until the MCP connector needed
    them (CONN-SERVICES, M-5), and NOTHING covered them: no test referenced
    `_ALLOWED_TRANSITIONS`, `patch_lead` or the 422 wording. The rules decide
    whether a lead can be taken out of the pipeline, and `dropped` is what
    makes the send path refuse a lead, so they are worth pinning before a
    second caller depends on them.

    The behaviour that matters most is not the table: it is that a real move
    runs sequence_engine.stop_for_status in the SAME transaction. A lead moved
    to `dropped` with its enrollments left live would keep sending, which is
    the failure this asserts against.

Offline and deterministic (R-G6): the SQLite session fixture, no network.
"""

from __future__ import annotations

import pytest

from app.db.models import LeadStatus
from app.services import lead_status


class TestTransitionTable:
    def test_a_lead_can_always_be_dropped_from_the_pre_contact_statuses(self) -> None:
        """The GAP-LV-04 path: a wrong lead found by enrichment must be removable."""
        for status in (LeadStatus.SOURCED, LeadStatus.ENRICHED,
                       LeadStatus.EMAIL_FOUND, LeadStatus.VERIFIED,
                       LeadStatus.FLAGGED):
            assert lead_status.can_move(status, LeadStatus.DROPPED), status

    def test_dropped_is_terminal(self) -> None:
        for target in LeadStatus:
            if target is LeadStatus.DROPPED:
                continue
            assert not lead_status.can_move(LeadStatus.DROPPED, target), target

    def test_setting_the_same_status_is_allowed_as_a_no_op(self) -> None:
        """Callers retry; "drop this lead" twice must not be an error."""
        for status in LeadStatus:
            assert lead_status.can_move(status, status), status

    def test_a_nonsense_jump_is_refused(self) -> None:
        assert not lead_status.can_move(LeadStatus.SOURCED, LeadStatus.CLOSED_WON)
        assert not lead_status.can_move(LeadStatus.EMAIL_FOUND, LeadStatus.CONTACTED)

    def test_exactly_one_status_has_no_entry_and_it_is_a_known_gap(self) -> None:
        """A status missing from the table silently becomes a dead end.

        `proposal_sent` is missing TODAY, which this test records rather than
        asserts is correct: .get(current, set()) means a lead in that status
        cannot be moved anywhere at all -- not to dropped, not to
        closed_won -- by the kanban, the CRM grid or set_lead_status. It sits
        between meeting_booked and opportunity in the enum but no transition
        names it, so it looks like an oversight.

        Deliberately NOT fixed here: deciding what proposal_sent may become is
        a product rule, not a refactor (R-C1). Filed as GAP-LV-11 in
        evals/vectorae/gap_register.csv -- whoever trips this assertion should
        read that row, which is where the decision lives. It is exact in both
        directions, so it fires if a NEW status is added without transitions,
        and it also fires once proposal_sent is given some -- at which point
        update this test rather than widening it.
        """
        missing = {s.value for s in LeadStatus if s not in lead_status.ALLOWED_TRANSITIONS}
        assert missing == {"proposal_sent"}, (
            f"transition-table coverage changed: {sorted(missing)}. Add the new "
            f"status's allowed moves, or update this test if proposal_sent was fixed."
        )

    def test_every_target_is_a_real_status(self) -> None:
        for current, targets in lead_status.ALLOWED_TRANSITIONS.items():
            for target in targets:
                assert isinstance(target, LeadStatus), (current, target)


class TestBulkImportManualVerify:
    """docs/features/bulk-import-manual-verify.md. `can_move`/
    ALLOWED_TRANSITIONS is untouched by this feature -- only `set_status`
    consults the extra rule -- so these assert on `set_status` and on the
    predicate itself, not on `can_move`."""

    @pytest.mark.parametrize("status", [LeadStatus.SOURCED, LeadStatus.ENRICHED,
                                        LeadStatus.EMAIL_FOUND, LeadStatus.FLAGGED])
    def test_a_bulk_imported_lead_may_be_declared_verified_from_any_pre_verified_status(
            self, status) -> None:
        lead = _FakeLead(status, source="bulk_import")
        assert lead_status.bulk_import_manual_verify_allowed(lead, LeadStatus.VERIFIED)

    @pytest.mark.parametrize("status", [LeadStatus.SOURCED, LeadStatus.ENRICHED,
                                        LeadStatus.EMAIL_FOUND, LeadStatus.FLAGGED])
    def test_a_non_bulk_imported_lead_gets_no_extra_allowance(self, status) -> None:
        for source in ("apollo", "manual", "dataset", None):
            lead = _FakeLead(status, source=source)
            assert not lead_status.bulk_import_manual_verify_allowed(lead, LeadStatus.VERIFIED)

    @pytest.mark.parametrize("status", [LeadStatus.DROPPED, LeadStatus.VERIFIED,
                                        LeadStatus.CONTACTED])
    def test_a_bulk_imported_lead_outside_the_eligible_statuses_is_not_covered(
            self, status) -> None:
        lead = _FakeLead(status, source="bulk_import")
        assert not lead_status.bulk_import_manual_verify_allowed(lead, LeadStatus.VERIFIED)

    def test_the_predicate_only_ever_targets_verified(self) -> None:
        lead = _FakeLead(LeadStatus.EMAIL_FOUND, source="bulk_import")
        assert not lead_status.bulk_import_manual_verify_allowed(lead, LeadStatus.DROPPED)

    def test_a_status_only_double_with_no_source_attribute_is_never_eligible(self) -> None:
        """Existing TestSetStatus doubles never set .source; this must not
        raise AttributeError for them (getattr default)."""
        lead = _FakeLead(LeadStatus.EMAIL_FOUND)
        assert not hasattr(lead, "source")
        assert not lead_status.bulk_import_manual_verify_allowed(lead, LeadStatus.VERIFIED)


class TestSetStatus:
    def test_a_disallowed_move_raises_and_changes_nothing(self) -> None:
        lead = _FakeLead(LeadStatus.DROPPED)
        with pytest.raises(lead_status.InvalidTransition) as caught:
            lead_status.set_status(_NoopSession(), lead, LeadStatus.VERIFIED)
        assert lead.status is LeadStatus.DROPPED, "status must not move on a refusal"
        assert "cannot move a lead from dropped to verified" in str(caught.value)
        assert isinstance(caught.value, ValueError), "callers may catch ValueError"

    def test_a_no_op_returns_false_without_raising(self, monkeypatch) -> None:
        lead = _FakeLead(LeadStatus.EMAIL_FOUND)
        calls = _spy_on_stop_for_status(monkeypatch)
        moved = lead_status.set_status(_NoopSession(), lead, LeadStatus.EMAIL_FOUND)
        assert moved is False
        assert calls == [], "a no-op must not touch enrollments"

    def test_a_real_move_stops_enrollments_in_the_same_transaction(
            self, monkeypatch) -> None:
        """The whole point: dropped must not leave a pending message behind."""
        lead = _FakeLead(LeadStatus.EMAIL_FOUND)
        calls = _spy_on_stop_for_status(monkeypatch)
        session = _NoopSession()

        moved = lead_status.set_status(session, lead, LeadStatus.DROPPED,
                                      reason="wrong company", commit=False)

        assert moved is True
        assert lead.status is LeadStatus.DROPPED
        assert len(calls) == 1, "stop_for_status must run exactly once"
        assert calls[0]["lead"] is lead
        assert calls[0]["reason"] == "wrong company"
        assert calls[0]["commit"] is False, (
            "stop_for_status must not commit on its own; the status and the "
            "stop belong to one transaction")
        assert session.commits == 0, "commit=False must not commit"

    def test_commit_true_commits_once(self, monkeypatch) -> None:
        lead = _FakeLead(LeadStatus.VERIFIED)
        _spy_on_stop_for_status(monkeypatch)
        session = _NoopSession()
        lead_status.set_status(session, lead, LeadStatus.DROPPED, commit=True)
        assert session.commits == 1

    def test_a_bulk_imported_lead_can_be_manually_verified_from_email_found(
            self, monkeypatch) -> None:
        """The gap this feature closes: EMAIL_FOUND -> DROPPED was the only
        move before this (TestTransitionTable above), so this would have
        raised InvalidTransition without bulk_import_manual_verify_allowed."""
        lead = _FakeLead(LeadStatus.EMAIL_FOUND, source="bulk_import")
        _spy_on_stop_for_status(monkeypatch)
        moved = lead_status.set_status(_NoopSession(), lead, LeadStatus.VERIFIED, commit=False)
        assert moved is True
        assert lead.status is LeadStatus.VERIFIED

    @pytest.mark.parametrize("status", [LeadStatus.SOURCED, LeadStatus.ENRICHED,
                                        LeadStatus.EMAIL_FOUND])
    def test_a_non_bulk_imported_lead_still_cannot_be_manually_verified(
            self, status) -> None:
        lead = _FakeLead(status, source="apollo")
        with pytest.raises(lead_status.InvalidTransition):
            lead_status.set_status(_NoopSession(), lead, LeadStatus.VERIFIED)
        assert lead.status is status


# --------------------------------------------------------------------------
# Doubles. The rules under test are pure except for the stop_for_status call,
# so a real DB session would only slow the suite down and hide the assertion
# that matters (that stop_for_status is called, once, with commit=False).
# --------------------------------------------------------------------------

#: Means "no .source attribute at all", distinct from source=None, so a
#: double built with no source kwarg behaves exactly like a real ORM Lead
#: object that was never given one -- not like one explicitly set to None.
_NO_SOURCE = object()


class _FakeLead:
    def __init__(self, status: LeadStatus, *, source: object = _NO_SOURCE) -> None:
        self.status = status
        self.id = "11111111-1111-1111-1111-111111111111"
        if source is not _NO_SOURCE:
            self.source = source


class _NoopSession:
    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1


def _spy_on_stop_for_status(monkeypatch) -> list[dict]:
    from app.services import sequence_engine

    calls: list[dict] = []

    def fake(session, lead, *, reason=None, now=None, commit=True):
        calls.append({"session": session, "lead": lead, "reason": reason,
                      "commit": commit})
        return 0

    monkeypatch.setattr(sequence_engine, "stop_for_status", fake)
    return calls
