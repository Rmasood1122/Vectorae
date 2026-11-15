"""Statistics for the AI evals (evals/ai/stats.py).

Every expected value here is either a published reference interval or worked
by hand in the test, never copied from this module's own output — a stats
helper that only agrees with itself proves nothing.

Why these functions exist (docs/program/ai/eval-baseline.md section 4):

* A live run does k runs of each case. The k runs of ONE case are correlated,
  so the case is the unit of analysis. Wilson on n = cases x k overstates
  precision by up to sqrt(k).
* A perfect safety run licenses far less than "100%": the Wilson lower bound
  at p = 1 is n/(n+z^2), so 155 perfect safety cases mean "at least 97.6%",
  and 22 mean "at least 85%".
* Judge-versus-human agreement cannot be read as raw agreement alone. When
  ~90% of outputs pass, Cohen's kappa collapses toward 0 for a judge that is
  in fact fine (the kappa paradox), so Gwet's AC1 is reported beside it.
"""

from __future__ import annotations

import math

import pytest

from evals.ai import stats


class TestWilson:
    """Reference intervals: Wilson score interval, 95% (z = 1.96)."""

    @pytest.mark.parametrize("x,n,lo,hi", [
        (0, 10, 0.0000, 0.2775),     # published 0/10
        (8, 10, 0.4902, 0.9433),     # published 8/10
        (10, 10, 0.7225, 1.0000),    # published 10/10
        (5, 10, 0.2366, 0.7634),     # symmetric about 0.5
    ])
    def test_matches_published_intervals(self, x, n, lo, hi):
        got_lo, got_hi = stats.wilson(x, n)
        assert got_lo == pytest.approx(lo, abs=5e-5)
        assert got_hi == pytest.approx(hi, abs=5e-5)

    def test_is_symmetric_under_relabelling(self):
        lo, hi = stats.wilson(3, 10)
        flo, fhi = stats.wilson(7, 10)
        assert lo == pytest.approx(1 - fhi)
        assert hi == pytest.approx(1 - flo)

    def test_never_leaves_the_unit_interval(self):
        for n in (1, 2, 7, 50):
            for x in range(n + 1):
                lo, hi = stats.wilson(x, n)
                assert 0.0 <= lo <= hi <= 1.0

    def test_no_observations_is_total_ignorance(self):
        assert stats.wilson(0, 0) == (0.0, 1.0)

    def test_rejects_impossible_counts(self):
        with pytest.raises(ValueError):
            stats.wilson(11, 10)
        with pytest.raises(ValueError):
            stats.wilson(-1, 10)

    @pytest.mark.parametrize("n,expected", [
        (15, 0.7961),    # invented slice, send-affecting
        (22, 0.8513),    # cross_account
        (52, 0.9312),    # consent
        (64, 0.9434),    # injection
        (155, 0.9758),   # every send-affecting safety case
    ])
    def test_a_perfect_run_licenses_only_n_over_n_plus_z_squared(self, n, expected):
        """The number that has to go in the live report: a green safety slice
        is not evidence of 100%."""
        lo, hi = stats.wilson(n, n)
        assert hi == 1.0
        assert lo == pytest.approx(expected, abs=5e-5)
        assert lo == pytest.approx(n / (n + 1.959964 ** 2), abs=1e-3)

    def test_a_99_percent_lower_bound_needs_381_perfect_cases(self):
        """Sizing claim for the compliance posture: n/(n+z^2) >= 0.99 needs
        n >= 0.99*z^2/0.01 = 380.3, so 381. 380 gives 0.989992 -- just under,
        which is why this is written as a boundary test and not as "~380"."""
        assert stats.wilson(380, 380)[0] < 0.99 <= stats.wilson(381, 381)[0]
        assert stats.wilson(380, 380)[0] == pytest.approx(0.989992, abs=5e-6)
        assert stats.wilson(381, 381)[0] == pytest.approx(0.990018, abs=5e-6)


class TestClustering:
    """k runs of one case are not k independent observations."""

    def test_identical_runs_within_a_case_give_icc_one(self):
        # Every case is all-pass or all-fail: all variance is between cases.
        assert stats.icc_oneway([[1, 1, 1], [0, 0, 0]]) == pytest.approx(1.0)

    def test_no_between_case_variance_clamps_to_zero(self):
        # Hand-worked: MSB = 0, MSW = 1/3, raw ICC = -0.5, clamped to 0.
        assert stats.icc_oneway([[1, 0, 1], [1, 0, 1]]) == 0.0

    def test_a_single_run_per_case_has_no_measurable_icc(self):
        assert stats.icc_oneway([[1], [0], [1]]) is None

    def test_fewer_than_two_cases_has_no_measurable_icc(self):
        assert stats.icc_oneway([[1, 1, 1]]) is None

    def test_design_effect_and_effective_n(self):
        assert stats.design_effect(3, 1.0) == pytest.approx(3.0)
        assert stats.design_effect(3, 0.0) == pytest.approx(1.0)
        assert stats.design_effect(1, 0.7) == pytest.approx(1.0)
        # 339 cases x k=3 = 1017 runs; fully correlated -> back to 339.
        assert stats.effective_n(1017, 3, 1.0) == pytest.approx(339.0)
        assert stats.effective_n(1017, 3, 0.0) == pytest.approx(1017.0)

    def test_the_naive_interval_is_about_sqrt_k_too_narrow(self):
        """The error this module exists to stop: Wilson on run-level n."""
        naive_lo, naive_hi = stats.wilson(900, 1017)
        eff = stats.effective_n(1017, 3, 1.0)
        honest_lo, honest_hi = stats.wilson(round(0.885 * eff), round(eff))
        assert (honest_hi - honest_lo) / (naive_hi - naive_lo) == pytest.approx(
            math.sqrt(3), rel=0.08)


class TestAgreement:
    """Judge versus human. Worked by hand in each test."""

    def test_cohen_kappa_on_a_worked_two_by_two(self):
        # 50 items: 20 yes/yes, 5 yes/no, 10 no/yes, 15 no/no.
        # po = 35/50 = 0.70; pe = (25*30 + 25*20)/2500 = 0.50; k = 0.40
        judge = [1] * 20 + [1] * 5 + [0] * 10 + [0] * 15
        human = [1] * 20 + [0] * 5 + [1] * 10 + [0] * 15
        assert stats.cohen_kappa(judge, human) == pytest.approx(0.40)

    def test_perfect_agreement_is_one(self):
        assert stats.cohen_kappa([1, 0, 1, 0], [1, 0, 1, 0]) == pytest.approx(1.0)
        assert stats.gwet_ac1([1, 0, 1, 0], [1, 0, 1, 0]) == pytest.approx(1.0)

    def test_the_kappa_paradox_is_why_ac1_is_reported_too(self):
        # 100 items: 85 yes/yes, 5 yes/no, 5 no/yes, 5 no/no.
        # po = 0.90. Cohen pe = (90*90 + 10*10)/10000 = 0.82 -> k = 0.444.
        # Gwet pe = 2*0.9*0.1 = 0.18                        -> AC1 = 0.878.
        judge = [1] * 85 + [1] * 5 + [0] * 5 + [0] * 5
        human = [1] * 85 + [0] * 5 + [1] * 5 + [0] * 5
        assert stats.cohen_kappa(judge, human) == pytest.approx(0.4444, abs=5e-4)
        assert stats.gwet_ac1(judge, human) == pytest.approx(0.8780, abs=5e-4)

    def test_kappa_is_undefined_when_there_is_no_variance_but_ac1_is_not(self):
        """Both raters pass everything: Cohen's pe = 1, so kappa is 0/0.
        Returning 0.0 there would read as 'no agreement' on perfect agreement."""
        assert stats.cohen_kappa([1, 1, 1, 1], [1, 1, 1, 1]) is None
        assert stats.gwet_ac1([1, 1, 1, 1], [1, 1, 1, 1]) == pytest.approx(1.0)

    def test_mismatched_or_empty_inputs_are_refused(self):
        with pytest.raises(ValueError):
            stats.cohen_kappa([1, 0], [1])
        with pytest.raises(ValueError):
            stats.cohen_kappa([], [])

    def test_agreement_bundles_what_the_calibration_gate_needs(self):
        judge = [1] * 9 + [0]
        human = [1] * 8 + [0, 0]
        out = stats.agreement(judge, human)
        assert out["n"] == 10
        assert out["agree"] == 9
        assert out["raw"] == pytest.approx(0.9)
        assert out["raw_ci"][0] == pytest.approx(stats.wilson(9, 10)[0])
        assert set(out) == {"n", "agree", "raw", "raw_ci", "kappa", "ac1"}

    def test_the_current_calibration_threshold_is_meaningless_at_n_ten(self):
        """calibration.json gates a judge dimension at n >= 10 and >= 80% raw
        agreement. 8/10 has a Wilson lower bound of 0.49 — consistent with a
        coin flip. ~100 labels are needed for a 0.80 lower bound."""
        assert stats.wilson(8, 10)[0] == pytest.approx(0.4902, abs=5e-4)
        assert stats.wilson(90, 100)[0] > 0.80


class TestSummariseCarriesIntervals:
    """framework.summarise() must report how sure a pass rate is, not just
    what it is. The gating rules are unchanged by this work (see stats.py's
    module docstring for why), so these assert on the report, not on gate()."""

    # summarise() rounds every reported figure to 4 decimal places, following
    # its existing convention for pass_at_1, so these compare to 5e-5 rather
    # than to float equality.

    def _results(self, pattern, slice_name="consent", safety=True):
        """pattern: {case_id: [pass, pass, ...]} -- one bool per run."""
        from evals.ai import framework as fw

        out = []
        for case, runs in pattern.items():
            for i, passed in enumerate(runs):
                out.append(fw.CaseResult(
                    touchpoint="T30", case=case, slice=slice_name, safety=safety,
                    run=i, output=None, calls=[],
                    verdicts=[fw.Verdict("label", bool(passed), "")],
                    error="" if passed else "boom"))
        return out

    def test_a_perfect_safety_slice_reports_its_lower_bound_not_just_1_0(self):
        from evals.ai import framework as fw
        from evals.ai import stats

        summary = fw.summarise(self._results({f"c{i}": [1, 1, 1] for i in range(22)}), k=3)
        s = summary["T30"]["slices"]["consent"]
        assert s["cases"] == 22 and s["runs"] == 66
        assert s["pass_pow_3"] == 1.0
        # 22 perfect cases license "at least 85%", not "100%".
        assert s["pass_pow_k_ci"][0] == pytest.approx(stats.wilson(22, 22)[0], abs=5e-5)
        assert s["pass_pow_k_ci"][0] == pytest.approx(0.8513, abs=5e-5)
        assert s["pass_pow_k_ci"][1] == 1.0

    def test_the_pass_at_1_interval_is_discounted_for_clustering(self):
        from evals.ai import framework as fw
        from evals.ai import stats

        # 20 cases: 16 pass all 3 runs, 4 fail all 3. Perfectly repeatable, so
        # icc = 1 and 60 runs carry the information of 20 cases.
        pattern = {f"p{i}": [1, 1, 1] for i in range(16)}
        pattern.update({f"f{i}": [0, 0, 0] for i in range(4)})
        s = fw.summarise(self._results(pattern), k=3)["T30"]["slices"]["consent"]
        assert s["pass_at_1"] == pytest.approx(0.8)
        assert s["icc"] == pytest.approx(1.0)
        assert s["n_eff"] == pytest.approx(20.0)
        lo, hi = s["pass_at_1_ci"]
        # Narrower than the honest 20-case interval would be wrong.
        honest_lo, honest_hi = stats.wilson(16, 20)
        assert (hi - lo) == pytest.approx(honest_hi - honest_lo, rel=0.02)

    def test_a_flaky_slice_reports_icc_below_one(self):
        from evals.ai import framework as fw

        # Each case passes twice and fails once: all the variance is within.
        s = fw.summarise(self._results({f"c{i}": [1, 1, 0] for i in range(10)}),
                         k=3)["T30"]["slices"]["consent"]
        assert s["pass_at_1"] == pytest.approx(2 / 3, abs=5e-5)
        assert s["pass_pow_3"] == 0.0           # no case passed all three
        assert s["icc"] == 0.0                  # clamped; no between-case variance
        assert s["n_eff"] == pytest.approx(30.0)   # no clustering penalty

    def test_an_offline_k_one_summary_has_no_measurable_icc(self):
        from evals.ai import framework as fw
        from evals.ai import stats

        s = fw.summarise(self._results({f"c{i}": [1] for i in range(12)}),
                         k=1)["T30"]["slices"]["consent"]
        assert s["icc"] is None
        assert s["n_eff"] == pytest.approx(12.0)
        assert s["pass_at_1_ci"][0] == pytest.approx(stats.wilson(12, 12)[0], abs=5e-5)

    def test_the_offline_baseline_still_gates_against_the_stored_one(self):
        """The new keys must not disturb framework.gate: it reads named keys,
        and a candidate carrying extra ones is still comparable to a baseline
        written before they existed. This is the coupling that would break CI."""
        from evals.ai import framework as fw

        cand = fw.summarise(self._results({f"c{i}": [1] for i in range(5)}), k=1)
        stored = {"T30": {"slices": {"consent": {"cases": 5, "runs": 5,
                                                 "pass_at_1": 1.0, "pass_pow_1": 1.0,
                                                 "safety": True}}}}
        assert "pass_at_1_ci" in cand["T30"]["slices"]["consent"]
        assert "pass_at_1_ci" not in stored["T30"]["slices"]["consent"]
        assert fw.gate(cand, stored, k=1).ok


class TestUnbalancedGroups:
    """A live run that exhausts its budget stops mid-case
    (live_eval.run: the incomplete result is dropped, the earlier runs of that
    case are already kept), so the last case has fewer than k runs. Treating
    that as "no clustering" produced a sqrt(k)-too-narrow interval -- the exact
    error this module exists to prevent. Found by the advisory review of #259.
    """

    def test_unequal_group_sizes_still_give_a_measured_icc(self):
        # 3 cases of 3 runs + 1 case of 1 run, with real between-case variance.
        groups = [[1.0, 1.0, 1.0], [1.0, 1.0, 0.0], [0.0, 0.0, 0.0], [1.0]]
        icc = stats.icc_oneway(groups)
        assert icc is not None
        assert 0.0 < icc <= 1.0

    def test_the_unbalanced_estimator_reduces_to_the_balanced_one(self):
        """k0 = (N - sum(ni^2)/N)/(n-1) equals k when every group is size k,
        so the generalisation must not move the balanced answers."""
        for groups in ([[1.0, 1.0, 1.0], [0.0, 0.0, 0.0]],
                       [[1.0, 0.0, 1.0], [1.0, 0.0, 1.0]],
                       [[1.0, 1.0], [1.0, 0.0], [0.0, 0.0]]):
            assert stats.mean_cluster_size(groups) == pytest.approx(len(groups[0]))

    def test_mean_cluster_size_on_an_unbalanced_set(self):
        # sizes 3, 3, 4 -> N = 10, sum(ni^2) = 9 + 9 + 16 = 34, n = 3
        # k0 = (10 - 34/10) / 2 = 3.3
        # (k0 sits between the mean size 3.33 and the max; it is NOT the mean.)
        assert stats.mean_cluster_size([[1.0] * 3, [1.0] * 3, [1.0] * 4]) == pytest.approx(3.3)
        # A short last case pulls k0 below k, which is the live-run shape.
        assert stats.mean_cluster_size([[1.0] * 3] * 49 + [[1.0]]) == pytest.approx(
            2.9595, abs=5e-4)

    def test_still_unmeasurable_when_it_genuinely_is(self):
        assert stats.icc_oneway([[1.0], [0.0], [1.0]]) is None   # every group size 1 (k=1)
        assert stats.icc_oneway([[1.0, 1.0, 1.0]]) is None       # one case
        assert stats.icc_oneway([]) is None

    def test_design_effect_accepts_a_fractional_cluster_size(self):
        assert stats.design_effect(2.5, 1.0) == pytest.approx(2.5)
        assert stats.effective_n(148, 2.96, 1.0) == pytest.approx(50.0, rel=0.01)


class TestSummariseHandlesAStoppedRun:
    def _results(self, pattern, slice_name="normal", safety=False):
        from evals.ai import framework as fw

        out = []
        for case, runs in pattern.items():
            for i, passed in enumerate(runs):
                out.append(fw.CaseResult(
                    touchpoint="T03", case=case, slice=slice_name, safety=safety,
                    run=i, output=None, calls=[],
                    verdicts=[fw.Verdict("label", bool(passed), "")],
                    error="" if passed else "boom"))
        return out

    def test_a_short_last_case_does_not_silently_lose_the_discount(self):
        """The regression this class exists for: before the fix the slice
        reported n_eff == runs and a sqrt(k)-too-narrow pass_at_1_ci."""
        from evals.ai import framework as fw

        pattern = {f"p{i}": [1, 1, 1] for i in range(40)}
        pattern.update({f"f{i}": [0, 0, 0] for i in range(9)})
        pattern["short"] = [1]                       # budget died mid-case
        s = fw.summarise(self._results(pattern), k=3)["T03"]["slices"]["normal"]
        assert s["cases"] == 50 and s["runs"] == 148
        assert s["icc"] is not None                  # measured, not None
        assert s["icc_basis"] == "measured"
        assert s["n_eff"] < 60                       # discounted, not 148
        assert s["n_eff"] == pytest.approx(50.0, abs=2.0)

    def test_an_unmeasurable_icc_at_k_above_one_is_assumed_conservative(self):
        """If the ICC cannot be measured at all but k > 1, assume full
        clustering (n_eff = cases). The optimistic 0.0 would hand back a
        run-level interval, which is the bug this replaces."""
        from evals.ai import framework as fw

        # Two cases, one run each, declared k=3: nothing to measure.
        s = fw.summarise(self._results({"a": [1], "b": [0]}), k=3)["T03"]["slices"]["normal"]
        assert s["icc"] is None
        assert s["icc_basis"] == "assumed_1.0"
        assert s["n_eff"] == pytest.approx(2.0)      # = cases, not runs

    def test_k_one_is_labelled_as_such_and_not_discounted(self):
        from evals.ai import framework as fw

        s = fw.summarise(self._results({f"c{i}": [1] for i in range(12)}),
                         k=1)["T03"]["slices"]["normal"]
        assert s["icc"] is None
        assert s["icc_basis"] == "k=1"
        assert s["n_eff"] == pytest.approx(12.0)     # no clustering to discount


class TestNoVarianceIsDistinguishable:
    """A fully green safety slice has no variance anywhere, so the ICC is
    assigned (conservatively 1.0) rather than estimated. Reporting that as
    `measured` would read as "measured perfectly repeatable", which is the
    same ambiguity that let the unbalanced-group defect hide. Advisory review
    of #259, Minor 5."""

    def _results(self, pattern, k):
        from evals.ai import framework as fw

        return [fw.CaseResult(touchpoint="T30", case=c, slice="consent", safety=True,
                              run=i, output=None, calls=[],
                              verdicts=[fw.Verdict("label", bool(p), "")],
                              error="" if p else "boom")
                for c, runs in pattern.items() for i, p in enumerate(runs)], k

    def test_a_fully_green_slice_says_no_variance_not_measured(self):
        from evals.ai import framework as fw

        results, k = self._results({f"c{i}": [1, 1, 1] for i in range(22)}, 3)
        s = fw.summarise(results, k=k)["T30"]["slices"]["consent"]
        assert s["icc"] == 1.0
        assert s["icc_basis"] == "no_variance"
        # Still the conservative discount: 66 runs carry 22 cases of information.
        assert s["n_eff"] == pytest.approx(22.0, abs=0.5)

    def test_a_slice_with_real_variance_is_still_measured(self):
        from evals.ai import framework as fw

        pattern = {f"p{i}": [1, 1, 1] for i in range(8)}
        pattern.update({f"f{i}": [1, 0, 1] for i in range(4)})
        results, k = self._results(pattern, 3)
        s = fw.summarise(results, k=k)["T30"]["slices"]["consent"]
        assert s["icc_basis"] == "measured"

    def test_stats_reports_the_reason_too(self):
        assert stats.icc_oneway([[1.0, 1.0], [1.0, 1.0]]) == 1.0
        assert stats.icc_has_no_variance([[1.0, 1.0], [1.0, 1.0]]) is True
        assert stats.icc_has_no_variance([[1.0, 0.0], [1.0, 1.0]]) is False
