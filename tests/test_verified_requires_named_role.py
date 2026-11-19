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

from pathlib import Path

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

class TestEveryAutomaticPathIsGated:
    """The claim "turning the waterfall on cannot bypass it" has to be tested,
    not asserted. Three functions promote a lead from a verifier verdict, and
    a per-site unit test cannot catch a FOURTH added later -- so this scans
    the source and requires every function that reads a verdict mapping to
    also call the gate.

    The rule is function-scoped rather than matched on the assignment's
    right-hand side: hoisting the verdict into a local (`raw_status = ...`)
    is a legitimate refactor that an expression-level check would miss, and
    did miss -- an earlier version of this guard went blind when exactly that
    refactor was made, which is why `test_the_scan_finds_the_known_sites`
    exists.
    """

    #: Reading one of these means the function turns a verifier verdict into a
    #: lead status. Regexes, because plain substrings over-matched: the
    #: mapping's own definition (`LEAD_STATUS_FOR = {`), the property
    #: definition in app/integrations/base.py, `consent.lead_status(...)` and
    #: `body.lead_statuses` are all NOT verdict reads.
    MARKERS = (
        r"LEAD_STATUS_FOR\[",            # indexing the waterfall mapping
        r"\.lead_status(?![\w(])",        # VerificationResult.lead_status
    )
    GATE = "gate_automatic_verification"

    def _verdict_functions(self):
        """(file, function, source) for every function that reads a verdict."""
        import ast
        import re

        found = []
        for path in sorted(Path("app").rglob("*.py")):
            text = path.read_text()
            for node in ast.walk(ast.parse(text)):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                body = ast.get_source_segment(text, node) or ""
                if any(re.search(marker, body) for marker in self.MARKERS):
                    found.append((str(path), node.name, body))
        return found

    def test_the_scan_finds_the_known_sites(self):
        """Guard the guard: if this finds nothing, the test below is vacuous."""
        found = [(f, fn) for f, fn, _ in self._verdict_functions()]
        assert len(found) >= 3, (
            "expected at least the 3 known automatic promotion functions "
            f"(legacy verify, waterfall verify, champion tracker), found {found}"
        )

    def test_every_function_that_reads_a_verdict_calls_the_gate(self):
        ungated = [(f, fn) for f, fn, body in self._verdict_functions()
                   if self.GATE not in body]
        assert not ungated, (
            "this function turns a verifier verdict into a lead status without "
            "calling the named-role gate, so an untitled lead can become "
            f"VERIFIED and therefore enrollable: {ungated}"
        )


class TestTheHoldReasonIsRecorded:
    """FLAGGED routes a lead to a person. That person must be able to tell
    "no named role" apart from a risky or unknown verdict -- the provider's
    own dict still says deliverable/100, which is true and stays."""

    def test_an_untitled_lead_records_why_it_was_held(
            self, db_session, verified_strategy, lead_batch, fake_verifier):
        _lead(db_session, verified_strategy, lead_batch,
              title=None, ext="H1", email="info@blaze.test")

        lead_tasks.verify_emails_impl(
            db_session, lead_batch.id, verifier=fake_verifier)

        lead = db_session.query(m.Lead).filter(m.Lead.external_id == "H1").one()
        assert lead.status is LeadStatus.FLAGGED
        assert lead.enrichment_json[lead_status.STATUS_HOLD] == (
            lead_status.NO_NAMED_ROLE), (
            "the lead was held but nothing records why, so it is "
            "indistinguishable from a risky or unknown verdict"
        )
        # The provider's verdict is untouched: it really did say deliverable.
        assert lead.enrichment_json["verification"]["status"] == "deliverable"

    def test_a_titled_lead_records_no_hold(
            self, db_session, verified_strategy, lead_batch, fake_verifier):
        _lead(db_session, verified_strategy, lead_batch,
              title="Owner", ext="H2", email="owner@blaze.test")

        lead_tasks.verify_emails_impl(
            db_session, lead_batch.id, verifier=fake_verifier)

        lead = db_session.query(m.Lead).filter(m.Lead.external_id == "H2").one()
        assert lead.status is LeadStatus.VERIFIED
        assert lead_status.STATUS_HOLD not in (lead.enrichment_json or {})

    def test_a_stale_hold_is_cleared(self):
        """A lead that gains a title and re-verifies must not keep the hold."""
        held = lead_status.with_hold({}, LeadStatus.VERIFIED, LeadStatus.FLAGGED)
        assert held[lead_status.STATUS_HOLD] == lead_status.NO_NAMED_ROLE
        cleared = lead_status.with_hold(
            held, LeadStatus.VERIFIED, LeadStatus.VERIFIED)
        assert lead_status.STATUS_HOLD not in cleared


class TestTheWaterfallVerifyStage:
    """F01 waterfall, the path that is live once
    `waterfall_enrichment_enabled` is switched on."""

    def _waterfall_lead(self, db_session, strategy, batch, *, title, ext, email):
        from app.services import waterfall_enrichment as wf

        lead = _lead(db_session, strategy, batch, title=title, ext=ext, email=email)
        wf.store_verdict(lead, verdict=wf.VALID, email=email, provider="apollo",
                         verifier="hunter", score=95, legacy_status="deliverable")
        db_session.commit()
        return lead

    @pytest.fixture()
    def waterfall_on(self, db_session):
        from app.services import system_settings

        system_settings.set(db_session, "waterfall_enrichment_enabled", True)
        db_session.commit()

    def test_a_titled_lead_still_reaches_verified(
            self, db_session, verified_strategy, lead_batch, fake_verifier,
            waterfall_on):
        self._waterfall_lead(db_session, verified_strategy, lead_batch,
                             title="Owner", ext="W1", email="owner@blaze.test")

        counts = lead_tasks.verify_emails_impl(
            db_session, lead_batch.id, verifier=fake_verifier)

        lead = db_session.query(m.Lead).filter(m.Lead.external_id == "W1").one()
        assert lead.status is LeadStatus.VERIFIED
        assert counts["verified"] == 1

    def test_an_untitled_valid_lead_holds_at_flagged(
            self, db_session, verified_strategy, lead_batch, fake_verifier,
            waterfall_on):
        """A VALID verdict with no named role must not become mailable just
        because the waterfall flag is on."""
        self._waterfall_lead(db_session, verified_strategy, lead_batch,
                             title=None, ext="W2", email="info@blaze.test")

        counts = lead_tasks.verify_emails_impl(
            db_session, lead_batch.id, verifier=fake_verifier)

        lead = db_session.query(m.Lead).filter(m.Lead.external_id == "W2").one()
        assert lead.status is LeadStatus.FLAGGED, (
            "the waterfall path promoted an untitled lead to VERIFIED -- the "
            "named-role gate is bypassed when the flag is on"
        )
        assert counts["verified"] == 0
        assert counts["flagged"] == 1
