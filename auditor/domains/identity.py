"""Domain 7 of 7 -- identity: who can act, as whom, on whose data.

Blind to every other domain. It reports reach, never content: which
workspaces this principal can act in and with what role. It cannot read
leads, mail or copy, so it can never name a person.
"""
from __future__ import annotations

from auditor.collect import View
from auditor.record import Evidence, Observation, Subject

READS = frozenset({"list_workplaces", "workspace_summary"})
DOMAIN = "identity"
CHECKS = frozenset({
    "acts_in_someone_elses_workspace",
    "workspace_reach_unexpectedly_wide",
})

#: A role at or above this may write in a workspace it does not own.
WRITING_ROLES = ("owner", "admin", "manager", "sdr")


def _subject(key: str) -> Subject:
    return Subject("account", "self", key)


def run(view: View, *, now: str) -> list[Observation]:
    out: list[Observation] = []
    spaces = view.call("list_workplaces")
    items = spaces.get("items") or spaces.get("workspaces") or []

    foreign = [w for w in items
               if not w.get("is_personal")
               and (w.get("role") or "").lower() in WRITING_ROLES]
    if foreign:
        roles = sorted({(w.get("role") or "?").lower() for w in foreign})
        out.append(Observation(
            check_id="acts_in_someone_elses_workspace", domain=DOMAIN,
            subject=_subject("foreign_workspaces"),
            statement=(
                f"This principal holds a writing role ({', '.join(roles)}) in "
                f"{len(foreign)} workspace(s) it does not own, so work done "
                f"there changes another account's data."),
            evidence=[Evidence("count", "workspaces with a writing role, not personal",
                               observed_value=str(len(foreign)))],
            suggested_fix=("Confirm each is intended, and that the audit record "
                           "names the acting member rather than the owner.")))

    if len(items) > 1:
        out.append(Observation(
            check_id="workspace_reach_unexpectedly_wide", domain=DOMAIN,
            subject=_subject("reach"),
            statement=(
                f"This principal can reach {len(items)} workspaces. Every "
                f"cross-workspace read below is scoped to one of them, so a "
                f"count that mixes them would overstate every figure."),
            evidence=[Evidence("count", "workspaces reachable",
                               observed_value=str(len(items)))],
            suggested_fix="No action unless one of them is a surprise."))
    return out
