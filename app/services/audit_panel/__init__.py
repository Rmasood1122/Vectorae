"""The strategy audit panel (run-pipeline-v2 phase P14).

Two auditor passes over one strategy's own rows, every three days, producing
one plain-language report for the workspace Manager (the Owner when there is
no Manager). READ-ONLY by default: it proposes actions and executes none.
With `actions_enabled=True` it may pause a campaign and nothing else
(actions.py; owner decision 2026-12-13).
Spec: docs/features/run-pipeline-v2-audit-panel.md.
"""

from __future__ import annotations

from app.services.audit_panel import actions  # noqa: F401
from app.services.audit_panel.contract import (  # noqa: F401
    ACTIONS,
    AUDIT_EVERY_DAYS,
    Facts,
    Finding,
    PanelReport,
    ProposedAction,
    Recipient,
    StrategyNotFound,
)
from app.services.audit_panel.report import due, run_panel  # noqa: F401
