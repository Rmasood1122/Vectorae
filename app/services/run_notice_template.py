"""The words of the two Run Pipeline mails: fixed templates, no model call.

The owner asked that the mail give "full Details what happen when happen ho do
what will happen next what Manager or Owner do next steps for Them and Tell
That Vectorae send them weekly Update for This Run", as two tailored mails
(docs/program/run-pipeline-v2/OWNER-ANSWERS.md, answer 5). So every mail has
the same five sections -- What happened, When, Who started it, What happens
next, Your next steps -- and differs by reader in its greeting, its opening
line, its subject and its next steps.

WHAT IT MAY SAY (D1/D4)
A sentence saying a step ran is written only from the run's own result, and
only when the result says that step ran. A step that was off, refused or
failed gets no such sentence; a failed step is named as failed. With no
result at all the mail says nothing else had finished.

WHAT IT NEVER CARRIES (R-S5)
No lead's name, company, address or phone, and no recipient's address. The
result is read through a WHITELIST: status codes compared against known
values, integers coerced with `_count`, and step names matched against
`_STEP_NAME`. Free text in the result (`summary`, `sourcing_message`, an
unexpected error string) is never copied.

Text that comes from the account -- the product's name, a person's display
name -- is flattened to one line (`_line`), which is what keeps it out of the
subject header's structure, and HTML-escaped in the HTML part.
"""

from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.config import settings

__all__ = ["OWNER", "MANAGER", "WEEKLY_PROMISE", "NEXT_STEPS", "NEXT_LINES", "RunFacts",
           "when_text", "happened_lines", "render", "assemble", "steps_for", "clean"]

OWNER = "owner"
MANAGER = "manager"

#: The promise. tests/test_run_weekly_digest.py fails if this sentence exists
#: while app/services/run_weekly_digest.py cannot send one.
#: Owner decision 2026-12-13: the update is per STRATEGY and goes on "until
#: strategy is stopped ended or deleted" (run_weekly_digest.stop_reason).
WEEKLY_PROMISE = ("Vectorae will send you a weekly update for this strategy until it is "
                  "stopped, ended or deleted.")

#: (label, in-app path) per reader. Every path is a page the web app has
#: (tests/test_run_notice.py checks each against frontend/src/app).
NEXT_STEPS: dict[str, tuple[tuple[str, str], ...]] = {
    OWNER: (
        ("Check today's send approval: no message goes out on a day without it",
         "/send-approval"),
        ("Approve or reject the messages held for review", "/pending"),
        ("Check that a sending mailbox is connected and switched on",
         "/settings?tab=integrations"),
        ("Check who is on the team and who the manager is", "/team"),
    ),
    MANAGER: (
        ("Approve or reject the messages held for review", "/pending"),
        ("Look over the leads this run brings in", "/leads"),
        ("Answer replies as they arrive", "/inbox"),
        ("Follow the run on the Pipeline page", "/pipeline"),
    ),
}

#: What happens after a run, stated conditionally: each line is true whether
#: or not this particular run started a search or enrolled anyone.
NEXT_LINES: tuple[str, ...] = (
    "If a lead search started, the leads it finds are checked one by one: details "
    "filled in, an email address looked for, and that address verified.",
    "Only verified leads can be enrolled. They are enrolled automatically only when "
    "this strategy has a standing sequence switched on; otherwise someone enrols them.",
    "A message goes out only on a day with send approval. A message held for review "
    "waits until someone approves it.",
    WEEKLY_PROMISE,
)

_ROLE_LINE = {
    OWNER: "You are getting this as the owner of the workspace this run belongs to.",
    MANAGER: "You are getting this as the manager of the workspace this run belongs to.",
}
_NO_MANAGER = ("This workspace has no manager, so the manager's next steps are "
               "listed below for you as well.")
_HOW = {"manual": "by pressing Run Pipeline", "schedule": "on the daily schedule",
        "connector": "through the connector", "autopilot": "through Autopilot"}
_NOBODY = {"schedule": "Nobody pressed a button: the daily schedule started this run.",
           "autopilot": "Nobody pressed a button: Autopilot started this run."}
_STEP_NAME = re.compile(r"[a-z][a-z_]{1,39}")
_SPACE = re.compile(r"\s+")
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December")


@dataclass(frozen=True)
class RunFacts:
    run_id: str
    strategy_name: str
    started_at: datetime
    #: A display label, never an address (run_notice.started_by_label).
    started_by: str | None
    trigger: str = "manual"
    #: The dict app/services/pipeline_run.py run() returns, or None when the
    #: mail is written before the run has reported anything.
    result: dict | None = None


def clean(value: object, limit: int = 120) -> str:
    """One line, trimmed and bounded: safe inside a subject."""
    return _SPACE.sub(" ", str(value or "")).strip()[:limit]


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(int(value), 0)


def when_text(moment: datetime, tz_name: str | None = None) -> str:
    """`13 December 2026 at 09:00 (UTC)`, in the reader's zone when it is a
    zone the system knows, else UTC. A naive time is read as UTC (SQLite)."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    label, zone = "UTC", timezone.utc
    if tz_name:
        try:
            zone, label = ZoneInfo(tz_name), tz_name
        except Exception:  # noqa: BLE001 -- an unknown zone name reads as UTC
            zone, label = timezone.utc, "UTC"
    local = moment.astimezone(zone)
    return (f"{local.day} {_MONTHS[local.month - 1]} {local.year} at "
            f"{local:%H:%M} ({label})")


def happened_lines(facts: RunFacts) -> list[str]:
    """What this run did, from its own result and nothing else."""
    lines = [f"Run {clean(facts.run_id, 64)} of the strategy for "
             f"\"{clean(facts.strategy_name)}\" started."]
    result = facts.result
    if not isinstance(result, dict):
        return lines + ["Nothing else had finished when this message was written."]
    raw_errors = result.get("errors")
    raw_errors = raw_errors if isinstance(raw_errors, (list, tuple)) else []
    errors = [e for e in raw_errors if isinstance(e, str) and _STEP_NAME.fullmatch(e)]

    sourcing = result.get("sourcing")
    if sourcing == "started" and "sourcing" not in errors:
        asked = _count(result.get("sourcing_requested_leads"))
        lines.append(f"A search for up to {asked} new leads started." if asked
                     else "A search for new leads started.")
    elif sourcing == "in_flight":
        lines.append("A lead search was already running, so no second one was started.")
    else:
        lines.append("No lead search was started this time. The Pipeline page shows why.")

    if "enrollment" not in errors:
        enrollment = result.get("enrollment")
        enrolled = _count(enrollment.get("enrolled")) if isinstance(enrollment, dict) else 0
        if enrolled:
            lines.append(f"{enrolled} verified lead(s) were enrolled in the standing sequence.")
        elif result.get("standing_sequence") is False:
            lines.append("No lead was enrolled: this strategy has no standing sequence "
                         "switched on.")
        else:
            lines.append("No lead was enrolled in this run.")

    if result.get("autopilot") == "queued" and "autopilot" not in errors:
        lines.append("Autopilot was asked to take its next step.")

    if "dispatch" not in errors:
        dispatched = _count(result.get("messages_dispatched_now"))
        held = _count(result.get("messages_held_for_next_sweep"))
        lines.append(f"{dispatched} due message(s) were handed to sending." if dispatched
                     else "No message was handed over this time.")
        if held:
            lines.append(f"{held} message(s) wait for the next sending sweep.")

    if errors:
        lines.append("These steps failed and did not finish: " + ", ".join(errors) + ".")
    elif raw_errors:
        lines.append("One or more steps failed. The Pipeline page names them.")
    return lines


def steps_for(role: str, covers_manager: bool = False) -> list[tuple[str, str]]:
    steps = list(NEXT_STEPS[role])
    if role == OWNER and covers_manager:
        steps += [s for s in NEXT_STEPS[MANAGER] if s not in steps]
    return steps


def assemble(*, role: str, subject: str, reader_name: str | None, intro: list[str],
             sections: list[tuple[str, list[str]]], steps: list[tuple[str, str]],
             covers_manager: bool = False) -> tuple[str, str, str]:
    """(subject, html, text) from plain parts. Shared with the weekly update
    (app/services/run_weekly_digest.py) so both mails are laid out alike."""
    app = settings.app_name
    base = settings.frontend_url.rstrip("/")
    name = clean(reader_name, 80)
    greeting = f"Hi {name}," if name else "Hi,"
    opening = [_ROLE_LINE[role]] + intro
    if role == OWNER and covers_manager:
        opening.append(_NO_MANAGER)
    footer = (f"This is a service message about a run in your {app} workspace, sent "
              f"because you are its {role}. It is not marketing.")

    text = [greeting, "", *opening, ""]
    esc = _html.escape
    html = ['<!doctype html><html><body style="font-family:system-ui,-apple-system,'
            'Segoe UI,Roboto,sans-serif;line-height:1.6;color:#111">',
            f"<p>{esc(greeting)}</p>", *(f"<p>{esc(line)}</p>" for line in opening)]
    for heading, lines in sections:
        text += [heading, *(f"- {line}" for line in lines), ""]
        html.append(f'<h3 style="margin:20px 0 6px">{esc(heading)}</h3><ul>'
                    + "".join(f"<li>{esc(line)}</li>" for line in lines) + "</ul>")
    text += ["Your next steps",
             *(f"{i}. {label}\n   {base}{path}" for i, (label, path) in enumerate(steps, 1)),
             "", f"-- The {app} team", "", footer, ""]
    html.append('<h3 style="margin:20px 0 6px">Your next steps</h3><ol>' + "".join(
        f'<li><a href="{esc(base + path)}" style="color:#1d4ed8">{esc(label)}</a></li>'
        for label, path in steps) + "</ol>")
    html.append(f"<p>&mdash; The {esc(app)} team</p>"
                '<hr style="border:none;border-top:1px solid #eee;margin:24px 0">'
                f'<p style="font-size:12px;color:#777">{esc(footer)}</p></body></html>')
    return clean(subject, 150), "".join(html), "\n".join(text)


def render(role: str, facts: RunFacts, *, reader_name: str | None = None,
           tz_name: str | None = None, covers_manager: bool = False) -> tuple[str, str, str]:
    """The kickoff mail for one reader: (subject, html, text)."""
    strategy = clean(facts.strategy_name)
    how = _HOW.get(facts.trigger, "")
    starter = clean(facts.started_by, 80)
    if starter:
        who = [f"{starter} started it{' ' + how if how else ''}."]
    else:
        who = [_NOBODY.get(facts.trigger, "No person is recorded as having started this run.")]
    who.append("Every step listed under What happened was carried out by Vectorae itself.")
    subject = (f"Run Pipeline started: {strategy} - what happens next for you as the "
               f"{role}")
    return assemble(
        role=role, subject=subject, reader_name=reader_name, covers_manager=covers_manager,
        intro=[f"A Run Pipeline has started for \"{strategy}\". Here is what happened, "
               "what happens next, and what to do."],
        sections=[("What happened", happened_lines(facts)),
                  ("When", [f"The run started on {when_text(facts.started_at, tz_name)}."]),
                  ("Who started it", who),
                  ("What happens next", list(NEXT_LINES))],
        steps=steps_for(role, covers_manager))
