"""The Fixer loop: find the fix, authorize, apply, VERIFY independently, report.

The verifier is the whole design. "The agent says it fixed it" is not
evidence of anything: a fix is confirmed only when the original check is
re-run against a FRESH read of the world and the finding's fingerprint is
absent. Three outcomes matter and only one is success:

* the finding is gone          -> fixed
* the finding is still there   -> NOT fixed; the change is reversed
* the check could not run      -> NOT fixed, and NOT reversed blindly --
                                  an unverifiable change is reported for a
                                  person, because reversing on a failed read
                                  can undo something that did work.

An auto fix that cannot be verified is therefore not an auto fix twice: it
is applied once, found unverifiable, and escalated.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from auditor.collect import Collector, view_for
from auditor.sweep import Finding, fingerprint
from fixer.catalogue import AUTO, ESCALATE_ONLY, NEEDS_AUTHORIZATION, Plan, for_check
from fixer.hands import Hands, NoHands

FIXED = "fixed"
NOT_FIXED = "not_fixed"
UNVERIFIABLE = "unverifiable"
ESCALATED = "escalated"
REFUSED = "refused"
NO_FIX = "no_fix_in_catalogue"
#: The plan came back empty: the defect is no longer there to repair, so
#: there was nothing to change. NEVER reported as FIXED -- the Fixer did
#: nothing, and a record that cannot tell those apart credits it with a
#: repair a person made by hand.
NOTHING_TO_DO = "nothing_to_do"


@dataclass
class Outcome:
    finding: str                 # fingerprint
    fix_id: str | None
    result: str
    detail: str
    applied: list[str] = field(default_factory=list)
    reversed_steps: list[str] = field(default_factory=list)


@dataclass
class Authorizations:
    """In-memory grants, for the suite. The durable one is
    ``fixer.authorize.SqlAuthorizations``; both take (fix_id, fingerprint).

    The pair, not the fix alone (R-G2, M-62 -- the changed requirement): a
    blanket per-fix grant authorizes pausing EVERY cadence the Doctor ever
    reports, which is the standing-permission mistake this product already
    shipped once by accident.
    """

    granted: frozenset[tuple[str, str]] = frozenset()
    spent: set[tuple[str, str]] = field(default_factory=set)

    def allows(self, fix_id: str, fingerprint: str) -> bool:
        pair = (fix_id, fingerprint)
        return pair in self.granted and pair not in self.spent

    def consume(self, fix_id: str, fingerprint: str) -> bool:
        if not self.allows(fix_id, fingerprint):
            return False
        self.spent.add((fix_id, fingerprint))
        return True


def _reverify(finding: Finding, source: Collector, domain, *, now: str) -> str:
    """Re-run the ORIGINAL check against a fresh read. Never ask the fixer."""
    view = view_for(source, reads=domain.READS)
    try:
        observations = domain.run(view, now=now)
    except Exception as exc:                            # noqa: BLE001
        return f"unverifiable: the check could not run ({type(exc).__name__}: {exc})"
    present = {fingerprint(o) for o in observations}
    return "gone" if finding.fingerprint not in present else "still_there"


def repair(finding: Finding, *, source: Collector, domain, now: str,
           hands: Hands | None = None,
           authorizations: Authorizations | None = None,
           context: dict | None = None,
           max_steps: int | None = None) -> Outcome:
    """One finding, one decision. Nothing is attempted twice."""
    hands = hands if hands is not None else NoHands()
    authorizations = authorizations or Authorizations()
    fp = finding.fingerprint
    check = finding.observation.check_id

    fix = for_check(check)
    if fix is None:
        return Outcome(fp, None, NO_FIX,
                       f"no fix is registered for {check}; it is reported for a "
                       f"person as it stands")

    if fix.disposition == ESCALATE_ONLY:
        return Outcome(fp, fix.fix_id, ESCALATED, fix.why)

    if fix.disposition == NEEDS_AUTHORIZATION:
        if not authorizations.allows(fix.fix_id, fp):
            return Outcome(fp, fix.fix_id, ESCALATED,
                           f"{fix.why}; no authorization is on record for "
                           f"{fix.fix_id} on this finding")
        # Checked here, SPENT below -- after the plan is built and found to
        # hold at least one step, and still before the first write. Spending
        # it here burned a single-use grant on a finding somebody had already
        # fixed by hand, and the person then had to grant again for an action
        # that was never needed. The original reason for spending early
        # stands and is preserved: a crash during the APPLY must not hand the
        # Fixer a free second attempt.

    ctx = dict(context or {})
    ctx.setdefault("fix_id", fix.fix_id)
    # A plan is built from a FRESH read, through the SAME blind boundary the
    # Doctor's agent for this domain reads through -- so repairing a finding
    # cannot widen what any agent can see. Supplied here rather than by the
    # caller because `loop.run` passes one context to every fix, and a plan
    # needs facts about its own finding: the first version read keys nothing
    # supplied and refused with a KeyError every time.
    ctx.setdefault("view", view_for(source, reads=domain.READS))
    ctx.setdefault("now", now)
    ctx.setdefault("finding", finding)
    try:
        plan: Plan = fix.plan(ctx)
    except Exception as exc:                            # noqa: BLE001
        # A plan that cannot be BUILT must be an outcome, not an exception.
        # The first version let this propagate, so a fix called without the
        # context it needs crashed the Fixer mid-sweep instead of reporting
        # -- and a crashed Fixer leaves the other findings unattempted.
        return Outcome(fp, fix.fix_id, REFUSED,
                       f"the fix could not plan a change from what it was given "
                       f"({type(exc).__name__}: {exc}); nothing was attempted")

    if not plan.steps:
        # Fresh reads mean a plan can legitimately come back empty: between
        # the sweep and now, a person may have put it right. That is not a
        # repair, and it is not a failure either.
        return Outcome(fp, fix.fix_id, NOTHING_TO_DO,
                       "there was nothing to change: the state this finding "
                       "describes is no longer there, so no write was "
                       "attempted and nothing was repaired by this Fixer")

    if max_steps is not None and len(plan.steps) > max_steps:
        # Refused, not truncated. A plan is one repair; applying half of it
        # leaves a state nobody designed, and the write cap exists to stop
        # a first bad decision being made many times -- which a 30-step plan
        # inside a 5-write budget does in one finding.
        return Outcome(fp, fix.fix_id, REFUSED,
                       f"the plan needs {len(plan.steps)} write(s) and only "
                       f"{max_steps} remain in this pass; deferred whole")
    if not plan.reversible:
        return Outcome(fp, fix.fix_id, REFUSED,
                       "the plan has a step with no reversal; an irreversible "
                       "repair is an escalation, not a fix")

    if fix.disposition == NEEDS_AUTHORIZATION:
        # Spent BEFORE the first write, deliberately: if the apply then
        # crashes, the person re-grants rather than the Fixer getting a free
        # second attempt on a grant nobody renewed.
        authorizations.consume(fix.fix_id, fp)

    done: list[str] = []
    for step in plan.steps:
        try:
            hands.write(step.tool, **step.kwargs)
        except Exception as exc:                        # noqa: BLE001
            # Undo what this call already did, then report. A half-applied
            # plan is worse than an unapplied one.
            undone = _reverse(hands, plan, done)
            return Outcome(fp, fix.fix_id, NOT_FIXED,
                           f"{step.tool} failed ({type(exc).__name__}: {exc})",
                           applied=done, reversed_steps=undone)
        done.append(step.tool)

    verdict = _reverify(finding, source, domain, now=now)
    if verdict == "gone":
        return Outcome(fp, fix.fix_id, FIXED,
                       f"re-read after the change and the finding is absent: "
                       f"{plan.describes}", applied=done)
    if verdict == "still_there":
        undone = _reverse(hands, plan, done)
        return Outcome(fp, fix.fix_id, NOT_FIXED,
                       "the change was made and the finding is still present, "
                       "so it was reversed", applied=done, reversed_steps=undone)
    return Outcome(fp, fix.fix_id, UNVERIFIABLE,
                   f"{verdict}; the change was left in place, because reversing "
                   f"on a failed read can undo something that did work",
                   applied=done)


def _reverse(hands: Hands, plan: Plan, done: list[str]) -> list[str]:
    undone: list[str] = []
    for step in reversed(plan.steps[:len(done)]):
        if not step.undo_tool:
            continue
        try:
            hands.write(step.undo_tool, **step.undo_kwargs)
        except Exception:                               # noqa: BLE001, S110
            continue       # reported by the caller through reversed_steps
        undone.append(step.undo_tool)
    return undone
