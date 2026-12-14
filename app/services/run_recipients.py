"""Who is told about a Run Pipeline: the owner, and the workspace's managers.

    recipients_for(db, strategy) -> Recipients(owner, manager | None, ...)

The owner asked for two tailored mails, one for the Owner and one for the
Manager, and said that when a workspace has no manager the Owner is told
instead (docs/program/run-pipeline-v2/OWNER-ANSWERS.md, answers 5 and 8). The
Manager is a workspace member whose role is `manager` (app/services/rbac.py
ROLES).

OWNERSHIP (R-C4). Nothing here takes a workspace id or a user id from a
caller. The owner is read from the strategy's own product
(`Product.user_id`), the workspace is the ONE that user owns
(`workspaces.owner_user_id` is unique), and members are read from that
workspace only. A user who manages somebody else's workspace is therefore
never a recipient of this run, and the strategy's owner is never mistaken for
a manager because of a role held elsewhere.

READ ONLY. A workspace row is created on first use
(app/services/workspaces.py personal_workspace); this module does not create
one. An owner with no workspace row has no manager.

WHO IS NOT A RECIPIENT. A manager whose account is suspended or whose address
is unverified is left out (`mailable`), the same people the onboarding email
never mails. The owner is always returned -- the caller decides with
`mailable` whether to mail them -- so "nobody could be told" is visible
rather than an empty result.

WHICH MANAGER. A workspace may hold any number of managers. `managers` is all
of them, longest-standing first (ties broken by user id, so the order never
depends on the database); `manager` is the first. The owner decided on
2026-12-13 that EVERY manager is mailed: the senders (run_notice.deliver) read
`managers`, and `manager` remains for callers that need one name.

Log lines carry ids and counts only: never an address or a name.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import Product, Strategy, User, Workspace, WorkspaceMember

logger = get_logger("services.run_recipients")

__all__ = ["MANAGER_ROLE", "Recipients", "RecipientsUnavailable", "mailable", "recipients_for"]

MANAGER_ROLE = "manager"


class RecipientsUnavailable(LookupError):
    """The strategy's owner cannot be established, so nobody is guessed."""


@dataclass(frozen=True)
class Recipients:
    owner: User
    #: The longest-standing mailable manager, or None when there is none.
    manager: User | None
    #: Every mailable manager of the owner's workspace, longest-standing first.
    managers: tuple[User, ...]
    #: None when the owner has no workspace row yet.
    workspace_id: uuid.UUID | None

    @property
    def manager_fallback(self) -> bool:
        """True when there is no manager, so the owner is told in their place."""
        return self.manager is None


def mailable(user: User | None) -> bool:
    """An account a service mail may go to: it has a proven address and is
    not suspended."""
    return bool(user is not None and user.email and user.email_verified
                and not user.is_suspended)


def recipients_for(db: Session, strategy: Strategy) -> Recipients:
    """The owner of `strategy` and the manager of the owner's workspace.

    Raises RecipientsUnavailable when the strategy has no product or the
    product has no owner row.
    """
    owner = db.execute(
        select(User).join(Product, Product.user_id == User.id)
        .where(Product.id == strategy.product_id)).scalar_one_or_none()
    if owner is None:
        logger.warning("run_recipients_owner_not_found", strategy_id=str(strategy.id))
        raise RecipientsUnavailable("the strategy's owner was not found")

    workspace_id = db.execute(
        select(Workspace.id).where(Workspace.owner_user_id == owner.id)).scalar_one_or_none()
    managers: tuple[User, ...] = ()
    if workspace_id is not None:
        rows = db.execute(
            select(User).join(WorkspaceMember, WorkspaceMember.user_id == User.id)
            .where(WorkspaceMember.workspace_id == workspace_id,
                   WorkspaceMember.role == MANAGER_ROLE,
                   User.id != owner.id)
            .order_by(WorkspaceMember.created_at.asc(), User.id.asc())).scalars().all()
        seen: set[uuid.UUID] = set()
        kept = []
        for user in rows:
            if user.id not in seen and mailable(user):
                seen.add(user.id)
                kept.append(user)
        managers = tuple(kept)

    logger.info("run_recipients_resolved", strategy_id=str(strategy.id),
                owner_user_id=str(owner.id), managers=len(managers),
                has_workspace=workspace_id is not None)
    return Recipients(owner=owner, manager=managers[0] if managers else None,
                      managers=managers, workspace_id=workspace_id)
