"""A scoring failure must not look like 'there was nothing to score'.

`lead_scoring.score_batch` is the only automatic scorer: the sourcing and the
import chains both reach it through `finalize_lead_batch_impl`, which logs
nothing at all when it returns 0 (`app/workers/lead_tasks.py:803`).

score_batch returns 0 for four very different reasons -- scoring switched off,
no batch or strategy, no scorable lead, or a genuine exception. Today all four
are silent or near-silent, so a provider outage that stops every lead being
scored is indistinguishable from a batch that simply had nothing to do. These
tests pin the distinction: a real failure is an ERROR, a benign zero is not.

Offline and deterministic (R-G6): no network, no model, no clock dependency.
"""

from __future__ import annotations

import logging

import pytest

from app.db import models as m
from app.services import lead_scoring

LOGGER = "app.services.lead_scoring"


def _scorable_lead(db_session, strategy, batch, ext: str = "SV1") -> m.Lead:
    lead = m.Lead(
        strategy_id=strategy.id, batch_id=batch.id, source="apollo", external_id=ext,
        full_name="Sara Khan", title="Owner", company="Blaze Safety",
        email="sara@blaze.test", status=m.LeadStatus.EMAIL_FOUND,
    )
    db_session.add(lead)
    db_session.commit()
    return lead


class TestScoringFailureIsDistinguishableFromNothingToScore:

    def test_an_exception_while_scoring_is_logged_at_error(
            self, db_session, verified_strategy, lead_batch, monkeypatch, caplog):
        """A fault inside scoring must be loud enough to find after the fact."""
        _scorable_lead(db_session, verified_strategy, lead_batch)

        def _boom(*_args, **_kwargs):
            raise RuntimeError("scoring provider down")

        monkeypatch.setattr(lead_scoring, "score_leads", _boom)

        with caplog.at_level(logging.DEBUG, logger=LOGGER):
            assert lead_scoring.score_batch(db_session, lead_batch.id) == 0

        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert errors, (
            "a scoring failure was not logged at ERROR, so it reads exactly like "
            "'this batch had nothing to score'"
        )

    def test_a_batch_with_no_scorable_lead_is_not_an_error(
            self, db_session, lead_batch, caplog):
        """The control: a genuinely empty batch must stay quiet."""
        with caplog.at_level(logging.DEBUG, logger=LOGGER):
            assert lead_scoring.score_batch(db_session, lead_batch.id) == 0

        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert not errors, f"an empty batch was reported as a failure: {errors}"

    def test_eligible_leads_that_all_fail_to_score_are_reported(
            self, db_session, verified_strategy, lead_batch, monkeypatch, caplog):
        """The silent case: leads were eligible, none came back scored.

        score_leads swallowing a per-lead fault and returning 0 is today
        indistinguishable from an empty batch.
        """
        _scorable_lead(db_session, verified_strategy, lead_batch)
        monkeypatch.setattr(lead_scoring, "score_leads", lambda *a, **k: 0)

        with caplog.at_level(logging.DEBUG, logger=LOGGER):
            assert lead_scoring.score_batch(db_session, lead_batch.id) == 0

        warned = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert warned, (
            "1 lead was eligible and 0 were scored, and nothing was logged"
        )
