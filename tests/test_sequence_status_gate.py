"""GAP-LV-08: `Sequence.status` must actually stop a sequence.

WHY THIS FILE EXISTS
    Before this change `Sequence.status` gated NOTHING. Measured, not assumed:
    `rg 'sequence.status' app/workers/outreach_tasks.py app/services/sequence_engine.py`
    returned no hits at all, and `enroll_leads` never looked at it. So a
    sequence shown as `paused` in the UI and in the connector's
    `list_sequences` still enrolled leads and still sent. That is worse than a
    missing feature: it is a control that reads like a switch and does
    nothing, so an operator who pauses a sequence to stop it believes they
    have (GAP-LV-06 is three such sequences on one strategy).

THE TRAP THIS PINS
    "Refuse any non-ACTIVE sequence" is the obvious rule and it is WRONG.
    Autopilot creates a DRAFT sequence, enrolls into it, and only then marks
    it ACTIVE (`app/services/autopilot.py` create_sequence -> enroll_leads ->
    status = ACTIVE). Refusing DRAFT would break every Autopilot launch. Only
    PAUSED and COMPLETED stop a sequence; DRAFT and PENDING_APPROVAL are
    pre-launch. Both halves are asserted here so neither can be "tidied up"
    into the other.

Offline and deterministic (R-G6): SQLite session fixture, no network.
"""

from __future__ import annotations

import pytest

from app.db import models as m
from app.services import sequence_engine as engine

PRE_LAUNCH = (m.SequenceStatus.DRAFT, m.SequenceStatus.PENDING_APPROVAL)
STOPPED = (m.SequenceStatus.PAUSED, m.SequenceStatus.COMPLETED)


def _sequence(db, status: m.SequenceStatus, *, steps: int = 1) -> m.Sequence:
    user = m.User(email=f"owner-{status.value}@leadpilot.dev", email_verified=True)
    db.add(user)
    db.flush()
    product = m.Product(user=user, name="P", description="p",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.NO_CLIENTS)
    db.add(strategy)
    db.flush()
    sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                          name="Outreach", status=status)
    db.add(sequence)
    db.flush()
    for i in range(1, steps + 1):
        db.add(m.SequenceStep(sequence_id=sequence.id, step_no=i, template="brief",
                              variant="A", delay_days=0 if i == 1 else 2))
    db.commit()
    return sequence


class TestTheSetItself:
    def test_paused_and_completed_stop_a_sequence(self) -> None:
        assert engine.STOPPED_SEQUENCE_STATUSES == set(STOPPED)

    @pytest.mark.parametrize("status", PRE_LAUNCH, ids=[s.value for s in PRE_LAUNCH])
    def test_pre_launch_statuses_do_not(self, status) -> None:
        """Autopilot enrolls into a DRAFT sequence and only then marks it
        ACTIVE, so treating DRAFT as stopped would break every launch."""
        assert status not in engine.STOPPED_SEQUENCE_STATUSES

    def test_active_is_never_stopped(self) -> None:
        assert m.SequenceStatus.ACTIVE not in engine.STOPPED_SEQUENCE_STATUSES

    def test_every_status_is_classified_one_way_or_the_other(self) -> None:
        """A new SequenceStatus must be placed deliberately, not defaulted."""
        known = set(engine.STOPPED_SEQUENCE_STATUSES) | set(PRE_LAUNCH) | {
            m.SequenceStatus.ACTIVE}
        assert set(m.SequenceStatus) == known, (
            "a SequenceStatus was added; decide whether it stops a sequence "
            "and update STOPPED_SEQUENCE_STATUSES and this test together")


class TestEnrollment:
    @pytest.mark.parametrize("status", STOPPED, ids=[s.value for s in STOPPED])
    def test_a_stopped_sequence_refuses_to_enroll(self, db_session, status) -> None:
        """The GAP-LV-08 headline: this used to succeed."""
        sequence = _sequence(db_session, status)
        with pytest.raises(engine.SequenceStopped) as caught:
            engine.enroll_leads(db_session, sequence)
        assert caught.value.status is status
        assert "resume it before enrolling" in str(caught.value)
        assert isinstance(caught.value, ValueError), "callers may catch ValueError"

    @pytest.mark.parametrize("status", STOPPED, ids=[s.value for s in STOPPED])
    def test_the_status_is_checked_before_anything_else(self, db_session,
                                                        status) -> None:
        """A stepless PAUSED sequence must report the pause, not the steps.

        Ordering matters: the cheap, decisive refusal comes first, so no work
        and no provider call happens for a sequence that cannot enroll.
        """
        sequence = _sequence(db_session, status, steps=0)
        with pytest.raises(engine.SequenceStopped):
            engine.enroll_leads(db_session, sequence)

    @pytest.mark.parametrize("status", PRE_LAUNCH, ids=[s.value for s in PRE_LAUNCH])
    def test_a_pre_launch_sequence_still_gets_past_the_gate(self, db_session,
                                                           status) -> None:
        """It may fail later for its own reasons -- it must not fail HERE."""
        sequence = _sequence(db_session, status)
        try:
            engine.enroll_leads(db_session, sequence)
        except engine.SequenceStopped:  # pragma: no cover - the regression
            pytest.fail(f"{status.value} must not be treated as stopped: "
                        f"Autopilot enrolls into a DRAFT sequence before "
                        f"marking it ACTIVE")

    def test_an_active_sequence_gets_past_the_gate(self, db_session) -> None:
        sequence = _sequence(db_session, m.SequenceStatus.ACTIVE)
        try:
            engine.enroll_leads(db_session, sequence)
        except engine.SequenceStopped:  # pragma: no cover
            pytest.fail("an active sequence must enroll")


class TestTheHelper:
    @pytest.mark.parametrize("status", STOPPED, ids=[s.value for s in STOPPED])
    def test_stopped(self, db_session, status) -> None:
        assert engine.sequence_is_stopped(_sequence(db_session, status)) is True

    @pytest.mark.parametrize("status", (*PRE_LAUNCH, m.SequenceStatus.ACTIVE),
                             ids=lambda s: s.value)
    def test_not_stopped(self, db_session, status) -> None:
        assert engine.sequence_is_stopped(_sequence(db_session, status)) is False
