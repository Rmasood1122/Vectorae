"""The ten fixes. A closed set: a finding with no entry here is escalated.

Each carries a DISPOSITION, and the honest distribution is the point:

* ``auto`` (2) -- the change is arithmetic from a stated rule, or a hold
  that invents nothing. Reversible, and nothing is sent.
* ``needs_authorization`` (3) -- correct, and it stops outreach or spends
  money, so a person records a decision first.
* ``escalate_only`` (5) -- needs a fact no machine holds: a person's real
  name, which cadence is canonical, what a budget should be. These produce
  a question, never a change.

A fix that cannot be reversed is not a fix. Where no reversal exists, the
disposition is ``escalate_only``, whatever the change looks like.
"""
from __future__ import annotations

from datetime import datetime, timezone

from auditor.domains import sending

#: The ramp a mailbox is lowered TO. Bound to the check's own constant, not
#: copied: a second literal here would drift and the fix would stop closing
#: the finding it is registered for.
WARMUP_RAMP = sending.WARMUP_DAILY_CAP


def _at(now: str | None) -> datetime | None:
    """`now` is optional in a plan's context; without it the warm-up window
    cannot be judged, so NOTHING is planned -- never everything."""
    if not now:
        return datetime.now(timezone.utc)
    try:
        return datetime.fromisoformat(now)
    except ValueError:
        return None

from dataclasses import dataclass, field
from typing import Callable

AUTO = "auto"
NEEDS_AUTHORIZATION = "needs_authorization"
ESCALATE_ONLY = "escalate_only"
DISPOSITIONS = (AUTO, NEEDS_AUTHORIZATION, ESCALATE_ONLY)


@dataclass(frozen=True)
class Step:
    """One write, as DATA. Nothing here is executed until the Fixer runs it."""

    tool: str
    kwargs: dict
    undo_tool: str | None = None
    undo_kwargs: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Plan:
    """What a fix WOULD do, stated before anything happens."""

    fix_id: str
    steps: list[Step]
    describes: str

    @property
    def reversible(self) -> bool:
        return all(s.undo_tool for s in self.steps)


@dataclass(frozen=True)
class Fix:
    fix_id: str
    fixes: str                       # the check_id it answers
    disposition: str
    why: str                         # why this disposition, in one sentence
    plan: Callable[[dict], Plan] | None = None

    def __post_init__(self) -> None:
        if self.disposition not in DISPOSITIONS:
            raise ValueError(f"unknown disposition {self.disposition!r}")
        if self.disposition != ESCALATE_ONLY and self.plan is None:
            raise ValueError(f"{self.fix_id} must be able to plan")
        if self.disposition == ESCALATE_ONLY and self.plan is not None:
            raise ValueError(f"{self.fix_id} may not plan a change")


# -- the two that may run by themselves --------------------------------

def _plan_lower_cap(ctx: dict) -> Plan:
    """Built from a FRESH read, never from the finding's snapshot.

    Two reasons, both learned by running it. A finding carries measurements
    and evidence and never rows (`auditor/record.py` restricts what a check
    may write), so the first version read `ctx["mailboxes"]` -- which
    nothing supplied -- and every attempt returned REFUSED with a KeyError:
    one of the two fixes allowed to run by itself could never once have
    run. And a plan built at sweep time would rewrite a cap a person has
    lowered by hand in the meantime, then 'undo' it back to the value they
    deliberately changed.

    The ramp and the predicate both come from the check itself, so the fix
    lowers exactly the mailboxes it names, to exactly the number it
    measures against.
    """
    view = ctx["view"]
    at = _at(ctx.get("now"))
    accounts = view.call("list_smtp_accounts").get("accounts") or []
    active = [a for a in accounts if a.get("is_active")]
    boxes = sending.mailboxes_above_ramp(active, at=at)
    ramp = WARMUP_RAMP
    steps = [Step(tool="update_smtp_account_status",
                  kwargs={"account_id": box["id"], "daily_limit": ramp},
                  undo_tool="update_smtp_account_status",
                  undo_kwargs={"account_id": box["id"],
                               "daily_limit": box["daily_limit"]})
             for box in boxes]
    return Plan("lower_cap_to_warmup_ramp", steps,
                f"Lower {len(steps)} mailbox cap(s) to {ramp}/day until each "
                f"is out of the warm-up window.")


def _plan_hold_spam_body(ctx: dict) -> Plan:
    # Pausing the SEQUENCE is the only hold this Fixer is permitted: it
    # leaves the message queued, which is what makes it reversible, and it
    # writes no copy. Rewriting the body would be the Fixer writing the
    # email.
    return Plan("hold_message_with_spam_phrase",
                [Step(tool="pause_sequence",
                      kwargs={"sequence_id": ctx["sequence_id"]},
                      undo_tool="resume_sequence",
                      undo_kwargs={"sequence_id": ctx["sequence_id"]})],
                "Pause the sequence so the message is not approved as "
                "written; its mail stays queued.")


def _plan_pause_sequence(ctx: dict) -> Plan:
    return Plan(ctx["fix_id"],
                [Step(tool="pause_sequence",
                      kwargs={"sequence_id": ctx["sequence_id"]},
                      undo_tool="resume_sequence",
                      undo_kwargs={"sequence_id": ctx["sequence_id"]})],
                f"Pause sequence {ctx['sequence_id']}; its queued mail is left "
                f"in place, so it is reversible.")


CATALOGUE: dict[str, Fix] = {}


def _register(fix: Fix) -> None:
    if fix.fix_id in CATALOGUE:
        raise ValueError(f"duplicate fix {fix.fix_id}")
    CATALOGUE[fix.fix_id] = fix


_register(Fix(
    "lower_cap_to_warmup_ramp", "mailbox_cap_above_warmup", AUTO,
    "arithmetic from a stated ramp, reversible to the exact prior value, and "
    "it can only ever lower a send volume",
    plan=_plan_lower_cap))

_register(Fix(
    "hold_message_with_spam_phrase", "spam_phrase_in_queued_body", AUTO,
    "a hold invents no copy and sends nothing; the mail stays queued, so the "
    "worst case is a delay",
    plan=_plan_hold_spam_body))

_register(Fix(
    "pause_overlapping_sequence", "sequences_overlap_on_one_channel",
    NEEDS_AUTHORIZATION,
    "correct and reversible, but which cadence is canonical is a product "
    "decision and pausing the wrong one stops the right outreach",
    plan=_plan_pause_sequence))

_register(Fix(
    "pause_draft_that_sends", "draft_sequence_has_sent", NEEDS_AUTHORIZATION,
    "a draft that is mailing people may be deliberate -- Autopilot enrols "
    "into a draft on purpose -- so stopping it is the owner's call",
    plan=_plan_pause_sequence))

_register(Fix(
    "pause_cadence_with_no_follow_up_delay", "sequence_step_two_has_no_delay",
    NEEDS_AUTHORIZATION,
    "the delay a follow-up should carry is a product decision, so the only "
    "machine-safe action is to stop it sending same-day until someone sets one",
    plan=_plan_pause_sequence))

_register(Fix(
    "set_mailbox_display_name", "mailbox_display_name_missing", ESCALATE_ONLY,
    "needs a real person's name. Deriving one from the address and writing it "
    "makes a guess authoritative on every future mailbox, shared and role "
    "boxes included"))

_register(Fix(
    "replace_brief_placeholder", "brief_carries_a_bracket_placeholder",
    ESCALATE_ONLY,
    "needs the fact the token stands for; a machine filling it in is a "
    "machine writing the prospect's email"))

_register(Fix(
    "move_signoff_out_of_the_brief", "brief_hardcodes_one_sender_name",
    ESCALATE_ONLY,
    "the remedy is a display name per mailbox, which needs the names; editing "
    "the brief alone changes the odds and not the behaviour"))

_register(Fix(
    "take_spam_phrase_out_of_brief", "spam_phrase_in_brief", ESCALATE_ONLY,
    "rewriting a brief is writing prospect-facing copy, and the phrase may be "
    "load-bearing in a sentence only a person can rephrase"))

_register(Fix(
    "decide_strategy_budget", "strategy_over_budget", ESCALATE_ONLY,
    "what a budget should be is the owner's, and raising one to stop an alert "
    "is the alert fixing itself"))


def for_check(check_id: str) -> Fix | None:
    for fix in CATALOGUE.values():
        if fix.fixes == check_id:
            return fix
    return None
