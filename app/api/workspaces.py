"""Workspaces API (Feature Group 8).

    GET    /workspaces                                   every workspace I am in
    GET    /workspaces/current                           the selected one + my role/permission
    PATCH  /workspaces/current                           {name?, approval_required?} (owner)
    GET    /workspaces/current/members
    PATCH  /workspaces/current/members/{user_id}         {role?, can_manage_sequences?,
                                                           two_step_code?} -- at least one
    DELETE /workspaces/current/members/{user_id}         remove (or leave) -> 204
    GET    /workspaces/current/invitations               (manager+)
    POST   /workspaces/current/invitations               {email, role, two_step_code?} -> 201
    DELETE /workspaces/current/invitations/{id}          -> 204
    POST   /workspaces/invitations/accept                {token}
    GET    /workspaces/current/branding
    PUT    /workspaces/current/branding                  (owner)
    POST   /workspaces/current/branding/logo             (owner, PNG/JPEG/WebP <= 1 MB)
    POST   /workspaces/current/domain/verify             (owner)
    GET    /branding?host=                               public: what a host shows

"current" is the workspace named by the X-Workspace-Id header, or the
caller's own. These routes are PERSONAL in rbac terms -- they always act as
the signed-in user -- and check the caller's role themselves.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.config import settings
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import User
from app.services import workspaces

router = APIRouter(tags=["workspaces"])

_LOGO_TYPES = {"image/png": ("png", b"\x89PNG"), "image/jpeg": ("jpg", b"\xff\xd8"),
               "image/webp": ("webp", b"RIFF")}
_LOGO_MAX_BYTES = 1_000_000


def _ctx(request: Request, db: Session, user: User) -> workspaces.Context:
    return workspaces.context_for_request(request, db, user)


def _workspace_out(ctx: workspaces.Context) -> dict:
    ws = ctx.workspace
    return {"id": str(ws.id), "name": ws.name, "slug": ws.slug, "role": ctx.role,
            # sequence-editing: so the web app can show its own sequence-edit
            # controls to a granted sdr/viewer, not only owner/manager.
            "can_manage_sequences": ctx.can_manage_sequences,
            "is_personal": ws.owner_user_id == ctx.actor.id,
            "approval_required": bool(ws.approval_required),
            "branding": workspaces.branding_out(ws)}


@router.get("/workspaces")
def my_workspaces(db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> list[dict]:
    return workspaces.memberships(db, current_user)


@router.get("/workspaces/current")
def current_workspace(request: Request, db: Session = Depends(get_db),
                      current_user: User = Depends(get_current_user)) -> dict:
    return _workspace_out(_ctx(request, db, current_user))


class WorkspacePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    approval_required: bool | None = None


@router.patch("/workspaces/current")
def update_workspace(body: WorkspacePatch, request: Request, db: Session = Depends(get_db),
                     current_user: User = Depends(get_current_user)) -> dict:
    ctx = _ctx(request, db, current_user)
    workspaces.update_branding(db, ctx, body.model_dump(exclude_unset=True, exclude_none=True))
    return _workspace_out(ctx)


@router.get("/workspaces/current/members")
def list_members(request: Request, db: Session = Depends(get_db),
                 current_user: User = Depends(get_current_user)) -> list[dict]:
    return workspaces.members(db, _ctx(request, db, current_user).workspace)


class RoleIn(BaseModel):
    role: str | None = None
    # sequence-permissions: an owner or manager may grant/revoke an sdr or
    # viewer member's ability to handle sequences, independently of a role
    # change. None of `role`/`can_manage_sequences` sent is a 422.
    can_manage_sequences: bool | None = None
    # 2-step verification step-up (see _step_up). No length constraint: a 422
    # would echo the code back (M-101).
    two_step_code: str | None = None
    two_step_method: str | None = None


def _step_up(request: Request, db: Session, ctx: workspaces.Context, code: str | None,
             method: str | None, action: str) -> None:
    """Giving another account standing access to this workspace's data, or
    raising what it may do, needs a current 2-step verification code when the
    person doing it has 2-step on (docs/features/two-step-verification.md):
    403 `two_step_required` without one. A personal API key cannot pass it.
    Nothing changes for a person without 2-step."""
    from app.api.two_step import to_http  # noqa: PLC0415
    from app.services import two_step  # noqa: PLC0415

    if (getattr(request.state, "auth_via", None) == "api_key"
            and two_step.is_enabled(db, ctx.actor.id)):
        raise HTTPException(status_code=403, detail={
            "error": two_step.API_KEY_REFUSED,
            "message": "Sign in to Vectorae to do this: an API key cannot pass 2-step "
                       "verification."})
    try:
        two_step.step_up(db, ctx.actor, method, code, action=action, request=request)
    except two_step.TwoStepError as exc:
        raise to_http(exc) from None


@router.patch("/workspaces/current/members/{user_id}")
def change_role(user_id: uuid.UUID, body: RoleIn, request: Request,
                db: Session = Depends(get_db),
                current_user: User = Depends(get_current_user)) -> list[dict]:
    if body.role is None and body.can_manage_sequences is None:
        raise HTTPException(status_code=422,
                            detail="send role and/or can_manage_sequences")
    ctx = _ctx(request, db, current_user)
    enforce_rate_limit(str(current_user.id), "workspace_role", "RATE_LIMIT_AI_ACTION")
    _step_up(request, db, ctx, body.two_step_code, body.two_step_method,
             "workspace_role_change")
    if body.role is not None:
        workspaces.set_role(db, ctx, user_id, body.role)
    if body.can_manage_sequences is not None:
        workspaces.set_sequence_permission(db, ctx, user_id, body.can_manage_sequences)
    return workspaces.members(db, ctx.workspace)


@router.delete("/workspaces/current/members/{user_id}", status_code=204)
def remove_member(user_id: uuid.UUID, request: Request, db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> Response:
    workspaces.remove_member(db, _ctx(request, db, current_user), user_id)
    return Response(status_code=204)


@router.get("/workspaces/current/invitations")
def list_invitations(request: Request, db: Session = Depends(get_db),
                     current_user: User = Depends(get_current_user)) -> list[dict]:
    ctx = _ctx(request, db, current_user)
    if ctx.role not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="Invitations need a manager or above.")
    return workspaces.invitations(db, ctx.workspace)


class InviteIn(BaseModel):
    email: str = Field(max_length=320)
    role: str = "sdr"
    two_step_code: str | None = None
    two_step_method: str | None = None


@router.post("/workspaces/current/invitations", status_code=201)
def create_invitation(body: InviteIn, request: Request, db: Session = Depends(get_db),
                      current_user: User = Depends(get_current_user)) -> dict:
    enforce_rate_limit(str(current_user.id), "workspace_invite", "RATE_LIMIT_AI_ACTION")
    ctx = _ctx(request, db, current_user)
    _step_up(request, db, ctx, body.two_step_code, body.two_step_method, "workspace_invite")
    invitation, token = workspaces.invite(db, ctx, body.email, body.role)
    # The link is returned to the inviter as well as emailed, so it can be
    # shared another way; accepting still requires the invitee's own login
    # with the invited address.
    return {"id": str(invitation.id), "email": invitation.email, "role": invitation.role,
            "expires_at": invitation.expires_at.isoformat(),
            "link": workspaces.invite_link(token)}


@router.delete("/workspaces/current/invitations/{invitation_id}", status_code=204)
def revoke_invitation(invitation_id: uuid.UUID, request: Request,
                      db: Session = Depends(get_db),
                      current_user: User = Depends(get_current_user)) -> Response:
    workspaces.revoke_invitation(db, _ctx(request, db, current_user), invitation_id)
    return Response(status_code=204)


class AcceptIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)


@router.post("/workspaces/invitations/accept")
def accept_invitation(body: AcceptIn, db: Session = Depends(get_db),
                      current_user: User = Depends(get_current_user)) -> dict:
    enforce_rate_limit(str(current_user.id), "workspace_accept", "RATE_LIMIT_AI_ACTION")
    return workspaces.accept(db, current_user, body.token)


# --------------------------------------------------------------------------
# White label
# --------------------------------------------------------------------------


@router.get("/workspaces/current/branding")
def get_branding(request: Request, db: Session = Depends(get_db),
                 current_user: User = Depends(get_current_user)) -> dict:
    return workspaces.branding_out(_ctx(request, db, current_user).workspace, private=True)


class BrandingIn(BaseModel):
    white_label_enabled: bool | None = None
    brand_name: str | None = Field(default=None, max_length=100)
    primary_color: str | None = Field(default=None, max_length=7)
    support_email: str | None = Field(default=None, max_length=320)
    custom_domain: str | None = Field(default=None, max_length=253)


@router.put("/workspaces/current/branding")
def update_branding(body: BrandingIn, request: Request, db: Session = Depends(get_db),
                    current_user: User = Depends(get_current_user)) -> dict:
    ctx = _ctx(request, db, current_user)
    ws = workspaces.update_branding(db, ctx, body.model_dump(exclude_unset=True))
    return workspaces.branding_out(ws, private=True)


@router.post("/workspaces/current/branding/logo", status_code=201)
async def upload_logo(request: Request, file: UploadFile = File(...),
                      db: Session = Depends(get_db),
                      current_user: User = Depends(get_current_user)) -> dict:
    ctx = _ctx(request, db, current_user)
    if ctx.role != "owner":
        raise HTTPException(status_code=403, detail="Changing branding needs the owner.")
    kind = _LOGO_TYPES.get(file.content_type or "")
    if kind is None:
        raise HTTPException(status_code=415, detail="logo must be PNG, JPEG or WebP")
    data = await file.read(_LOGO_MAX_BYTES + 1)
    if len(data) > _LOGO_MAX_BYTES:
        raise HTTPException(status_code=413, detail="logo must be 1 MB or smaller")
    ext, magic = kind
    # The declared type is the client's claim; the bytes are the truth. (SVG
    # is refused outright: it is script, served from the API's origin.)
    if not data.startswith(magic) or (ext == "webp" and data[8:12] != b"WEBP"):
        raise HTTPException(status_code=415, detail="the file is not the image type it claims")
    folder = Path(settings.media_dir) / "branding"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{ctx.workspace.id.hex}-{uuid.uuid4().hex[:8]}.{ext}"
    (folder / name).write_bytes(data)
    ctx.workspace.logo_url = f"{settings.public_base_url.rstrip('/')}/media/branding/{name}"
    db.commit()
    return workspaces.branding_out(ctx.workspace, private=True)


@router.post("/workspaces/current/domain/verify")
def verify_domain(request: Request, db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> dict:
    enforce_rate_limit(str(current_user.id), "domain_verify", "RATE_LIMIT_AI_ACTION")
    ctx = _ctx(request, db, current_user)
    # The service returns the full picture (status, both facts, what is
    # missing, both records); the branding payload carries the same fields,
    # so the result is one shape whichever the caller reads.
    result = workspaces.verify_domain(db, ctx)
    return {**workspaces.branding_out(ctx.workspace, private=True), **result}


@router.get("/branding")
def public_branding(host: str | None = None, db: Session = Depends(get_db)) -> dict:
    """No auth: the login page of a white-labelled domain needs its brand
    before anyone has signed in. Returns only what the page shows anyway."""
    return workspaces.branding_for_host(db, host)
