"""The write surface. Separate from the auditor's read surface, and OFF.

The auditor holds a credential the server refuses writes to. The Fixer is
the only thing that may hold hands at all, and it holds none by default:
``NoHands`` is the default implementation and it raises on every call.

A fix is never allowed to name a tool outside this enumeration, and the
enumeration is small on purpose. Vectorae's own connector shipped a
read-scoped token that could move a send queue, because the write-tool
union there is hand-written per module and a module was missing from it --
twice. An allowlist is only as good as the reasoning behind each entry, so
each entry here carries its reversal.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class NotPermitted(Exception):
    """A fix reached for a write it may not make."""


class HandsNotAttached(Exception):
    """Something tried to write and no hands are attached. The default."""


#: tool -> the tool that undoes it. A write with no reversal is not listed:
#: an irreversible repair is an escalation, not a fix.
REVERSIBLE_WRITES = {
    "update_smtp_account_status": "update_smtp_account_status",
    "pause_sequence": "resume_sequence",
    "resume_sequence": "pause_sequence",
    "reschedule_messages": None,        # listed, and refused: see below
}

#: Writes this Fixer may make. Deliberately NOT the same as "every write
#: tool Vectorae has".
PERMITTED_WRITES = frozenset({
    "update_smtp_account_status",
    "pause_sequence",
    "resume_sequence",
})

#: Named so a future reader sees the reasoning rather than the absence.
REFUSED_WITH_REASON = {
    "reschedule_messages": (
        "rewrites scheduled_at on EVERY pending message in a strategy; its "
        "own description says COSTS MONEY, and there is no reversal"),
    "approve_message": "releases mail; a Fixer must never send",
    "bulk_approve_messages": "releases mail in bulk, to many people at once",
    "resume_campaign": "re-arms sending across a whole strategy",
    "update_icp": "replaces the ICP; reading it destroys the thing audited",
    "delete_smtp_account": "erases the stored password irreversibly",
    "rescore_leads": "one model call per lead; spend is the owner's decision",
    "rescore_leads_fpta": "one model call per lead; same",
    "update_step_brief": (
        "writes prospect-facing copy. A machine that rewrites a brief is "
        "writing the email, and a brief rule is advisory anyway -- the next "
        "render can ignore it"),
}


@dataclass
class Hands:
    """Base: every write is checked against the enumeration."""

    performed: list[tuple[str, dict]] = field(default_factory=list)

    def write(self, tool: str, **kwargs: Any) -> dict:
        reason = REFUSED_WITH_REASON.get(tool)
        if reason is not None:
            raise NotPermitted(f"{tool} is refused: {reason}")
        if tool not in PERMITTED_WRITES:
            raise NotPermitted(
                f"{tool} is on no permitted list; a write this Fixer has not "
                f"reasoned about is refused")
        self.performed.append((tool, dict(kwargs)))
        return self._do(tool, **kwargs)

    def _do(self, tool: str, **kwargs: Any) -> dict:   # pragma: no cover
        raise NotImplementedError


@dataclass
class NoHands(Hands):
    """The default. Every write raises, so a Fixer with no hands attached
    can plan, escalate and report -- and change nothing."""

    def _do(self, tool: str, **kwargs: Any) -> dict:
        raise HandsNotAttached(
            f"{tool} would have been called; no hands are attached, so "
            f"nothing was changed")


@dataclass
class RecordingHands(Hands):
    """For the suite: performs nothing, records everything, and can be told
    to fail so the reversal path is exercised."""

    fail_on: frozenset[str] = frozenset()

    def _do(self, tool: str, **kwargs: Any) -> dict:
        if tool in self.fail_on:
            raise RuntimeError(f"{tool} failed")
        return {"ok": True}


@dataclass
class ConnectorHands(Hands):
    """The live write surface.

    No credential lives here. ``caller`` is a function the operator supplies
    that performs one connector write; this class only decides WHICH writes
    may be attempted. A missing caller raises rather than quietly
    succeeding -- no caller means no credential means no write, and a
    silent success there would be the worst failure in the package.
    """

    caller: Any = None

    def _do(self, tool: str, **kwargs: Any) -> dict:
        if self.caller is None:
            raise HandsNotAttached(
                f"{tool} would have been called; ConnectorHands has no caller, "
                f"so nothing was changed")
        return self.caller(tool, **kwargs)
