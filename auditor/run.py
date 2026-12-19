"""One sweep: seven blind agents, three supervisors, one report.

The order matters. Agents run first and may fail; the supervisors then
decide whether the sweep is trustworthy at all; only a sweep that passes
publishes, and only a sweep whose agents all RAN may close a finding.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from auditor import supervisors as sup
from auditor.collect import Collector, view_for
from auditor.record import Observation
from auditor.sweep import Finding, Store


@dataclass
class Report:
    store: Store
    verdict: sup.Verdict
    published: list[Finding]
    errored: dict[str, str]
    views_used: dict[str, list[str]] = field(default_factory=dict)


def sweep(source: Collector, *, domains: list, now: str,
          store: Store | None = None) -> Report:
    store = store if store is not None else Store()
    observations: list[Observation] = []
    ran: set[str] = set()
    ran_checks: set[str] = set()
    errored: dict[str, str] = {}
    views_used: dict[str, list[str]] = {}
    expected = {d.DOMAIN for d in domains}

    for domain in domains:
        view = view_for(source, reads=domain.READS)
        try:
            found = domain.run(view, now=now)
        except Exception as exc:                      # noqa: BLE001
            # A crashed agent is NAMED, never silently treated as clean.
            errored[domain.DOMAIN] = f"{type(exc).__name__}: {exc}"
            continue
        ran.add(domain.DOMAIN)
        ran_checks |= domain.CHECKS
        for obs in found:
            if obs.check_id not in domain.CHECKS:
                errored[domain.DOMAIN] = (
                    f"emitted undeclared check {obs.check_id!r}; a check absent "
                    f"from CHECKS can never resolve itself")
        observations.extend(found)
        views_used[domain.DOMAIN] = sorted(view.calls)

    verdict = sup.review(observations, expected=expected, ran=ran, errored=errored)
    if not verdict.passed:
        # Record nothing and close nothing: an untrustworthy sweep must not
        # move a finding in either direction.
        return Report(store=store, verdict=verdict, published=[], errored=errored,
                      views_used=views_used)

    store.record_many(observations, ran=ran_checks, errored={})
    return Report(store=store, verdict=verdict, published=store.publish(),
                  errored=errored, views_used=views_used)


def render(report: Report) -> str:
    """The operator's report. Codes and counts; never an address or a body."""
    if not report.verdict.passed:
        return (f"SWEEP NOT TRUSTED: {report.verdict.reason}\n"
                f"Nothing was published and no finding was closed.\n")
    lines = [f"{len(report.published)} finding(s) published, "
             f"{len(report.store.all_open())} open."]
    for found in report.published:
        obs = found.observation
        lines.append(f"\n[{found.severity}] {obs.check_id}")
        lines.append(f"  {obs.statement}")
        if obs.suggested_fix:
            lines.append(f"  fix: {obs.suggested_fix}")
        for ev in obs.evidence:
            lines.append(f"  {ev.kind}: {ev.ref}"
                         + (f" = {ev.observed_value}" if ev.observed_value else ""))
        if obs.escalation:
            lines.append(f"  ASKS: {obs.escalation.question}")
            for opt in obs.escalation.options:
                lines.append(f"    - {opt.label} ({opt.who}) -> {opt.effect}")
    return "\n".join(lines) + "\n"
