"""The one thing the audit panel may DO: pause a campaign.

Owner decision 2026-12-13: the audit may act by itself ONLY to pause a
campaign -- reversible, and protective (it can only stop sending). The other
four entries of contract.ACTIONS stay proposals for a person, and asking this
module to execute one of them raises `ActionExecutionNotBuilt`.

Off unless `run_panel(..., actions_enabled=True)`; the default is False.

HOW. The pause is the EXISTING control, `campaign_control.pause` -- the same
function the REST route and the connector call -- so the dispatcher and the
send step stop for this strategy exactly as they do for a person's pause. No
send-path code is added, and nothing here can send, resume, approve, delete
or change a compliance setting.

OWNERSHIP (R-C4). `execute` re-reads the strategy through
`_scope.owned_strategy`, so a strategy the owner does not own is
`StrategyNotFound` here too, whoever the caller is.

ONLY AN ACTIVE CAMPAIGN. `campaign_control.pause` writes `paused_manual` over
whatever state it finds. A campaign that is already paused, paused for its
bounce rate, or permanently `stopped` is therefore left alone: pausing a
stopped one would turn a terminal state into a resumable one.

WHAT IS WRITTEN. One row, the strategy's: `campaign_state` (by the control)
and `campaign_pause_reason`, which the control sets to "paused by user" and
this module then corrects to `PAUSE_REASON`, because no user did it. The
control also queues its own `campaign_paused` outbound-webhook event; that
event's payload is the control's and still reads `trigger: manual`.

AUDIT TRAIL. `campaign_control.pause` records none of its own (the connector
writes its audit row itself). What records this pause: the reason on the
strategy row, the report's `executed_actions` and text, and one log line with
ids and the action code (M-108).

This is the only file of the package that imports `campaign_control` or
commits the session; tests/test_audit_panel.py holds every other file to
neither.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import User
from app.services.audit_panel import _scope
from app.services.audit_panel.contract import ACTIONS, ActionExecutionNotBuilt

logger = get_logger(__name__)

PAUSE_CAMPAIGN = "pause_campaign"
#: Every action the panel may execute. The whole list.
EXECUTABLE: tuple[str, ...] = (PAUSE_CAMPAIGN,)

CAMPAIGN_ACTIVE = "active"
#: What `campaign_pause_reason` says after the audit paused a campaign.
PAUSE_REASON = "paused by the strategy audit"


def execute(db: Session, strategy_id, owner_id, code: str) -> bool:
    """Carry out one action for a strategy `owner_id` owns.

    True when it was done; False when there was nothing to do (the campaign
    is not active). Raises ValueError for a code that is not an action at
    all, `ActionExecutionNotBuilt` for any action but `pause_campaign`, and
    `StrategyNotFound` for a strategy the owner does not own. Commits `db`.
    """
    if code not in ACTIONS:
        raise ValueError("not an audit action")
    if code not in EXECUTABLE:
        raise ActionExecutionNotBuilt(
            "the audit panel may pause a campaign and execute no other action")
    strategy = _scope.owned_strategy(db, strategy_id, owner_id)
    db.refresh(strategy)
    if (strategy.campaign_state or CAMPAIGN_ACTIVE) != CAMPAIGN_ACTIVE:
        return False
    owner = db.get(User, _scope.as_uuid(owner_id))
    if owner is None:
        raise LookupError("the strategy's owner was not found")

    from app.services import campaign_control  # noqa: PLC0415 -- only when acting

    campaign_control.pause(db, strategy, owner)
    strategy.campaign_pause_reason = PAUSE_REASON
    db.commit()
    logger.info("audit_panel_action_executed", action=code, strategy_id=str(strategy.id),
                owner_user_id=str(owner.id))
    return True
