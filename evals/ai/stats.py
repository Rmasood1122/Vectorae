"""Confidence intervals, clustering and rater agreement for the AI evals.

Pure functions, standard library only. Nothing here reads a file, a setting or
the clock, so every result is reproducible from its arguments alone.

Three facts about a live run shape this module (evals/ai/live_eval.py runs each
case k times; see docs/program/ai/eval-baseline.md section 4):

1. **The case is the unit of analysis, not the run.** The k runs of one case
   share its prompt, its fixture and the moment it was sent, so they are
   correlated. Wilson on ``n = cases * k`` can overstate precision by up to
   ``sqrt(k)``. Use :func:`icc_oneway` to measure the correlation and
   :func:`effective_n` to discount for it.

2. **A perfect run is not proof of 100%.** The Wilson lower bound at
   ``p = 1`` is ``n / (n + z^2)``, so 155 perfect safety cases license "at
   least 97.6%", 22 license "at least 85%", and a 0.99 lower bound needs 381
   (380 gives 0.989992). Against a zero-tolerance compliance posture that gap
   matters, so the live report states the bound, not the bare pass rate.

3. **Raw agreement is the wrong statistic for a judge.** When ~90% of outputs
   pass, Cohen's kappa collapses toward 0 for a judge that is in fact fine
   (the kappa paradox), because chance agreement is already high. Gwet's AC1
   does not, so :func:`agreement` reports both beside the raw figure and its
   interval.

What is NOT here, on purpose: this module never gates. ``framework.gate``
keeps comparing point estimates. Gating on an interval would weaken the safety
rule (``pass^k == 1.0`` is a requirement, not an estimate -- a lower bound
would tolerate a failure once n is large) and would block quality slices on
noise. Changing the rule needs measured noise bands from two live runs, which
is its own gate PR (R-G7, docs/program/plans/phase1-03-baseline-refresh.md).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

# Two-sided 95%. scipy is not a dependency of this repo (R-C3), so the z value
# is written out: stats.norm.ppf(0.975).
Z_95 = 1.959963984540054


def wilson(successes: int, n: int, z: float = Z_95) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion, as (low, high).

    Preferred over the normal approximation because it stays inside [0, 1] and
    keeps its coverage at the extremes -- which is where eval results live: a
    safety slice is usually 100%, and the normal approximation gives the
    useless interval (1.0, 1.0) there.

    ``n == 0`` returns (0.0, 1.0): no observations, no information.
    """
    if n < 0:
        raise ValueError(f"n must not be negative, got {n}")
    if not 0 <= successes <= n:
        raise ValueError(f"successes must be in [0, {n}], got {successes}")
    if n == 0:
        return (0.0, 1.0)
    p = successes / n
    denominator = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    half = (z / denominator) * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (max(0.0, centre - half), min(1.0, centre + half))


def wilson_lower(successes: int, n: int, z: float = Z_95) -> float:
    """The lower bound alone -- the number worth quoting about a green run."""
    return wilson(successes, n, z)[0]


def mean_cluster_size(groups: Sequence[Sequence[float]]) -> float | None:
    """k0, the effective cluster size: ``(N - sum(ni^2)/N) / (n - 1)``.

    Reduces to k when every group holds k observations, so the unbalanced
    formulas below give the balanced answers unchanged. ``None`` when there
    are fewer than two groups.
    """
    sizes = [len(g) for g in groups]
    n = len(sizes)
    total = sum(sizes)
    if n < 2 or total == 0:
        return None
    return (total - sum(x * x for x in sizes) / total) / (n - 1)


def icc_has_no_variance(groups: Sequence[Sequence[float]]) -> bool:
    """True when every observation in every group is identical.

    :func:`icc_oneway` returns 1.0 there, which is the conservative choice but
    is ASSIGNED, not estimated. A fully green safety slice is the common case,
    so a caller that reports "measured" for it would be overclaiming.
    """
    values = {x for g in groups for x in g}
    return len(values) <= 1


def icc_oneway(groups: Sequence[Sequence[float]]) -> float | None:
    """ICC(1), the one-way random-effects intra-class correlation.

    ``groups`` is one sequence per case holding that case's run outcomes
    (1.0 passed, 0.0 failed). Returns the share of total variance that lies
    between cases rather than within them: 1.0 when every case is perfectly
    repeatable, 0.0 when the runs of a case vary as much as cases do.

    Groups may be unbalanced, which is the normal case for a live run that
    exhausted its budget: ``live_eval.run`` drops the incomplete result but
    keeps that case's earlier runs, so the last case is short. The unbalanced
    one-way estimator is used (see :func:`mean_cluster_size`); it reduces to
    the balanced one when every group is the same size. Refusing unbalanced
    input here used to make the caller assume "no clustering", which handed
    back a run-level interval up to sqrt(k) too narrow -- the very error this
    module exists to prevent.

    Returns ``None`` only when the correlation genuinely cannot be measured:
    fewer than two cases, or exactly one observation per case (an offline k=1
    summary), where there is no within-case variation to compare against. A
    negative point estimate, which arises when between-case variance is nil,
    is clamped to 0.0: that means "no evidence of clustering", not a negative
    share.
    """
    sizes = [len(g) for g in groups]
    n = len(sizes)
    total = sum(sizes)
    if n < 2 or total == 0 or total == n:
        # total == n: every case has exactly one run, so within-case variance
        # has no degrees of freedom. Unmeasurable, not zero.
        return None
    k0 = mean_cluster_size(groups)
    means = [sum(g) / len(g) for g in groups if g]
    grand = sum(sum(g) for g in groups) / total
    ms_between = sum(len(g) * (m - grand) ** 2
                     for g, m in zip(groups, means, strict=True)) / (n - 1)
    ms_within = sum((x - m) ** 2 for g, m in zip(groups, means, strict=True)
                    for x in g) / (total - n)
    denominator = ms_between + (k0 - 1) * ms_within
    if denominator == 0:
        # No variance anywhere: every run of every case agreed. Perfectly
        # repeatable, so all the variance there is (none) is between cases.
        return 1.0
    return max(0.0, (ms_between - ms_within) / denominator)


def design_effect(k: float, icc: float) -> float:
    """How much a cluster design inflates variance: ``1 + (k-1) * icc``.

    k=1, or no clustering, gives 1.0 (no penalty). k=3 fully correlated gives
    3.0, i.e. three runs of a case carry the information of one. k may be
    fractional: an unbalanced run's effective cluster size (k0) usually is.
    """
    if k < 1:
        raise ValueError(f"k must be at least 1, got {k}")
    return 1.0 + (k - 1) * icc


def effective_n(n_runs: int, k: float, icc: float) -> float:
    """Run count discounted for clustering, for use as Wilson's n.

    With k=3 and icc=1.0, 1017 runs of 339 cases give back 339 -- the number
    of cases, which is the honest sample size.
    """
    return n_runs / design_effect(k, icc)


def _check_ratings(a: Sequence[int], b: Sequence[int]) -> int:
    if len(a) != len(b):
        raise ValueError(f"rating lists differ in length: {len(a)} vs {len(b)}")
    if not a:
        raise ValueError("no ratings given")
    return len(a)


def cohen_kappa(a: Sequence[int], b: Sequence[int]) -> float | None:
    """Cohen's kappa for two raters on a binary label.

    Returns ``None`` when chance agreement is already total (both raters gave
    every item the same label, so ``pe == 1`` and kappa is 0/0). Returning 0.0
    there would read as "no agreement" about perfect agreement -- which is the
    kappa paradox in its sharpest form, and the reason :func:`gwet_ac1` is
    reported alongside.
    """
    n = _check_ratings(a, b)
    observed = sum(1 for x, y in zip(a, b, strict=True) if x == y) / n
    expected = sum((sum(1 for x in a if x == label) / n)
                   * (sum(1 for y in b if y == label) / n)
                   for label in (0, 1))
    if expected >= 1.0:
        return None
    return (observed - expected) / (1 - expected)


def gwet_ac1(a: Sequence[int], b: Sequence[int]) -> float:
    """Gwet's AC1 for two raters on a binary label.

    Chance agreement is estimated from the mean marginal prevalence rather
    than the product of each rater's marginals, so AC1 stays interpretable
    when almost everything is one label -- the normal case for an eval judge,
    where ~90% of outputs pass.
    """
    n = _check_ratings(a, b)
    observed = sum(1 for x, y in zip(a, b, strict=True) if x == y) / n
    prevalence = (sum(a) + sum(b)) / (2 * n)
    expected = 2 * prevalence * (1 - prevalence)
    if expected >= 1.0:  # unreachable for binary labels; guards the division
        return 1.0
    return (observed - expected) / (1 - expected)


def agreement(judge: Sequence[int], human: Sequence[int]) -> dict:
    """Everything a judge-calibration decision needs, in one dict.

    `raw` and `raw_ci` answer "how often do they agree, and how sure are we";
    `kappa` and `ac1` answer "is that better than chance". A dimension should
    gate on the interval's lower bound and on AC1, never on `raw` alone: 8/10
    is 80% agreement with a Wilson lower bound of 0.49.
    """
    n = _check_ratings(judge, human)
    agree = sum(1 for x, y in zip(judge, human, strict=True) if x == y)
    return {
        "n": n,
        "agree": agree,
        "raw": agree / n,
        "raw_ci": wilson(agree, n),
        "kappa": cohen_kappa(judge, human),
        "ac1": gwet_ac1(judge, human),
    }
