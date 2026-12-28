"""A lead dropped by a FAILURE gets another pass; one dropped by a DECISION does not.

Spec: docs/features/lead-recovery.md.

A lead dropped at the email stage was terminal -- nothing automatic ever
looked at it again. On the one live strategy that was 451 of 542 leads
(83%), most for reasons a re-run can genuinely change: a domain-lookup
provider that was failing, a geography rule since corrected, a name the
parser mangled. Re-sourcing instead pays a provider again for leads already
bought (GAP-LV-01).

The line that matters is WHICH drops may be retried. A failure of ours or of
a provider, yes. A person's own objection or an operator's exclusion, never
-- and an unrecognised reason is treated as the second kind, because
guessing wrong mails someone who asked not to be mailed.

Offline and deterministic (R-G6): SQLite, no network, injected clock and chain.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.db.models import LeadStatus
from app.services import lead_recovery

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)


class Chain:
    def __init__(self):
        self.started: list[str] = []

    def __call__(self, batch_id):
        self.started.append(batch_id)


def _batch(db_session, strategy, *, stage=m.BatchStage.FINALIZED, updated=None):
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=10, stage=stage,
                        source_provider="dataset", verifier_provider="fakeverifier")
    db_session.add(batch)
    db_session.commit()
    if updated is not None:
        batch.updated_at = updated
        db_session.commit()
    return batch


def _dropped(db_session, strategy, batch, *, reason, ext):
    lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source="dataset",
                  external_id=ext, full_name="John A Smith", company="Cool Air LLC",
                  status=LeadStatus.DROPPED,
                  enrichment_json={"dropped_reason": reason,
                                   "domain_lookup": {"result": "error"}})
    db_session.add(lead)
    db_session.commit()
    return lead


class TestClassify:
    @pytest.mark.parametrize("reason", sorted(lead_recovery.RECOVERABLE))
    def test_a_failure_is_recoverable(self, reason):
        assert lead_recovery.classify(reason) == "recoverable"

    @pytest.mark.parametrize("reason", sorted(lead_recovery.TERMINAL))
    def test_a_decision_is_terminal(self, reason):
        assert lead_recovery.classify(reason) == "terminal"

    @pytest.mark.parametrize("reason", [None, "", "something_new", "banana"])
    def test_an_unclassified_reason_is_not_recovered(self, reason):
        """Fails closed: an unknown reason might be a person's decision."""
        assert lead_recovery.classify(reason) == "unknown"

    def test_the_two_sets_do_not_overlap(self):
        assert not (lead_recovery.RECOVERABLE & set(lead_recovery.TERMINAL))


class TestSurvey:
    def test_it_counts_by_reason_without_writing(self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        _dropped(db_session, verified_strategy, batch, reason="no_domain", ext="S1")
        _dropped(db_session, verified_strategy, batch, reason="no_domain", ext="S2")
        _dropped(db_session, verified_strategy, batch, reason="suppressed", ext="S3")
        _dropped(db_session, verified_strategy, batch, reason="mystery", ext="S4")

        out = lead_recovery.survey(db_session, verified_strategy)

        assert out["dropped_total"] == 4
        assert out["recoverable_total"] == 2
        assert out["by_reason"]["recoverable"] == {"no_domain": 2}
        assert out["by_reason"]["terminal"] == {"suppressed": 1}
        assert out["by_reason"]["unknown"] == {"mystery": 1}
        assert db_session.query(m.Lead).filter(
            m.Lead.status == LeadStatus.DROPPED).count() == 4


class TestDryRun:
    def test_it_writes_nothing_and_starts_nothing(self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        lead = _dropped(db_session, verified_strategy, batch,
                        reason="domain_lookup_error", ext="D1")
        chain = Chain()

        out = lead_recovery.recover(db_session, verified_strategy, now=NOW,
                                    start_chain=chain)

        assert out["dry_run"] is True
        assert out["recovered"] == 1
        assert out["by_reason"] == {"domain_lookup_error": 1}
        db_session.refresh(lead)
        assert lead.status is LeadStatus.DROPPED
        assert chain.started == []


class TestApply:
    def test_a_recoverable_lead_goes_back_to_enriched(
            self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        lead = _dropped(db_session, verified_strategy, batch,
                        reason="domain_lookup_error", ext="A1")
        chain = Chain()

        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    now=NOW, start_chain=chain)

        db_session.refresh(lead)
        assert lead.status is LeadStatus.ENRICHED
        assert out["recovered"] == 1
        assert chain.started == [str(batch.id)]

    def test_the_previous_reason_is_kept_as_a_trail(self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        lead = _dropped(db_session, verified_strategy, batch,
                        reason="no_person_name", ext="A2")

        lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                              now=NOW, start_chain=Chain())

        db_session.refresh(lead)
        assert "dropped_reason" not in lead.enrichment_json
        assert lead.enrichment_json[lead_recovery.RECOVERED_FROM] == "no_person_name"
        assert lead.enrichment_json[lead_recovery.RECOVERY_COUNT] == 1

    def test_the_stale_domain_verdict_is_cleared(self, db_session, verified_strategy):
        """_no_domain_reason reads domain_lookup.result, so leaving the old
        one would make the next pass report a failure that already happened."""
        batch = _batch(db_session, verified_strategy)
        lead = _dropped(db_session, verified_strategy, batch,
                        reason="domain_lookup_error", ext="A3")

        lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                              now=NOW, start_chain=Chain())

        db_session.refresh(lead)
        assert "domain_lookup" not in lead.enrichment_json

    def test_recovering_twice_counts_twice(self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        lead = _dropped(db_session, verified_strategy, batch,
                        reason="no_email_found", ext="A4")

        lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                              now=NOW, start_chain=Chain())
        db_session.refresh(lead)
        lead.status = LeadStatus.DROPPED
        lead.enrichment_json = {**lead.enrichment_json, "dropped_reason": "no_email_found"}
        db_session.commit()
        # The first recovery left the batch at QUALIFYING with a fresh
        # heartbeat, which IS "still running" -- recovering it again right
        # away is correctly refused, or two chains would run over one batch
        # and pay the email finder twice. So the second pass is a later one.
        #
        # That heartbeat is written by the DB's onupdate at REAL wall-clock
        # time, not at NOW, so `later` must be measured from a pinned
        # heartbeat or this test silently decides whether it passes by how
        # far today's date has drifted from NOW. It did: written on
        # 2026-11-21 the real gap was ~22 h (outside the window, so the
        # recovery ran); from 2026-11-22 it was minutes (inside it, so the
        # batch read as still running and the count stayed at 1).
        batch.updated_at = NOW
        db_session.commit()
        later = NOW + timedelta(days=1)
        # Changed 2026-12-28: a second try within 30 days that would only ask
        # the same question again has to be asked for by its reason.
        lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                              reasons={"no_email_found"}, now=later, start_chain=Chain())

        db_session.refresh(lead)
        assert lead.enrichment_json[lead_recovery.RECOVERY_COUNT] == 2

    def test_recovering_again_immediately_is_refused_not_stranded(
            self, db_session, verified_strategy):
        """The bug the advisory reviewer found: a lead must never be moved
        out of DROPPED when its batch will not be dispatched, or nothing can
        ever see it again (survey/recover only look at DROPPED)."""
        batch = _batch(db_session, verified_strategy,
                       stage=m.BatchStage.VERIFYING,
                       updated=NOW - timedelta(seconds=30))
        lead = _dropped(db_session, verified_strategy, batch,
                        reason="no_domain", ext="A7")
        chain = Chain()

        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    now=NOW, start_chain=chain)

        db_session.refresh(lead)
        assert lead.status is LeadStatus.DROPPED, "stranded in enriched"
        assert lead.enrichment_json["dropped_reason"] == "no_domain"
        assert out["recovered"] == 0
        assert out["held"] == 1
        assert out["skipped_running"] == [str(batch.id)]
        assert chain.started == []

    def test_a_lead_with_no_batch_is_held_not_stranded(
            self, db_session, verified_strategy):
        """There is nothing to re-run for it, so moving it out of DROPPED
        would strand it exactly the same way."""
        lead = m.Lead(strategy_id=verified_strategy.id, batch_id=None,
                      source="dataset", external_id="A8", full_name="X",
                      status=LeadStatus.DROPPED,
                      enrichment_json={"dropped_reason": "no_domain"})
        db_session.add(lead)
        db_session.commit()

        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    now=NOW, start_chain=Chain())

        db_session.refresh(lead)
        assert lead.status is LeadStatus.DROPPED
        assert out["recovered"] == 0 and out["held"] == 1

    def test_a_gdpr_erased_lead_is_never_recovered(
            self, db_session, verified_strategy):
        """The erasure replaces enrichment_json with {"gdpr_deleted": True},
        so there is no dropped_reason left -- the guard keys on the flag."""
        batch = _batch(db_session, verified_strategy)
        lead = m.Lead(strategy_id=verified_strategy.id, batch_id=batch.id,
                      source="dataset", external_id="A9", full_name=None,
                      status=LeadStatus.DROPPED,
                      enrichment_json={"gdpr_deleted": True})
        db_session.add(lead)
        db_session.commit()

        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    now=NOW, start_chain=Chain())
        survey = lead_recovery.survey(db_session, verified_strategy)

        db_session.refresh(lead)
        assert lead.status is LeadStatus.DROPPED
        assert out["recovered"] == 0
        assert survey["erased"] == 1

    def test_a_terminal_lead_is_untouched(self, db_session, verified_strategy):
        """The guarantee that matters: a suppressed person is not re-opened."""
        batch = _batch(db_session, verified_strategy)
        lead = _dropped(db_session, verified_strategy, batch,
                        reason="suppressed", ext="A5")
        chain = Chain()

        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    now=NOW, start_chain=chain)

        db_session.refresh(lead)
        assert lead.status is LeadStatus.DROPPED
        assert lead.enrichment_json["dropped_reason"] == "suppressed"
        assert out["recovered"] == 0
        assert chain.started == []

    @pytest.mark.parametrize("reason", ["mystery", None])
    def test_an_unclassified_lead_is_untouched(
            self, db_session, verified_strategy, reason):
        batch = _batch(db_session, verified_strategy)
        lead = m.Lead(strategy_id=verified_strategy.id, batch_id=batch.id,
                      source="dataset", external_id="A6", full_name="X",
                      status=LeadStatus.DROPPED,
                      enrichment_json={"dropped_reason": reason} if reason else {})
        db_session.add(lead)
        db_session.commit()

        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    now=NOW, start_chain=Chain())

        db_session.refresh(lead)
        assert lead.status is LeadStatus.DROPPED
        assert out["recovered"] == 0


class TestScoping:
    def test_reasons_narrows_the_set(self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        keep = _dropped(db_session, verified_strategy, batch,
                        reason="domain_lookup_error", ext="N1")
        other = _dropped(db_session, verified_strategy, batch,
                         reason="no_email_found", ext="N2")

        out = lead_recovery.recover(db_session, verified_strategy,
                                    reasons={"domain_lookup_error"}, dry_run=False,
                                    now=NOW, start_chain=Chain())

        db_session.refresh(keep)
        db_session.refresh(other)
        assert keep.status is LeadStatus.ENRICHED
        assert other.status is LeadStatus.DROPPED
        assert out["recovered"] == 1

    def test_a_terminal_reason_passed_explicitly_is_refused(
            self, db_session, verified_strategy):
        """Asking to recover `suppressed` is a mistake worth an error, not a
        silent no-op that reads like success."""
        with pytest.raises(ValueError, match="suppressed"):
            lead_recovery.recover(db_session, verified_strategy,
                                  reasons={"suppressed"}, dry_run=False, now=NOW,
                                  start_chain=Chain())

    def test_limit_caps_the_batch(self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        for i in range(5):
            _dropped(db_session, verified_strategy, batch,
                     reason="no_domain", ext=f"L{i}")

        out = lead_recovery.recover(db_session, verified_strategy, limit=2,
                                    dry_run=False, now=NOW, start_chain=Chain())

        assert out["recovered"] == 2
        assert db_session.query(m.Lead).filter(
            m.Lead.status == LeadStatus.ENRICHED).count() == 2

    def test_another_strategys_leads_are_never_touched(
            self, db_session, verified_strategy, product_with_strategy):
        """R-C4: every query is scoped to the strategy passed in."""
        _, second_strategy = product_with_strategy(m.FlowType.WITH_CLIENTS)
        second_strategy.status = m.StrategyStatus.VERIFIED
        db_session.commit()
        mine = _batch(db_session, verified_strategy)
        theirs = _batch(db_session, second_strategy)
        _dropped(db_session, verified_strategy, mine, reason="no_domain", ext="M1")
        other = _dropped(db_session, second_strategy, theirs,
                         reason="no_domain", ext="O1")

        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    now=NOW, start_chain=Chain())

        db_session.refresh(other)
        assert other.status is LeadStatus.DROPPED
        assert out["recovered"] == 1


class TestRunningBatches:
    def test_a_batch_still_running_is_not_re_dispatched(
            self, db_session, verified_strategy):
        """Two passes over one batch would pay the email finder twice."""
        batch = _batch(db_session, verified_strategy,
                       stage=m.BatchStage.FINDING_EMAILS,
                       updated=NOW - timedelta(seconds=30))
        _dropped(db_session, verified_strategy, batch, reason="no_domain", ext="R1")
        chain = Chain()

        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    now=NOW, start_chain=chain)

        assert out["batches"] == []
        assert out["skipped_running"] == [str(batch.id)]
        assert chain.started == []

    def test_a_long_stale_running_batch_is_re_dispatched(
            self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy,
                       stage=m.BatchStage.FINDING_EMAILS,
                       updated=NOW - timedelta(days=3))
        _dropped(db_session, verified_strategy, batch, reason="no_domain", ext="R2")
        chain = Chain()

        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    now=NOW, start_chain=chain)

        assert out["batches"] == [str(batch.id)]
        assert chain.started == [str(batch.id)]

    def test_the_batch_is_set_to_the_stage_before_find_emails(
            self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy, stage=m.BatchStage.FAILED)
        batch.error = "something old"
        db_session.commit()
        _dropped(db_session, verified_strategy, batch, reason="no_domain", ext="R3")

        lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                              now=NOW, start_chain=Chain())

        db_session.refresh(batch)
        assert batch.stage is m.BatchStage.QUALIFYING
        assert batch.error is None


# --------------------------------------------------------------------------
# The HTTP routes
# --------------------------------------------------------------------------


class TestTheRoutes:
    """GET  /strategies/{id}/leads/recovery  -- survey, reads only
    POST /strategies/{id}/leads/recovery  -- recover, dry run by default"""

    @pytest.fixture(autouse=True)
    def _no_chain(self, monkeypatch):
        from app.workers import lead_tasks

        started: list[str] = []
        monkeypatch.setattr(lead_tasks, "start_recovery_chain", started.append)
        return started

    def _auth(self, test_user):
        from tests.conftest import auth_headers

        return auth_headers(test_user)

    def test_the_survey_reports_by_reason(
            self, client, db_session, verified_strategy, test_user):
        batch = _batch(db_session, verified_strategy)
        _dropped(db_session, verified_strategy, batch, reason="no_domain", ext="H1")
        _dropped(db_session, verified_strategy, batch, reason="suppressed", ext="H2")

        r = client.get(f"/strategies/{verified_strategy.id}/leads/recovery",
                       headers=self._auth(test_user))

        assert r.status_code == 200
        body = r.json()
        assert body["dropped_total"] == 2
        assert body["recoverable_total"] == 1
        assert body["by_reason"]["terminal"] == {"suppressed": 1}

    def test_the_post_is_a_dry_run_by_default(
            self, client, db_session, verified_strategy, test_user, _no_chain):
        batch = _batch(db_session, verified_strategy)
        lead = _dropped(db_session, verified_strategy, batch,
                        reason="no_domain", ext="H3")

        r = client.post(f"/strategies/{verified_strategy.id}/leads/recovery",
                        headers=self._auth(test_user))

        assert r.status_code == 200
        assert r.json()["dry_run"] is True
        db_session.expire_all()
        assert db_session.get(m.Lead, lead.id).status is LeadStatus.DROPPED
        assert _no_chain == []

    def test_applying_it_recovers_and_dispatches(
            self, client, db_session, verified_strategy, test_user, _no_chain):
        batch = _batch(db_session, verified_strategy)
        lead = _dropped(db_session, verified_strategy, batch,
                        reason="domain_lookup_error", ext="H4")

        r = client.post(f"/strategies/{verified_strategy.id}/leads/recovery"
                        "?dry_run=false", headers=self._auth(test_user))

        assert r.status_code == 200
        assert r.json()["recovered"] == 1
        db_session.expire_all()
        assert db_session.get(m.Lead, lead.id).status is LeadStatus.ENRICHED
        assert _no_chain == [str(batch.id)]

    def test_a_terminal_reason_is_refused_with_a_coded_error(
            self, client, db_session, verified_strategy, test_user):
        """ERRORS.md: lead_recovery_reason_not_recoverable."""
        r = client.post(f"/strategies/{verified_strategy.id}/leads/recovery"
                        "?dry_run=false&reasons=suppressed",
                        headers=self._auth(test_user))

        assert r.status_code == 422
        assert r.json()["detail"]["error"] == "lead_recovery_reason_not_recoverable"
        assert "suppressed" in r.json()["detail"]["message"]

    def test_a_dry_run_with_a_terminal_reason_is_refused_too(
            self, client, db_session, verified_strategy, test_user):
        r = client.post(f"/strategies/{verified_strategy.id}/leads/recovery"
                        "?reasons=suppressed", headers=self._auth(test_user))

        assert r.status_code == 422
        assert r.json()["detail"]["error"] == "lead_recovery_reason_not_recoverable"

    def test_another_accounts_strategy_is_404_on_both_routes(
            self, client, db_session, test_user):
        """R-C4: 404, not 403, so existence cannot be probed."""
        other = m.User(email="other-recovery@leadpilot.dev", email_verified=True)
        db_session.add(other)
        db_session.flush()
        product = m.Product(user=other, name="Theirs",
                            description="another account's product",
                            type=m.ProductType.SKILL)
        db_session.add(product)
        db_session.flush()
        theirs = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                            status=m.StrategyStatus.VERIFIED)
        db_session.add(theirs)
        db_session.commit()

        headers = self._auth(test_user)
        assert client.get(f"/strategies/{theirs.id}/leads/recovery",
                          headers=headers).status_code == 404
        assert client.post(f"/strategies/{theirs.id}/leads/recovery",
                           headers=headers).status_code == 404


class TestRetriedRecently:
    """282 leads were looked up again and 0 emails were found, and 281 were
    offered for a third, paid, try the same day."""

    def _retried(self, db, strategy, *, was="no_email_found", now_is="no_email_found",
                 at: datetime | None = NOW, ext="R1"):
        batch = _batch(db, strategy)
        batch.updated_at = NOW - timedelta(days=2)
        lead = _dropped(db, strategy, batch, reason=now_is, ext=ext)
        lead.enrichment_json = {**lead.enrichment_json, lead_recovery.RECOVERED_FROM: was,
                                lead_recovery.RECOVERY_COUNT: 1,
                                **({lead_recovery.RECOVERED_AT: at.strftime("%Y-%m-%dT%H:%M:%SZ")}
                                   if at else {})}
        db.commit()
        return lead

    def _offered(self, db, strategy, now):
        survey = lead_recovery.survey(db, strategy, now=now)
        dry = lead_recovery.recover(db, strategy, now=now, start_chain=Chain())
        assert survey["recoverable_total"] == dry["recovered"]          # they never disagree
        assert survey["retried_recently"] == dry["retried_recently"]
        return survey["recoverable_total"], survey["retried_recently"]

    @pytest.mark.parametrize("days,offered", [(0, 0), (29, 0), (31, 1)])
    def test_the_same_clean_answer_is_left_alone_for_thirty_days(
            self, db_session, verified_strategy, days, offered):
        self._retried(db_session, verified_strategy)
        now = NOW + timedelta(days=days)
        assert self._offered(db_session, verified_strategy, now) == (offered, 1 - offered)

    @pytest.mark.parametrize("was,now_is", [
        ("no_domain", "no_email_found"),                    # a different answer
        ("domain_lookup_error", "domain_lookup_error"),     # no answer: the provider failed
        ("email_provider_rejected", "email_provider_rejected"),
    ])
    def test_anything_else_is_still_offered(self, db_session, verified_strategy, was, now_is):
        self._retried(db_session, verified_strategy, was=was, now_is=now_is)
        assert self._offered(db_session, verified_strategy, NOW + timedelta(days=1)) == (1, 0)

    def test_leads_recovered_before_the_time_was_stored_count_from_their_last_change(
            self, db_session, verified_strategy):
        lead = self._retried(db_session, verified_strategy, at=None)
        lead.updated_at = NOW
        db_session.commit()
        assert self._offered(db_session, verified_strategy, NOW + timedelta(days=5)) == (0, 1)
        assert self._offered(db_session, verified_strategy, NOW + timedelta(days=40)) == (1, 0)

    def test_a_named_reason_retries_it_anyway_and_stamps_the_time(self, db_session,
                                                                  verified_strategy):
        lead = self._retried(db_session, verified_strategy)
        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    reasons={"no_email_found"}, now=NOW + timedelta(days=1),
                                    start_chain=Chain())
        assert (out["recovered"], out["retried_recently"]) == (1, 0)
        db_session.refresh(lead)
        assert lead.enrichment_json[lead_recovery.RECOVERED_AT].startswith("2026-11-2")
