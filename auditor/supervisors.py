"""Three supervisors over the domain agents.

1. liveness   -- did every agent actually run, and which crashed;
2. evidence   -- is every claim backed by something OBSERVED, never a doc;
3. the gate   -- pass the sweep, or send named work back to be redone.

Supervisor 2 carries the owner's rule: verified from real code and real
sources, not believed from docs. A doc is a rollup of what somebody believed
when they wrote it, and this repository's own docs carry sections it marks
as known-stale, so a doc may CORROBORATE a claim and may never be its only
support.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from auditor.record import Observation

#: Evidence kinds that are an OBSERVATION of the running system.
LIVE_KINDS = frozenset({"api", "screen", "count", "code"})

#: Anything shaped like an email address must not reach a finding (R-S5).
_ADDRESS = re.compile(r"[^\s@]+@[^\s@]+\.[A-Za-z]{2,}")


@dataclass
class Verdict:
    passed: bool
    reason: str = ""
    redo: list[str] = field(default_factory=list)


def check_liveness(*, expected: set[str], ran: set[str],
                   errored: dict[str, str]) -> Verdict:
    """An agent that did not run has NOT found nothing."""
    silent = sorted(expected - ran - set(errored))
    if silent:
        return Verdict(False, f"agents did not run: {', '.join(silent)}",
                       redo=silent)
    if errored:
        named = ", ".join(f"{k} ({v})" for k, v in sorted(errored.items()))
        return Verdict(False, f"agents errored: {named}", redo=sorted(errored))
    return Verdict(True)


def check_evidence(obs: Observation) -> Verdict:
    """Every claim must rest on something observed, and carry no PII."""
    if not obs.evidence:
        return Verdict(False, "no evidence: a statement with nothing behind it "
                              "is a belief", redo=[obs.check_id])
    if not any(e.kind in LIVE_KINDS for e in obs.evidence):
        return Verdict(False, "every handle is a doc; a doc may corroborate a "
                              "claim and may never be its only support",
                       redo=[obs.check_id])
    for e in obs.evidence:
        if e.kind == "count" and not e.observed_value:
            return Verdict(False, f"count handle {e.ref!r} carries no measured "
                                  f"value", redo=[obs.check_id])
        for text in (e.ref, e.observed_value or ""):
            if _ADDRESS.search(text):
                return Verdict(False, "evidence carries something shaped like a "
                                      "recipient address (R-S5)",
                               redo=[obs.check_id])
    return Verdict(True)


def review(observations: list[Observation], *, expected: set[str],
           ran: set[str], errored: dict[str, str]) -> Verdict:
    """Pass the sweep, or send named work back.

    A dead agent blocks the WHOLE sweep, not only its own findings: a silent
    check makes self-resolution unsound for every finding it owns, and a
    report that quietly omits a domain reads as a clean bill of health.
    """
    live = check_liveness(expected=expected, ran=ran, errored=errored)
    if not live.passed:
        return live
    redo: list[str] = []
    reasons: list[str] = []
    for obs in observations:
        v = check_evidence(obs)
        if not v.passed:
            redo.extend(v.redo)
            reasons.append(f"{obs.check_id}: {v.reason}")
    if redo:
        return Verdict(False, "; ".join(reasons), redo=sorted(set(redo)))
    return Verdict(True)
