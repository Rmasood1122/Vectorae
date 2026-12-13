"""One database session and one resolved principal per tool call.

The app's DB layer is synchronous (app/db/base.py); tools are plain `def`
functions, which the SDK runs in a worker thread, so a tool call never
blocks the event loop. Each call opens its own session from the same
factory the REST API uses and closes it before returning -- nothing is held
between calls, which is what keeps the server stateless.

HTTPException from a service function (404 "lead not found", 402 plan
limit, ...) becomes a ToolError carrying the same detail, so the model gets
the actionable message the web app would show, never a stack trace.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from fastapi import HTTPException
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy.orm import Session

from app.db.base import SessionLocal
from app.db.models import User, Workspace
from app.mcp import scopes
from app.mcp.auth import PrincipalRejected, load_principal

logger = logging.getLogger(__name__)

# Swapped by tests for a factory bound to their in-memory engine.
session_factory: Callable[[], Session] = SessionLocal


@dataclass(frozen=True)
class ToolCall:
    db: Session
    user: User        # The user whose data is being accessed (workspace owner when acting in another workspace)
    token: AccessToken
    actor: User | None = None  # The signed-in user; equals user unless acting in another workspace
    # sequence-permissions: the actor's workspace role ("owner" acting on
    # their own data when no workspace_id was given) and whether they may
    # handle sequences there -- owner/manager always, an sdr/viewer only
    # with an explicit grant (workspaces.Context.can_manage_sequences).
    role: str = "owner"
    can_manage_sequences: bool = True


def http_detail(exc: HTTPException) -> str:
    """The text the web app would show for this refusal. A structured detail
    without a `message` (e.g. the rate limiter's) is spelled out."""
    detail = exc.detail
    if isinstance(detail, dict):
        if detail.get("message"):
            return str(detail["message"])
        if detail.get("error"):
            rest = ", ".join(f"{k}={v}" for k, v in detail.items() if k != "error")
            return str(detail["error"]).replace("_", " ") + (f" ({rest})" if rest else "")
        return json.dumps(detail, default=str)
    return str(detail)


@contextmanager
def tool_call(*, scope: str = scopes.READ,
              workspace_id: str | None = None,
              sequence_tool: bool = False) -> Iterator[ToolCall]:
    token = get_access_token()
    if token is None:
        raise ToolError("Not signed in to Vectorae. Reconnect the Vectorae connector.")
    if scope not in token.scopes:
        raise ToolError(
            f"This action needs the '{scope}' permission, which this connection "
            "was not granted. Reconnect Vectorae and approve it.")
    db = session_factory()
    try:
        try:
            actor = load_principal(db, {"sub": token.subject, **(token.claims or {})})
        except PrincipalRejected as exc:
            raise ToolError(f"Vectorae refused this account: {exc}.") from None
        try:
            acting_user = actor
            role, can_manage_sequences = "owner", True
            if workspace_id:
                from app.services import rbac, workspaces  # noqa: PLC0415
                try:
                    ctx = workspaces.resolve(db, actor, workspace_id)
                    # `resolve` proves MEMBERSHIP and returns the actor's ROLE.
                    # The role used to be discarded here, so a VIEWER in
                    # someone else's workspace could call a write tool and have
                    # it carried out as the owner. The REST API gates the same
                    # writes with rbac.enforce, and a rule enforced in the
                    # route but not where the connector reaches it is enforced
                    # for one caller only (M-93).
                    #
                    # ("POST", "/") is what every workspace write tool is: a
                    # non-safe method on a path no SDR rule blocks, so this
                    # mirrors REST exactly -- viewer refused, sdr and above
                    # allowed -- rather than inventing a second policy (R-C1).
                    # A workspace tool that DELETES would need its own method
                    # passed in; none exists today (docs/features/
                    # connector-actor-attribution.md).
                    #
                    # Enforced HERE, not per tool, because every workspace tool
                    # passes through this one place: a tool added later cannot
                    # miss the check the way whole modules went missing from
                    # the hand-written `all_write_tools` union (M-89).
                    # `sequence_tool` names the two tools that act on a
                    # SEQUENCE, so the coarse gate is asked the same question
                    # the REST sequence routes are asked. Without it the path
                    # is "/", `is_sequence_path` is False, and the per-member
                    # `can_manage_sequences` grant can never apply -- so a
                    # viewer or sdr an owner had GRANTED sequence management
                    # was still refused here, before the finer check below
                    # ever ran, contradicting this repository's own
                    # docs/features/sequence-permissions.md ("2xx once
                    # granted, a granted viewer included"). Two features
                    # merged the same morning, each green alone: the grant
                    # (#440) and this coarse gate (#442).
                    #
                    # Forgetting the flag on a future sequence tool REFUSES a
                    # granted member; it never admits an ungranted one, so the
                    # miss fails closed (M-89's union fails the other way).
                    if scope == scopes.WRITE:
                        rbac.enforce(ctx.role, "POST",
                                     "/sequences" if sequence_tool else "/",
                                     ctx.can_manage_sequences)
                    owner = db.get(User, ctx.workspace.owner_user_id)
                    if owner is None:
                        raise ToolError(f"Workspace {workspace_id!r} has no owner.")
                    acting_user = owner
                    role, can_manage_sequences = ctx.role, ctx.can_manage_sequences
                except HTTPException as exc:
                    raise ToolError(http_detail(exc)) from None
            yield ToolCall(db=db, user=acting_user, token=token, actor=actor,
                           role=role, can_manage_sequences=can_manage_sequences)
        except HTTPException as exc:
            db.rollback()
            raise ToolError(http_detail(exc)) from None
    finally:
        db.close()
