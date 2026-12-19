"""One pass of the Fixer over the findings a trusted sweep published.

Four things a loop like this gets wrong, each pinned by a test:

* it re-attempts the same finding for ever, so one unfixable defect becomes
  an infinite spend. Every attempt is recorded, and a finding attempted
  before is skipped until a person clears it;
* it keeps going after the Doctor's sweep was NOT trusted, acting on
  findings nobody can stand behind;
* it forgets what it tried when the process restarts, so a restart
  re-attempts everything. The record is in the database;
* it makes an unbounded number of writes in one pass.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import delete, insert, select
from sqlalchemy.engine import Engine

from auditor.collect import Collector
from auditor.persist import auditor_fix_attempts
from auditor.run import Report
from fixer import dispatch as dp
from fixer.authorize import NoAuthorizations
from fixer.hands import Hands, NoHands

#: Small on purpose. A Fixer that can make a hundred changes in one pass is
#: a Fixer whose first bad decision is made a hundred times.
MAX_WRITES_PER_PASS = 10

ALREADY_ATTEMPTED = "already_attempted"


@dataclass
class Result:
    outcomes: list[dp.Outcome] = field(default_factory=list)
    skipped_reason: str | None = None
    stopped_at_cap: bool = False


def _attempted(engine: Engine, fingerprint: str) -> bool:
    with engine.begin() as conn:
        return conn.execute(select(auditor_fix_attempts.c.id).where(
            auditor_fix_attempts.c.fingerprint == fingerprint)).first() is not None


def _record(engine: Engine, sweep_no: int, outcome: dp.Outcome) -> None:
    with engine.begin() as conn:
        conn.execute(insert(auditor_fix_attempts).values(
            fingerprint=outcome.finding, fix_id=outcome.fix_id,
            sweep_no=sweep_no, result=outcome.result, detail=outcome.detail))


def clear_attempts(engine: Engine, fingerprint: str) -> None:
    """A person decides a finding may be attempted again."""
    with engine.begin() as conn:
        conn.execute(delete(auditor_fix_attempts).where(
            auditor_fix_attempts.c.fingerprint == fingerprint))


def run(report: Report, *, source: Collector, domains: list, now: str,
        engine: Engine, hands: Hands | None = None, authorizations=None,
        context: dict | None = None,
        max_writes: int = MAX_WRITES_PER_PASS) -> Result:
    """Walk the published findings once."""
    if not report.verdict.passed:
        return Result(skipped_reason="sweep_not_trusted")

    hands = hands if hands is not None else NoHands()
    authorizations = authorizations or NoAuthorizations()
    by_check = {}
    for domain in domains:
        for check in domain.CHECKS:
            by_check[check] = domain

    result = Result()
    writes_before = len(hands.performed)
    for finding in report.published:
        remaining = max_writes - (len(hands.performed) - writes_before)
        if remaining <= 0:
            result.stopped_at_cap = True
            break

        if _attempted(engine, finding.fingerprint):
            result.outcomes.append(dp.Outcome(
                finding.fingerprint, None, ALREADY_ATTEMPTED,
                "a fix was attempted for this finding before; it is left for a "
                "person until someone clears the attempt"))
            continue

        domain = by_check.get(finding.observation.check_id)
        if domain is None:
            continue
        outcome = dp.repair(finding, source=source, domain=domain, now=now,
                            hands=hands, authorizations=authorizations,
                            context=context, max_steps=remaining)
        if outcome.result == dp.REFUSED and "remain in this pass" in outcome.detail:
            result.stopped_at_cap = True
        result.outcomes.append(outcome)
        _record(engine, report.store.sweep_no, outcome)
    return result
