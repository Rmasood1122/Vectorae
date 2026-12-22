"""Turning a confirmed code problem into a report for the Vectorae team.

Three priority tiers, matching the three instructions the team gave:

  URGENT  "Fix needed: urgent"                    fix now
  HIGH    "Fix needed: as fast as possible"       fix next
  NORMAL  "Fix needed: when scheduled"            fix in the normal queue

and the "when fixed" case is a separate, customer-facing notice, produced by
`resolved_notice` once the team marks a report fixed.

Nothing here sends mail or posts anywhere. A `ReportSink` decides where a report
goes. The shipped sinks are in-memory (tests) and an append-only JSONL file. An
email or chat sink needs a recipient decision from the founders (R-C1), so it is
not invented here.

Customer messages never promise a time. The code cannot know when a fix ships,
so the text says so rather than guessing.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from app.services.code_support.redact import scan

__all__ = ["Priority", "ProblemReport", "Report", "ReportSink", "MemorySink", "JsonlSink",
           "open_report", "team_message", "customer_acknowledgement", "resolved_notice",
           "contact_reference", "PRIORITY_LABEL"]


class Priority(StrEnum):
    URGENT = "urgent"
    HIGH = "high"
    NORMAL = "normal"


PRIORITY_LABEL: dict[Priority, str] = {
    Priority.URGENT: "Fix needed: urgent",
    Priority.HIGH: "Fix needed: as fast as possible",
    Priority.NORMAL: "Fix needed: when scheduled",
}

_SEVERITY_TO_PRIORITY = {
    "urgent": Priority.URGENT,
    "high": Priority.HIGH,
    "normal": Priority.NORMAL,
}


@dataclass(frozen=True)
class ProblemReport:
    """What the answerer concluded from the code. Produced by answer.py."""

    title: str
    summary: str
    severity: str
    evidence: tuple[str, ...]  # "path:line" citations


@dataclass(frozen=True)
class Report:
    report_id: str
    priority: Priority
    title: str
    summary: str
    evidence: tuple[str, ...]
    channel: str
    contact_ref: str | None
    created_at: str
    status: str = "open"


class ReportSink(Protocol):
    def submit(self, report: Report) -> None: ...


def contact_reference(contact: str | None) -> str | None:
    """A stable, non-reversible reference to a contact, for the team's log.

    The raw address or number is never written to the report or the log file
    (R-S5, GAP-SEC-01). The team can still see that two reports came from one
    person.
    """
    if not contact:
        return None
    return "c_" + hashlib.sha256(contact.strip().lower().encode("utf-8")).hexdigest()[:12]


def _clean(text: str, limit: int) -> str:
    """Strip anything redact.scan would mask, then cap the length."""
    masked = scan(text or "").text
    return " ".join(masked.split())[:limit]


def open_report(problem: ProblemReport, *, channel: str, contact: str | None,
                now: datetime | None = None) -> Report:
    priority = _SEVERITY_TO_PRIORITY.get(problem.severity, Priority.NORMAL)
    stamp = (now or datetime.now(UTC)).isoformat()
    return Report(
        report_id=uuid.uuid4().hex[:12],
        priority=priority,
        title=_clean(problem.title, 120),
        summary=_clean(problem.summary, 1200),
        evidence=tuple(_clean(e, 200) for e in problem.evidence[:10]),
        channel=channel,
        contact_ref=contact_reference(contact),
        created_at=stamp,
    )


def team_message(report: Report) -> str:
    """The message the engineering team receives. Professional, no code."""
    lines = [
        f"{PRIORITY_LABEL[report.priority]} | Report {report.report_id}",
        f"Title: {report.title}",
        f"Reported via: {report.channel} at {report.created_at}",
        f"Customer reference: {report.contact_ref or 'not recorded'}",
        "",
        "Summary:",
        report.summary,
        "",
        "Code locations:",
    ]
    lines += [f"- {loc}" for loc in report.evidence] or ["- none cited"]
    lines += [
        "",
        "Requested action: confirm the defect against the current code and ship a fix "
        "in the priority above. Mark the report fixed when it is deployed so the "
        "customer can be notified.",
    ]
    return "\n".join(lines)


def customer_acknowledgement(report: Report) -> str:
    """Sent to the customer when a problem is logged. Makes no timeline promise."""
    return (
        "Thank you for reporting this. We checked it against the current Vectorae code "
        f"and have logged it as report {report.report_id}. Our engineering team has been "
        "notified and will update you here when a fix is deployed. We are not able to "
        "give a delivery date for the fix at this stage."
    )


def resolved_notice(report: Report, *, fixed_at: datetime | None = None) -> str:
    """The "when fixed" notice, sent once the team marks a report fixed."""
    stamp = (fixed_at or datetime.now(UTC)).date().isoformat()
    return (
        f"Good news: the issue you reported (report {report.report_id}) has been fixed "
        f"and deployed as of {stamp}. Thank you for your patience and for flagging it."
    )


class MemorySink:
    """Keeps reports in a list. For tests and single-process use only."""

    def __init__(self) -> None:
        self.reports: list[Report] = []

    def submit(self, report: Report) -> None:
        self.reports.append(report)


class JsonlSink:
    """Appends one JSON object per report. Durable and easy to audit."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    def submit(self, report: Report) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        record = asdict(report)
        record["priority"] = report.priority.value
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
