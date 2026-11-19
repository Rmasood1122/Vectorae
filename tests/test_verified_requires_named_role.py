"""Automatic promotion to VERIFIED requires a named role.

Spec: docs/features/verified-requires-named-role.md.

`verified` IS the send gate -- `sequence_engine.ENROLLABLE_STATUSES` is
exactly {VERIFIED} (`app/services/sequence_engine.py:91`) -- so a rule that
promotes a lead to it is a rule about who may be mailed. Before this, the
verifier's verdict decided alone, which made a generic company inbox with no
human attached fully mailable (the real McCarthy Building Companies row:
`title: null`, `deliverable`, score 100).

Offline and deterministic (R-G6): FakeVerifier, no network, no model.
"""

from __future__ import annotations

import pytest

from app.db import models as m
from app.db.models import LeadStatus
from app.services import lead_status
from app.workers import lead_tasks


def _lead(db_session, strategy, batch, *, title, ext, email) -> m.Lead:
    lead = m.Lead(
        strategy_id=strategy.id, batch_id=batch.id, source="apollo",
        external_id=ext, full_name="Sara Khan", title=title,
        company="Blaze Safety", email=email, status=LeadStatus.EMAIL_FOUND,
    )
    db_session.add(lead)
    db_session.commit()
    return lead


class TestTheGateItself:
    """gate_automatic_verification only ever holds a VERIFIED back."""

    @pytest.mark.parametrize("title", ["Owner", "Co-owner", "President Partner"])
    def test_a_named_role_keeps_verified(self, title):
        lead = m.Lead(title=title)
        assert lead_status.gate_automatic_verification(
            LeadStatus.VERIFIED, lead) is LeadStatus.VERIFIED

    @pytest.mark.parametrize("title", [None, "", "   ", "\t\n"])
    def test_no_named_role_holds_at_flagged(self, title):
        """A deliverable address with nobody behind it is not mailable."""
        lead = m.Lead(title=title)
        assert lead_status.gate_automatic_verification(
            LeadStatus.VERIFIED, lead) is LeadStatus.FLAGGED

    @pytest.mark.parametrize("status", [LeadStatus.FLAGGED, LeadStatus.DROPPED])
    def test_every_other_verdict_is_untouched(self, status):
        """The gate must not rescue a dropped lead or re-judge a flagged one."""
        assert lead_status.gate_automatic_verification(
            status, m.Lead(title=None)) is status
        assert lead_status.gate_automatic_verification(
            status, m.Lead(title="Owner")) is status


class TestTheLiveVerifyStage:
    """The legacy verifier is the path production runs:
    `waterfall_enrichment_enabled` is False by default
    (`app/services/system_settings.py:299`)."""

    def test_a_titled_lead_still_reaches_verified(
            self, db_session, verified_strategy, lead_batch, fake_verifier):
        _lead(db_session, verified_strategy, lead_batch,
              title="Owner", ext="T1", email="owner@blaze.test")

        counts = lead_tasks.verify_emails_impl(
            db_session, lead_batch.id, verifier=fake_verifier)

        lead = db_session.query(m.Lead).filter(
            m.Lead.external_id == "T1").one()
        assert lead.status is LeadStatus.VERIFIED
        assert counts["verified"] == 1

    def test_an_untitled_lead_with_the_same_verdict_holds_at_flagged(
            self, db_session, verified_strategy, lead_batch, fake_verifier):
        """Same deliverable verdict, no title -> flagged, not verified."""
        _lead(db_session, verified_strategy, lead_batch,
              title=None, ext="T2", email="info@blaze.test")

        counts = lead_tasks.verify_emails_impl(
            db_session, lead_batch.id, verifier=fake_verifier)

        lead = db_session.query(m.Lead).filter(
            m.Lead.external_id == "T2").one()
        assert lead.status is LeadStatus.FLAGGED, (
            "a deliverable address with no named role was promoted to "
            "VERIFIED, which makes it enrollable and mailable"
        )
        assert counts["verified"] == 0
        assert counts["flagged"] == 1

    def test_the_untitled_lead_is_not_enrollable(
            self, db_session, verified_strategy, lead_batch, fake_verifier):
        """The point of the gate: it keeps the lead out of ENROLLABLE_STATUSES."""
        from app.services.sequence_engine import ENROLLABLE_STATUSES

        _lead(db_session, verified_strategy, lead_batch,
              title=None, ext="T3", email="sales@blaze.test")
        lead_tasks.verify_emails_impl(
            db_session, lead_batch.id, verifier=fake_verifier)

        lead = db_session.query(m.Lead).filter(
            m.Lead.external_id == "T3").one()
        assert lead.status not in ENROLLABLE_STATUSES
