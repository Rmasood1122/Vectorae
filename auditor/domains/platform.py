"""Domain 4 of 7 -- platform: which parts of the system stopped running.

This one deliberately does almost nothing of its own. Vectorae already
ships a read-only health report with 26 finding codes, composed server-side
from the services that own each question (`get_pipeline_health_report`).
Re-deriving any of it here would produce a second Doctor disagreeing with
the first about the same strategy.

So this domain FORWARDS those findings and adds the one thing the report
cannot say about itself: that it is partly blind. `checks_failed` is the
most important field in the whole sweep -- a report with a failed sub-check
must not be read as complete.
"""
from __future__ import annotations

from auditor.collect import View
from auditor.record import Evidence, Observation, Subject

READS = frozenset({"get_pipeline_health_report"})
DOMAIN = "platform"
CHECKS = frozenset({
    "health_report_partly_blind",
    "health_finding_forwarded",
    "autofix_applied_without_review",
})

#: The report's own severities, mapped to what this domain declares. A
#: forwarded finding keeps the reporter's wording; the sweep decides the
#: label from the measured values, as for any other check.
_SEVERE = ("critical", "warning")


def _subject(key: str) -> Subject:
    return Subject("account", "self", key)


def run(view: View, *, now: str) -> list[Observation]:
    out: list[Observation] = []
    report = view.call("get_pipeline_health_report")

    failed = report.get("checks_failed") or []
    if failed:
        out.append(Observation(
            check_id="health_report_partly_blind", domain=DOMAIN,
            subject=_subject("health_report"),
            statement=(
                f"{len(failed)} sub-check(s) of the in-product health report "
                f"did not run ({', '.join(map(str, failed))}), so the rest of "
                f"that report must not be read as complete."),
            evidence=[Evidence("api", "GET /doctor -> checks_failed",
                               observed_value=str(len(failed)))],
            suggested_fix=("Find why those sub-checks failed before trusting a "
                           "clean report.")))

    for finding in report.get("findings") or []:
        if finding.get("severity") not in _SEVERE:
            continue
        code = finding.get("code") or "unknown"
        out.append(Observation(
            check_id="health_finding_forwarded", domain=DOMAIN,
            subject=_subject(f"health:{code}:{finding.get('strategy_id') or '-'}"),
            statement=(
                f"[{code}] {finding.get('title') or ''} "
                f"{finding.get('detail') or ''}").strip(),
            evidence=[Evidence("api", f"GET /doctor -> findings[code={code}]",
                               observed_value=str(finding.get("count") or 1)),
                      Evidence("screen", str(finding.get("link") or "/doctor"))],
            suggested_fix=str(finding.get("fix") or "")))

    applied = [a for a in (report.get("actions") or [])
               if a.get("outcome") == "applied"]
    if applied:
        out.append(Observation(
            check_id="autofix_applied_without_review", domain=DOMAIN,
            subject=_subject("autofix"),
            statement=(
                f"The in-product Doctor applied {len(applied)} automatic "
                f"repair(s). Its autofix setting defaults ON and it restarts "
                f"research pipelines and marks stuck pipelines failed, so a "
                f"state change here had no human in front of it."),
            evidence=[Evidence("api", "GET /doctor -> actions[outcome=applied]",
                               observed_value=str(len(applied)))],
            suggested_fix=("Decide whether automatic repair should stay on; "
                           "this service never applies anything itself.")))
    return out
