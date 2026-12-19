"""The three supervisors: did every agent run, is every claim real, pass or redo.

"Does not believe docs, no lie, everything real." So a claim whose only
evidence is a doc is REJECTED and sent back, and an agent that did not run
is not silently treated as having found nothing.
"""
from __future__ import annotations

from auditor import record as r
from auditor import supervisors as sup


def _obs(check_id="c1", evidence=None, **kw):
    return r.Observation(check_id=check_id, domain="sending",
                         subject=r.Subject("account", "a", "k"),
                         statement="7 of 9 mailboxes have no display name.",
                         evidence=evidence if evidence is not None
                         else [r.Evidence("api", "GET /smtp-accounts -> [].display_name",
                                          observed_value="null")],
                         **kw)


class TestLivenessSupervisor:
    def test_every_agent_accounted_for(self):
        v = sup.check_liveness(expected={"c1", "c2"}, ran={"c1", "c2"}, errored={})
        assert v.passed

    def test_a_silent_agent_is_a_failure_not_a_clean_bill(self):
        v = sup.check_liveness(expected={"c1", "c2"}, ran={"c1"}, errored={})
        assert not v.passed and "c2" in v.reason

    def test_a_crashed_agent_is_named_with_its_error(self):
        v = sup.check_liveness(expected={"c1"}, ran=set(),
                               errored={"c1": "connection reset"})
        assert not v.passed and "connection reset" in v.reason


class TestEvidenceSupervisor:
    def test_a_claim_backed_by_live_data_passes(self):
        assert sup.check_evidence(_obs()).passed

    def test_a_claim_with_no_evidence_is_rejected(self):
        v = sup.check_evidence(_obs(evidence=[]))
        assert not v.passed and "no evidence" in v.reason.lower()

    def test_a_claim_backed_ONLY_by_a_doc_is_rejected(self):
        """The owner's rule: verified from real code and real sources, never
        believed from docs. STATUS.md and the gap register are a rollup of
        what someone BELIEVED, and this repo's own docs carry known-stale
        sections."""
        v = sup.check_evidence(_obs(evidence=[
            r.Evidence("doc", "STATUS.md:120"),
            r.Evidence("doc", "docs/features/doctor.md:41"),
        ]))
        assert not v.passed and "doc" in v.reason.lower()

    def test_a_doc_beside_live_data_is_fine(self):
        assert sup.check_evidence(_obs(evidence=[
            r.Evidence("doc", "STATUS.md:120"),
            r.Evidence("api", "GET /smtp-accounts -> [].display_name", "null"),
        ])).passed

    def test_evidence_carrying_a_recipient_address_is_rejected(self):
        """R-S5. ARCHITECTURE records that log redaction covers addresses but
        NOT names, phones or bodies, so this refuses them itself rather than
        leaning on redaction."""
        v = sup.check_evidence(_obs(evidence=[
            r.Evidence("count", "replies", observed_value="bryan@acme-example.com")]))
        assert not v.passed and "r-s5" in v.reason.lower()

    def test_a_count_with_no_observed_value_is_rejected(self):
        v = sup.check_evidence(_obs(evidence=[r.Evidence("count", "replies")]))
        assert not v.passed


class TestTheVerdictGate:
    def test_all_three_passing_lets_the_sweep_publish(self):
        verdict = sup.review([_obs()], expected={"c1"}, ran={"c1"}, errored={})
        assert verdict.passed and verdict.redo == []

    def test_one_failure_sends_the_work_back_naming_what_to_redo(self):
        verdict = sup.review([_obs(evidence=[])], expected={"c1"},
                             ran={"c1"}, errored={})
        assert not verdict.passed
        assert verdict.redo == ["c1"]

    def test_a_dead_agent_blocks_the_whole_sweep(self):
        """Not just its own findings: a silent check makes self-resolution
        unsound for every finding it owns."""
        verdict = sup.review([_obs()], expected={"c1", "c2"}, ran={"c1"},
                             errored={})
        assert not verdict.passed
