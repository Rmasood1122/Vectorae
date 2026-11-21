"""resume_lead_verification and rescore_leads_fpta.

Both wrap a REST route that had NO connector tool and NO web-app button, so
the only two recovery paths for a stalled lead pipeline could not be reached
from the product. That is not theoretical: 21 leads sat at `email_found`,
unscored, for ten days on the one live strategy while the scorer itself was
healthy.

What matters about them:
  * they spend money, so they are destructive and need leadpilot:write;
  * they touch only the caller's own strategy (R-C4);
  * rescore does NOT need verification to have finished -- EMAIL_FOUND is
    scorable, which is the whole reason it can rescue a stalled pipeline;
  * a resume with nothing parked is refused, not silently "successful";
  * every call writes one mcp.<tool> audit row (CONN-AUDIT).

Offline and deterministic (R-G6): no Celery, no network, no real model.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from tests.mcp.conftest import call_tool, data, error_text, mcp_token  # noqa: F401

WRITE = "leadpilot:read leadpilot:write"


@pytest.fixture()
def chains(monkeypatch):
    """Resume chains are recorded, never handed to Celery."""
    from app.workers import lead_tasks

    started: list[str] = []
    monkeypatch.setattr(lead_tasks, "start_resume_chain",
                        lambda batch_id: started.append(str(batch_id)))
    return started


def _parked_batch(db, strategy, *, leads=2, title="Owner"):
    """A finished batch still holding EMAIL_FOUND leads -- a stalled pipeline."""
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=leads,
                        stage=m.BatchStage.FINALIZED, source_provider="fakesource",
                        verifier_provider="fakeverifier")
    db.add(batch)
    db.flush()
    rows = []
    for i in range(leads):
        lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source="apollo",
                      external_id=f"PARK{i}", full_name=f"Parked {i}", title=title,
                      company="Acme", email=f"parked{i}@acme.example",
                      status=m.LeadStatus.EMAIL_FOUND)
        db.add(lead)
        rows.append(lead)
    db.commit()
    return batch, rows


def _audit_rows(db, tool: str):
    return db.execute(
        select(m.SecurityAuditEvent).where(
            m.SecurityAuditEvent.action == f"mcp.{tool}")).scalars().all()


class TestResumeLeadVerification:

    def test_a_parked_batch_is_resumed_and_the_chain_is_started(
            self, db_session, world, chains):
        batch, _ = _parked_batch(db_session, world.mine.strategy)

        out = data(call_tool(world.me, "resume_lead_verification",
                             {"strategy_id": str(world.mine.strategy.id)},
                             scope=WRITE))

        assert out["leads_to_verify"] == 2
        assert str(batch.id) in out["resumed"]
        assert chains == [str(batch.id)], "the verify -> finalize chain was not started"

    def test_nothing_parked_is_refused_not_silently_successful(
            self, db_session, world, chains):
        """world.mine's leads are all VERIFIED, so nothing is waiting."""
        result = call_tool(world.me, "resume_lead_verification",
                           {"strategy_id": str(world.mine.strategy.id)}, scope=WRITE)

        assert "waiting for email verification" in error_text(result)
        assert chains == [], "a chain was started with nothing to verify"

    def test_another_tenants_strategy_is_refused(self, db_session, world, chains):
        result = call_tool(world.me, "resume_lead_verification",
                           {"strategy_id": str(world.theirs.strategy.id)}, scope=WRITE)

        assert result.is_error
        assert chains == [], "another tenant's pipeline was started"

    def test_the_call_is_audited(self, db_session, world, chains):
        _parked_batch(db_session, world.mine.strategy)
        call_tool(world.me, "resume_lead_verification",
                  {"strategy_id": str(world.mine.strategy.id)}, scope=WRITE)

        rows = _audit_rows(db_session, "resume_lead_verification")
        assert rows, "no mcp.resume_lead_verification audit row (CONN-AUDIT)"
        assert rows[-1].details_json["actor_channel"] == "mcp"


class TestRescoreLeadsFpta:

    def test_it_scores_an_email_found_lead_without_waiting_for_verification(
            self, db_session, world, fake_claude):
        """The point of this tool: EMAIL_FOUND is scorable, so a pipeline whose
        verification stalled can still be scored."""
        _, leads = _parked_batch(db_session, world.mine.strategy)
        for lead in leads:
            assert lead.fpta_scored_at is None

        out = data(call_tool(world.me, "rescore_leads_fpta",
                             {"strategy_id": str(world.mine.strategy.id)},
                             scope=WRITE))

        assert out["eligible"] >= 2
        assert out["scored"] >= 2
        for lead in leads:
            db_session.refresh(lead)
            assert lead.fpta_scored_at is not None, "an EMAIL_FOUND lead was not scored"

    def test_only_unscored_does_not_overwrite_a_score_someone_acted_on(
            self, db_session, world, fake_claude):
        _, leads = _parked_batch(db_session, world.mine.strategy)
        call_tool(world.me, "rescore_leads_fpta",
                  {"strategy_id": str(world.mine.strategy.id)}, scope=WRITE)
        db_session.refresh(leads[0])
        first_scored_at = leads[0].fpta_scored_at
        assert first_scored_at is not None

        out = data(call_tool(world.me, "rescore_leads_fpta",
                             {"strategy_id": str(world.mine.strategy.id),
                              "only_unscored": True}, scope=WRITE))

        assert out["eligible"] == 0, "an already-scored lead was picked up again"
        db_session.refresh(leads[0])
        assert leads[0].fpta_scored_at == first_scored_at

    def test_another_tenants_strategy_is_refused(self, db_session, world):
        result = call_tool(world.me, "rescore_leads_fpta",
                           {"strategy_id": str(world.theirs.strategy.id)}, scope=WRITE)
        assert result.is_error

    def test_the_call_is_audited(self, db_session, world, fake_claude):
        _parked_batch(db_session, world.mine.strategy)
        call_tool(world.me, "rescore_leads_fpta",
                  {"strategy_id": str(world.mine.strategy.id)}, scope=WRITE)

        rows = _audit_rows(db_session, "rescore_leads_fpta")
        assert rows, "no mcp.rescore_leads_fpta audit row (CONN-AUDIT)"
        assert rows[-1].details_json["actor_channel"] == "mcp"


class TestBothCallersShareOnePath:
    """CONN-SERVICES (M-5): the REST route and the connector tool must pick the
    SAME leads.

    Raised as a Major by the advisory review on #290, and it was right: the
    eligibility query and the `metered` block were copied into the tool rather
    than shared, so a later filter added to the route alone -- a suppression
    check, a plan gate -- would have left the connector scoring leads it should
    not, with nothing failing. Both now call
    `fpta_scoring.rescore_strategy`, and this test is what keeps them there:
    it asserts the two callers agree on a fixture built to be discriminating.
    """

    def _mixed_pool(self, db, strategy):
        """One lead of every kind the eligibility rules must separate."""
        from app.services import local_business

        rows = {}
        # eligible: email_found, no score, a real source
        rows["unscored"] = m.Lead(
            strategy_id=strategy.id, source="apollo", external_id="MIX1",
            full_name="Unscored One", title="Owner", company="Acme",
            email="mix1@acme.example", status=m.LeadStatus.EMAIL_FOUND)
        # NOT eligible under only_unscored: already carries a score
        rows["scored"] = m.Lead(
            strategy_id=strategy.id, source="apollo", external_id="MIX2",
            full_name="Scored One", title="Owner", company="Acme",
            email="mix2@acme.example", status=m.LeadStatus.EMAIL_FOUND,
            fpta_overall=61,
            fpta_scored_at=datetime(2026, 11, 1, tzinfo=timezone.utc))
        # never eligible: an imported customer is a consumer (local business)
        rows["customer"] = m.Lead(
            strategy_id=strategy.id, source=local_business.CUSTOMER_SOURCE,
            external_id="MIX3", full_name="Customer One", title="Owner",
            company="Acme", email="mix3@acme.example",
            status=m.LeadStatus.EMAIL_FOUND)
        # never eligible: a dropped lead is not in SCORABLE
        rows["dropped"] = m.Lead(
            strategy_id=strategy.id, source="apollo", external_id="MIX4",
            full_name="Dropped One", title="Owner", company="Acme",
            email="mix4@acme.example", status=m.LeadStatus.DROPPED)
        for lead in rows.values():
            db.add(lead)
        db.commit()
        return rows

    def _eligible_ids(self, db, strategy, *, only_unscored):
        """The lead set `rescore_strategy` would act on, without scoring."""
        from sqlalchemy import select as sa_select

        from app.services import fpta_scoring, local_business

        where = [m.Lead.strategy_id == strategy.id,
                 m.Lead.status.in_(fpta_scoring.SCORABLE),
                 m.Lead.source != local_business.CUSTOMER_SOURCE]
        if only_unscored:
            where.append(m.Lead.fpta_scored_at.is_(None))
        return {str(r.id) for r in
                db.execute(sa_select(m.Lead).where(*where)).scalars().all()}

    @pytest.mark.parametrize("only_unscored", [True, False])
    def test_the_route_and_the_tool_select_the_same_leads(
            self, db_session, world, only_unscored):
        import inspect

        from app.api import leads as leads_api
        from app.mcp.tools import lead_ops
        from app.services import fpta_scoring

        rows = self._mixed_pool(db_session, world.mine.strategy)
        expected = self._eligible_ids(db_session, world.mine.strategy,
                                      only_unscored=only_unscored)

        # The customer and the dropped lead are excluded either way: if this
        # ever stops holding, the fixture has stopped being discriminating.
        assert str(rows["customer"].id) not in expected
        assert str(rows["dropped"].id) not in expected
        assert str(rows["unscored"].id) in expected
        # And only_unscored must genuinely change the set, or the parametrize
        # proves nothing. (An earlier draft of this fixture left
        # fpta_scored_at None on the "scored" row, which made both cases
        # identical and the parametrize decorative.)
        assert (str(rows["scored"].id) in expected) is (not only_unscored)

        # Both callers reach the ONE service function...
        route_src = inspect.getsource(leads_api.rescore_strategy_fpta)
        tool_src = inspect.getsource(lead_ops.register)
        assert "fpta_scoring.rescore_strategy(" in route_src, (
            "the REST route no longer calls the shared service (CONN-SERVICES)")
        assert "fpta_scoring.rescore_strategy(" in tool_src, (
            "the connector tool no longer calls the shared service (CONN-SERVICES)")
        # ...and neither reimplements the eligibility query beside it.
        for name, src in (("route", route_src), ("tool", tool_src)):
            assert "fpta_scoring.SCORABLE" not in src, (
                f"the {name} filters on SCORABLE itself again; that is the "
                "duplication CONN-SERVICES forbids")
            assert "CUSTOMER_SOURCE" not in src, (
                f"the {name} re-applies the customer exclusion itself; it "
                "belongs in fpta_scoring.rescore_strategy alone")

        # And the service really does act on exactly that set.
        captured: list[list] = []
        real = fpta_scoring.score_leads

        def spy(session, strategy, leads, *a, **kw):
            captured.append(list(leads))
            return real(session, strategy, leads, *a, **kw)

        import app.services.fpta_scoring as mod
        mod.score_leads, old = spy, mod.score_leads
        try:
            fpta_scoring.rescore_strategy(
                db_session, world.mine.strategy, world.me,
                only_unscored=only_unscored, limit=1000)
        finally:
            mod.score_leads = old

        assert captured, "rescore_strategy never called score_leads"
        assert {str(lead.id) for lead in captured[0]} == expected
