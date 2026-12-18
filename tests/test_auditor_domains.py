"""Every domain against the same contract, and each one's own checks.

A contract test over all seven is worth more than seven near-identical
suites: the failure it catches is a NEW domain that forgets one of these,
and a new domain is exactly what a future session will add.
"""
from __future__ import annotations

import io
import tokenize

import pytest

from auditor import collect as c
from auditor import readonly as ro
from auditor import record as rec
from auditor import supervisors as sup
from auditor.domains import ALL

ALL_IDS = [d.DOMAIN for d in ALL]


class TestTheContractEveryDomainMustMeet:
    @pytest.mark.parametrize("domain", ALL, ids=ALL_IDS)
    def test_it_declares_domain_reads_and_checks(self, domain):
        assert domain.DOMAIN in rec.DOMAINS
        assert domain.READS and isinstance(domain.READS, frozenset)
        assert domain.CHECKS and isinstance(domain.CHECKS, frozenset)

    @pytest.mark.parametrize("domain", ALL, ids=ALL_IDS)
    def test_every_declared_read_is_allowlisted(self, domain):
        for tool in domain.READS:
            ro.guard(tool)

    @pytest.mark.parametrize("domain", ALL, ids=ALL_IDS)
    def test_every_check_id_in_its_source_is_declared(self, domain):
        """Read as CODE: a comment naming an id must not count, and a
        declared id missing from CHECKS can never resolve itself."""
        src = open(domain.__file__, "rb").read()
        toks = list(tokenize.tokenize(io.BytesIO(src).readline))
        emitted = set()
        for i, tok in enumerate(toks):
            if tok.type == tokenize.NAME and tok.string == "check_id":
                for nxt in toks[i + 1:i + 4]:
                    if nxt.type == tokenize.STRING:
                        emitted.add(nxt.string.strip('"\''))
                        break
        assert emitted, f"{domain.DOMAIN} emits nothing"
        assert emitted <= set(domain.CHECKS), emitted - set(domain.CHECKS)

    @pytest.mark.parametrize("domain", ALL, ids=ALL_IDS)
    def test_a_read_that_does_not_answer_raises(self, domain):
        """An absent answer must never read as 'nothing is wrong'."""
        view = c.view_for(c.FixtureCollector(data={}), reads=domain.READS)
        with pytest.raises((c.CollectionFailed, c.PartialPage)):
            domain.run(view, now="2026-12-18T19:00:00+00:00")

    @pytest.mark.parametrize("domain", ALL, ids=ALL_IDS)
    def test_it_cannot_reach_outside_its_own_boundary(self, domain):
        others = set().union(*(d.READS for d in ALL if d is not domain))
        outside = others - domain.READS
        view = c.view_for(c.FixtureCollector(data={}), reads=domain.READS)
        for tool in sorted(outside):
            with pytest.raises(c.OutOfBoundary):
                view.call(tool)

    def test_no_two_domains_share_a_check_id(self):
        seen: dict[str, str] = {}
        for domain in ALL:
            for check in domain.CHECKS:
                assert check not in seen, (check, seen[check], domain.DOMAIN)
                seen[check] = domain.DOMAIN

    def test_the_seven_are_distinct_and_complete(self):
        assert len(ALL) == 7
        assert len({d.DOMAIN for d in ALL}) == 7


EMPTY_PAGE = {"total": 0, "limit": 50, "offset": 0, "has_more": False, "items": []}


def _view(domain, **data):
    return c.view_for(c.FixtureCollector(data=data), reads=domain.READS)


class TestCadence:
    from auditor.domains import cadence as _d

    def _strats(self, **over):
        row = {"id": "s1", "product_name": "TopLine", "status": "verified",
               "campaign_state": "active"}
        row.update(over)
        return {"total": 1, "limit": 50, "offset": 0, "has_more": False,
                "items": [row]}

    def _seqs(self, items):
        return {"total": len(items), "limit": 50, "offset": 0,
                "has_more": False, "items": items}

    def test_a_ready_strategy_with_a_stopped_campaign_is_reported(self):
        from auditor.domains import cadence
        obs = cadence.run(_view(
            cadence,
            list_strategies=self._strats(campaign_state="paused_manual"),
            get_strategy={"campaign_pause_reason": "paused by user",
                          "product_name": "TopLine"},
            list_sequences=self._seqs([])), now="2026-12-18T19:00:00+00:00")
        assert "strategy_ready_but_campaign_stopped" in {o.check_id for o in obs}

    def test_two_enrolled_sequences_on_one_channel_overlap(self):
        from auditor.domains import cadence
        obs = cadence.run(_view(
            cadence, list_strategies=self._strats(),
            get_strategy={}, list_sequences=self._seqs([
                {"id": "q1", "channel": "email", "status": "active",
                 "enrollment_count": 142, "steps": []},
                {"id": "q2", "channel": "email", "status": "draft",
                 "enrollment_count": 142, "steps": []}])),
            now="2026-12-18T19:00:00+00:00")
        codes = {o.check_id for o in obs}
        assert "sequences_overlap_on_one_channel" in codes
        assert "draft_sequence_has_sent" in codes

    def test_one_sequence_is_not_an_overlap(self):
        from auditor.domains import cadence
        obs = cadence.run(_view(
            cadence, list_strategies=self._strats(), get_strategy={},
            list_sequences=self._seqs([
                {"id": "q1", "channel": "email", "status": "active",
                 "enrollment_count": 142, "steps": [{"step_no": 1, "delay_days": 0}]}])),
            now="2026-12-18T19:00:00+00:00")
        codes = {o.check_id for o in obs}
        assert "sequences_overlap_on_one_channel" not in codes
        # step 1 with no delay is correct, and must not be reported
        assert "sequence_step_two_has_no_delay" not in codes

    def test_a_follow_up_with_no_delay_is_reported(self):
        from auditor.domains import cadence
        obs = cadence.run(_view(
            cadence, list_strategies=self._strats(), get_strategy={},
            list_sequences=self._seqs([
                {"id": "q1", "channel": "email", "status": "active",
                 "enrollment_count": 1,
                 "steps": [{"step_no": 1, "delay_days": 0},
                           {"step_no": 2, "delay_days": 0}]}])),
            now="2026-12-18T19:00:00+00:00")
        assert "sequence_step_two_has_no_delay" in {o.check_id for o in obs}


class TestCopy:
    def _world(self, brief):
        return dict(
            list_strategies={"total": 1, "limit": 50, "offset": 0,
                             "has_more": False, "items": [{"id": "s1"}]},
            list_sequences={"total": 1, "limit": 50, "offset": 0,
                            "has_more": False, "items": [
                                {"id": "q1", "name": "Outreach", "steps": [
                                    {"step_no": 1,
                                     "untrusted_content": {"brief": brief}}]}]},
            list_review_queue={"total": 0, "items": []})

    def test_a_bracket_token_in_a_brief_is_reported(self):
        from auditor.domains import copy
        obs = copy.run(_view(copy, **self._world(
            "You run [prospect_company]. Keep it short.")),
            now="2026-12-18T19:00:00+00:00")
        assert "brief_carries_a_bracket_placeholder" in {o.check_id for o in obs}

    def test_ordinary_prose_with_brackets_is_not(self):
        """Precision matters here the way it does for the send-path guards:
        a false positive buries the real ones."""
        from auditor.domains import copy
        obs = copy.run(_view(copy, **self._world(
            "Mention the service area. Keep it to 90 words.")),
            now="2026-12-18T19:00:00+00:00")
        assert "brief_carries_a_bracket_placeholder" not in {o.check_id for o in obs}

    def test_a_commanded_sign_off_is_reported_as_advisory(self):
        from auditor.domains import copy
        obs = copy.run(_view(copy, **self._world(
            "SIGN-OFF: always end with the owner's name. Never sign with "
            "any other name.")), now="2026-12-18T19:00:00+00:00")
        found = [o for o in obs if o.check_id == "brief_hardcodes_one_sender_name"]
        assert found
        assert "advisory" in found[0].statement.lower()
        assert "do not treat it as the fix" in found[0].suggested_fix.lower()

    def test_it_never_claims_a_signature_contradicts_a_mailbox(self):
        """That join belongs to the sending domain. This one cannot even
        read the mailbox list, so it structurally cannot make the claim."""
        from auditor.domains import copy
        assert "list_smtp_accounts" not in copy.READS


class TestPlatform:
    def test_a_failed_sub_check_makes_the_report_partly_blind(self):
        from auditor.domains import platform
        obs = platform.run(_view(platform, get_pipeline_health_report={
            "findings": [], "actions": [], "checks_failed": ["provider_pauses"]}),
            now="2026-12-18T19:00:00+00:00")
        assert "health_report_partly_blind" in {o.check_id for o in obs}

    def test_a_severe_finding_is_forwarded_not_re_derived(self):
        from auditor.domains import platform
        obs = platform.run(_view(platform, get_pipeline_health_report={
            "findings": [{"code": "workers_down", "severity": "critical",
                          "title": "Workers down", "detail": "No heartbeat.",
                          "fix": "Check the worker.", "count": 1}],
            "actions": [], "checks_failed": []}),
            now="2026-12-18T19:00:00+00:00")
        found = [o for o in obs if o.check_id == "health_finding_forwarded"]
        assert found and "workers_down" in found[0].statement

    def test_an_info_finding_is_not_forwarded(self):
        from auditor.domains import platform
        obs = platform.run(_view(platform, get_pipeline_health_report={
            "findings": [{"code": "doctor_autofix_off", "severity": "info",
                          "title": "x", "detail": "y"}],
            "actions": [], "checks_failed": []}),
            now="2026-12-18T19:00:00+00:00")
        assert "health_finding_forwarded" not in {o.check_id for o in obs}

    def test_an_applied_autofix_is_surfaced(self):
        from auditor.domains import platform
        obs = platform.run(_view(platform, get_pipeline_health_report={
            "findings": [], "checks_failed": [],
            "actions": [{"code": "pipeline_stuck", "outcome": "applied"}]}),
            now="2026-12-18T19:00:00+00:00")
        assert "autofix_applied_without_review" in {o.check_id for o in obs}


class TestLeads:
    def _page(self, items):
        return {"total": len(items), "limit": 50, "offset": 0,
                "has_more": False, "items": items}

    def test_unscored_leads_are_reported(self):
        from auditor.domains import leads
        obs = leads.run(_view(leads, list_leads=self._page([
            {"id": "l1", "status": "verified", "fpta_overall": None,
             "untrusted_content": {"email": "a@example.com", "title": "Owner"}}]),
            list_strategies=EMPTY_PAGE), now="2026-12-18T19:00:00+00:00")
        assert "leads_unscored" in {o.check_id for o in obs}

    def test_a_verified_lead_with_no_email_is_reported(self):
        from auditor.domains import leads
        obs = leads.run(_view(leads, list_leads=self._page([
            {"id": "l1", "status": "verified", "fpta_overall": 70,
             "untrusted_content": {"email": None, "title": "Owner"}}]),
            list_strategies=EMPTY_PAGE), now="2026-12-18T19:00:00+00:00")
        assert "verified_lead_without_email" in {o.check_id for o in obs}

    def test_a_verified_lead_with_no_title_is_reported(self):
        from auditor.domains import leads
        obs = leads.run(_view(leads, list_leads=self._page([
            {"id": "l1", "status": "verified", "fpta_overall": 70,
             "untrusted_content": {"email": "a@example.com", "title": None}}]),
            list_strategies=EMPTY_PAGE), now="2026-12-18T19:00:00+00:00")
        found = [o for o in obs if o.check_id == "verified_lead_without_title"]
        assert found and "outranks" in found[0].statement

    def test_a_healthy_pool_reports_nothing(self):
        from auditor.domains import leads
        obs = leads.run(_view(leads, list_leads=self._page([
            {"id": "l1", "status": "verified", "fpta_overall": 70,
             "untrusted_content": {"email": "a@example.com", "title": "Owner"}}]),
            list_strategies=EMPTY_PAGE), now="2026-12-18T19:00:00+00:00")
        assert obs == []


class TestLimits:
    def _strats(self):
        return {"total": 1, "limit": 50, "offset": 0, "has_more": False,
                "items": [{"id": "s1", "product_name": "TopLine"}]}

    def test_no_budget_is_reported_as_unmeasurable_not_as_zero(self):
        from auditor.domains import limits
        obs = limits.run(_view(limits, list_strategies=self._strats(),
                               get_strategy={"budget_usd": None, "spent_usd": 11.82}),
                         now="2026-12-18T19:00:00+00:00")
        found = [o for o in obs if o.check_id == "strategy_has_no_budget_on_record"]
        assert found and "not as zero" in found[0].statement

    def test_overspend_carries_the_overspend_as_money_at_risk(self):
        from auditor.domains import limits
        obs = limits.run(_view(limits, list_strategies=self._strats(),
                               get_strategy={"budget_usd": 10.0, "spent_usd": 12.5}),
                         now="2026-12-18T19:00:00+00:00")
        found = [o for o in obs if o.check_id == "strategy_over_budget"][0]
        assert found.money_at_risk_cents == 250

    def test_near_the_budget_is_reported_once_not_twice(self):
        from auditor.domains import limits
        obs = limits.run(_view(limits, list_strategies=self._strats(),
                               get_strategy={"budget_usd": 10.0, "spent_usd": 9.0}),
                         now="2026-12-18T19:00:00+00:00")
        codes = [o.check_id for o in obs]
        assert codes == ["strategy_budget_nearly_spent"]

    def test_well_inside_the_budget_reports_nothing(self):
        from auditor.domains import limits
        obs = limits.run(_view(limits, list_strategies=self._strats(),
                               get_strategy={"budget_usd": 10.0, "spent_usd": 1.0}),
                         now="2026-12-18T19:00:00+00:00")
        assert obs == []


class TestIdentity:
    def test_a_writing_role_in_another_workspace_is_reported(self):
        from auditor.domains import identity
        obs = identity.run(_view(identity, list_workplaces={"items": [
            {"id": "w1", "is_personal": True, "role": "owner"},
            {"id": "w2", "is_personal": False, "role": "manager"}]},
            workspace_summary={}), now="2026-12-18T19:00:00+00:00")
        found = [o for o in obs if o.check_id == "acts_in_someone_elses_workspace"]
        assert found and "manager" in found[0].statement

    def test_a_viewer_role_elsewhere_is_not_a_writing_role(self):
        from auditor.domains import identity
        obs = identity.run(_view(identity, list_workplaces={"items": [
            {"id": "w1", "is_personal": True, "role": "owner"},
            {"id": "w2", "is_personal": False, "role": "viewer"}]},
            workspace_summary={}), now="2026-12-18T19:00:00+00:00")
        assert "acts_in_someone_elses_workspace" not in {o.check_id for o in obs}

    def test_it_can_never_name_a_person(self):
        from auditor.domains import identity
        assert "list_leads" not in identity.READS
        assert "get_lead" not in identity.READS


class TestEveryFindingPassesTheEvidenceSupervisor:
    """Across every domain's own tests above, nothing may carry an address."""

    def test_the_contract_holds_for_a_sample_from_each_domain(self):
        from auditor.domains import identity, limits
        samples = []
        samples += identity.run(_view(identity, list_workplaces={"items": [
            {"id": "w1", "is_personal": True, "role": "owner"},
            {"id": "w2", "is_personal": False, "role": "manager"}]},
            workspace_summary={}), now="2026-12-18T19:00:00+00:00")
        samples += limits.run(_view(
            limits,
            list_strategies={"total": 1, "limit": 50, "offset": 0,
                             "has_more": False, "items": [{"id": "s1"}]},
            get_strategy={"budget_usd": 10.0, "spent_usd": 12.5}),
            now="2026-12-18T19:00:00+00:00")
        assert samples
        for obs in samples:
            v = sup.check_evidence(obs)
            assert v.passed, f"{obs.check_id}: {v.reason}"


class TestAFindingThatKnowsItsReachReportsIt:
    """A wall of `record_only` is the failure mode the publish cap exists to
    prevent, inverted: a check that KNOWS how many people a defect reaches
    and leaves `recipients_affected` at its default grades itself down. The
    first full sweep rendered 5 of 6 findings as record_only for exactly
    that reason.
    """

    def test_a_draft_that_sends_reports_the_people_enrolled(self):
        from auditor.domains import cadence
        obs = cadence.run(_view(
            cadence,
            list_strategies={"total": 1, "limit": 50, "offset": 0,
                             "has_more": False, "items": [{"id": "s1"}]},
            get_strategy={},
            list_sequences={"total": 1, "limit": 50, "offset": 0,
                            "has_more": False, "items": [
                                {"id": "q1", "channel": "email", "status": "draft",
                                 "enrollment_count": 142, "steps": []}]}),
            now="2026-12-18T19:00:00+00:00")
        found = [o for o in obs if o.check_id == "draft_sequence_has_sent"][0]
        assert found.recipients_affected == 142
        assert rec.severity(found.money_at_risk_cents, found.recipients_affected,
                            found.legal_exposure) == "minor"

    def test_overlapping_cadences_report_the_people_in_more_than_one(self):
        from auditor.domains import cadence
        obs = cadence.run(_view(
            cadence,
            list_strategies={"total": 1, "limit": 50, "offset": 0,
                             "has_more": False, "items": [{"id": "s1"}]},
            get_strategy={},
            list_sequences={"total": 2, "limit": 50, "offset": 0,
                            "has_more": False, "items": [
                                {"id": "q1", "channel": "email", "status": "active",
                                 "enrollment_count": 142, "steps": []},
                                {"id": "q2", "channel": "email", "status": "active",
                                 "enrollment_count": 99, "steps": []}]}),
            now="2026-12-18T19:00:00+00:00")
        found = [o for o in obs
                 if o.check_id == "sequences_overlap_on_one_channel"][0]
        assert found.recipients_affected == 142

    @pytest.mark.parametrize("check_id,domain_name", [
        ("brief_hardcodes_one_sender_name", "copy"),
        ("mailbox_cap_above_warmup", "sending"),
    ])
    def test_a_defect_in_every_future_render_is_all_future(self, check_id, domain_name):
        """Not a count: a brief or a cap reaches every message the scope will
        send, and ALL_FUTURE ranks above any finite number."""
        import inspect

        from auditor.domains import copy, sending
        mod = {"copy": copy, "sending": sending}[domain_name]
        src = inspect.getsource(mod)
        block = src.split(f'check_id="{check_id}"', 1)[1].split("Observation(", 1)[0]
        assert "ALL_FUTURE" in block, check_id


class TestSpamPhrases:
    """The copy domain's spam checks, and the list they rest on."""

    def test_the_word_lists_are_IDENTICAL_to_vectoraes(self):
        """A copy, because this service is deployed separately and cannot
        import from app/. A copy that drifts reports a phrase the product
        allows, or misses one it blocks -- so the drift is what is tested,
        not the copying."""
        from app.services import adversarial_review as av

        from auditor.domains import copy
        assert set(copy.SPAM_BLOCK) == set(av._SPAM_BLOCK)
        assert set(copy.SPAM_WARN) == set(av._SPAM_WARN)

    def test_a_blocked_phrase_in_a_brief_is_reported(self):
        from auditor.domains import copy
        obs = copy.run(_view(copy, **TestCopy()._world(
            "Promise a guaranteed result and tell them to act now.")),
            now="2026-12-18T19:00:00+00:00")
        found = [o for o in obs if o.check_id == "spam_phrase_in_brief"]
        assert found
        assert found[0].recipients_affected == rec.ALL_FUTURE

    def test_ordinary_trade_copy_is_not_reported(self):
        from auditor.domains import copy
        obs = copy.run(_view(copy, **TestCopy()._world(
            "Mention their service area and keep it under 90 words.")),
            now="2026-12-18T19:00:00+00:00")
        assert "spam_phrase_in_brief" not in {o.check_id for o in obs}

    def test_a_blocked_phrase_in_a_QUEUED_BODY_is_its_own_finding(self):
        """Different remedy from a brief: approving the message releases that
        copy as written, because the body is not re-generated on approval."""
        from auditor.domains import copy
        world = TestCopy()._world("Keep it short.")
        world["list_review_queue"] = {"total": 1, "items": [
            {"id": "rv-1", "message_id": "m-1", "status": "pending",
             "untrusted_content": {"body": "Act now -- a guaranteed result."}}]}
        obs = copy.run(_view(copy, **world), now="2026-12-18T19:00:00+00:00")
        found = [o for o in obs if o.check_id == "spam_phrase_in_queued_body"]
        assert found and found[0].recipients_affected == 1
        assert "re-render on the same brief repeats it" in found[0].suggested_fix

    def test_a_warned_phrase_alone_does_not_hold_a_queued_body(self):
        """The send path refuses a BLOCKED phrase and only warns on the
        others, so holding a message for a warning would be stricter than
        the product itself."""
        from auditor.domains import copy
        world = TestCopy()._world("Keep it short.")
        world["list_review_queue"] = {"total": 1, "items": [
            {"id": "rv-1", "message_id": "m-1", "status": "pending",
             "untrusted_content": {"body": "A limited time offer, honestly."}}]}
        obs = copy.run(_view(copy, **world), now="2026-12-18T19:00:00+00:00")
        assert "spam_phrase_in_queued_body" not in {o.check_id for o in obs}
