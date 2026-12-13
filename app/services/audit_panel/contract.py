"""What the audit panel says and how: the Finding, the PanelReport, and the
closed list of actions it may PROPOSE. No database access in this module.

The owner's decisions this encodes (docs/program/run-pipeline-v2/
OWNER-ANSWERS.md): two auditors instead of seven, every three days, and a
report for the Manager, or the Owner when the workspace has no Manager.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

#: "check after 3 Days".
AUDIT_EVERY_DAYS = 3

INFO = "info"
WARNING = "warning"
CRITICAL = "critical"
SEVERITIES = (CRITICAL, WARNING, INFO)          # worst first: the report's order

AREA_LEADS = "leads"
AREA_SPEND = "spend"
AREA_SENDING = "sending"
AREA_COMPLIANCE = "compliance"
AREAS = (AREA_LEADS, AREA_SPEND, AREA_SENDING, AREA_COMPLIANCE)

ROLE_MANAGER = "manager"
ROLE_OWNER = "owner"

WORDING_DETERMINISTIC = "deterministic"
WORDING_MODEL = "model"

Number = int | float


class StrategyNotFound(LookupError):
    """The strategy does not exist FOR THIS OWNER. Another account's strategy
    and a missing one are the same answer (R-C4)."""


class ActionExecutionNotBuilt(RuntimeError):
    """The panel was asked to EXECUTE an action other than `pause_campaign`.
    Pausing a campaign is the only thing it may do by itself (owner decision
    2026-12-13, app/services/audit_panel/actions.py); every other action is a
    proposal for a person, and asking for it is refused, not ignored."""


@dataclass(frozen=True)
class ProposedAction:
    """One thing a PERSON could do next, naming the existing control that does
    it. The panel never calls `control`, with one exception: with
    `actions_enabled=True` it calls `pause_campaign`'s (actions.py)."""
    code: str
    label: str
    control: str            # the existing service function a person's click reaches
    note: str               # what it costs or changes, in one plain sentence


# The whole list. Nothing here deletes, sends, resumes sending, approves a
# message or changes a compliance setting, and tests/test_audit_panel.py
# refuses an entry whose control names one of those.
ACTIONS: dict[str, ProposedAction] = {a.code: a for a in (
    ProposedAction(
        "pause_campaign", "Pause this campaign",
        "app.services.campaign_control.pause",
        "Stops further sending for this strategy until a person resumes it. "
        "Nothing is deleted and queued messages stay queued."),
    ProposedAction(
        "clear_stalled_search", "Clear the stuck lead search",
        "app.services.lead_search_recovery.clear_stalled",
        "Marks the stopped search as failed so a new one can start. "
        "It deletes no lead."),
    ProposedAction(
        "resume_lead_verification", "Finish checking the waiting leads",
        "app.services.lead_batch_resume.resume_strategy",
        "Re-runs email verification for leads that already have an address. "
        "This uses paid verification credits."),
    ProposedAction(
        "review_held_messages", "Read the messages waiting for approval",
        "app.services.send_review (the Needs approval queue)",
        "A person reads each held message and decides. The audit decides "
        "nothing about them."),
    ProposedAction(
        "set_monthly_spend_cap", "Set a monthly spending limit",
        "app.services.spend_guard.set_cap",
        "Adds a monthly ceiling on top of the plan's daily limit. It can only "
        "stop work earlier, never allow more."),
)}


@dataclass
class Facts:
    """What one collector measured for one strategy: numbers only. `labels`
    holds the few non-numeric codes (a campaign state, a plan name) and never
    a person's name, address or message text."""
    area: str
    numbers: dict[str, Number] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)


@dataclass
class Finding:
    """One thing the audit noticed. `evidence` is the complete set of numbers
    `sentence` may mention."""
    area: str
    code: str
    severity: str
    sentence: str
    evidence: dict[str, Number]
    suggested_action: ProposedAction | None = None
    wording: str = WORDING_DETERMINISTIC


@dataclass(frozen=True)
class Recipient:
    """Who the report is for. Resolved by the caller (the role-to-address
    resolver is a separate module); the panel never looks anyone up and never
    holds an address."""
    role: str                       # ROLE_MANAGER | ROLE_OWNER
    user_id: uuid.UUID | None = None


@dataclass(frozen=True)
class AuditPass:
    key: str
    title: str
    areas: tuple[str, ...]


@dataclass
class PanelReport:
    strategy_id: uuid.UUID
    generated_at: datetime
    window_days: int
    passes: tuple[AuditPass, ...]
    facts: dict[str, Facts]
    findings: list[Finding]
    not_checked: list[str]              # areas whose collector failed
    proposed_actions: list[ProposedAction]
    #: Codes the panel carried out itself. Empty unless `actions_enabled`;
    #: then at most ["pause_campaign"].
    executed_actions: list[str]
    recipient: Recipient | None
    model_used: bool
    text: str = ""
    #: Codes the panel tried to carry out and could not.
    failed_actions: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        worst = {f.severity for f in self.findings}
        return ("critical" if CRITICAL in worst else
                "warning" if WARNING in worst or self.not_checked else "healthy")

    def counts(self) -> dict[str, int]:
        return {s: sum(1 for f in self.findings if f.severity == s) for s in SEVERITIES}
