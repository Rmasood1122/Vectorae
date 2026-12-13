"""Workspaces: membership, invitations, approvals and white label (Feature Group 8).

See Workspace in app/db/models.py for the data model: a workspace IS its
owner's data, and members act on it.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import escape

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_logger
from app.db.models import User, Workspace, WorkspaceInvitation, WorkspaceMember
from app.services import rbac

logger = get_logger("services.workspaces")

INVITE_TTL = timedelta(days=7)
HEADER = "X-Workspace-Id"
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DOMAIN = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
VERIFY_PREFIX = "_leadpilot-verify"


@dataclass
class Context:
    workspace: Workspace
    role: str
    actor: User
    # Owner/manager always; an sdr or viewer only with an explicit grant
    # (WorkspaceMember.can_manage_sequences). Computed here so every caller
    # -- rbac.enforce, the sequences routes, the MCP tools -- reads one
    # already-combined answer instead of re-deriving it from role each time.
    can_manage_sequences: bool = True


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (slug or "workspace")[:40]


# --------------------------------------------------------------------------
# Membership
# --------------------------------------------------------------------------


def personal_workspace(db: Session, user: User) -> Workspace:
    """The workspace `user` owns, created on first use."""
    ws = db.execute(select(Workspace).where(Workspace.owner_user_id == user.id)
                    ).scalar_one_or_none()
    if ws is not None:
        return ws
    base = _slugify(user.email.split("@", 1)[0])
    slug = base
    while db.execute(select(Workspace.id).where(Workspace.slug == slug)).first():
        slug = f"{base}-{secrets.token_hex(3)}"
    ws = Workspace(name=f"{user.email.split('@', 1)[0]}'s workspace", slug=slug,
                   owner_user_id=user.id)
    db.add(ws)
    db.flush()
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="owner"))
    db.commit()
    db.refresh(ws)
    return ws


def role_in(db: Session, workspace_id, user_id) -> str | None:
    return db.execute(select(WorkspaceMember.role).where(
        WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id)
    ).scalar_one_or_none()


def _can_manage_sequences(role: str, member: WorkspaceMember | None) -> bool:
    return role in ("owner", "manager") or bool(member and member.can_manage_sequences)


def resolve(db: Session, actor: User, workspace_id: str | None) -> Context:
    """The workspace named by the X-Workspace-Id header (the actor's own
    when absent), or 404 -- a workspace you are not in does not exist."""
    if not workspace_id:
        return Context(personal_workspace(db, actor), "owner", actor, True)
    try:
        wid = uuid.UUID(str(workspace_id))
    except ValueError as exc:
        logger.warning("workspace_resolution_invalid_uuid", workspace_id=workspace_id)
        raise HTTPException(status_code=400, detail="invalid X-Workspace-Id") from exc

    try:
        ws = db.get(Workspace, wid)
    except Exception as exc:
        logger.error("workspace_get_failed", workspace_id=str(wid),
                    error=str(exc), error_type=type(exc).__name__)
        raise HTTPException(status_code=500, detail="workspace lookup error") from exc

    if ws is None:
        logger.debug("workspace_not_found", workspace_id=str(wid), actor_id=str(actor.id))
        raise HTTPException(status_code=404, detail="workspace not found")

    try:
        member = db.execute(select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == wid, WorkspaceMember.user_id == actor.id)
        ).scalar_one_or_none()
    except Exception as exc:
        logger.error("workspace_role_lookup_failed", workspace_id=str(wid),
                    actor_id=str(actor.id), error=str(exc), error_type=type(exc).__name__)
        raise HTTPException(status_code=500, detail="role lookup error") from exc

    if member is None:
        logger.debug("workspace_member_not_found", workspace_id=str(wid), actor_id=str(actor.id))
        raise HTTPException(status_code=404, detail="workspace not found")

    return Context(ws, member.role, actor, _can_manage_sequences(member.role, member))


def context_for_request(request: Request, db: Session, actor: User) -> Context:
    return resolve(db, actor, request.headers.get(HEADER))


def memberships(db: Session, user: User) -> list[dict]:
    personal_workspace(db, user)
    rows = db.execute(
        select(Workspace, WorkspaceMember.role)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == user.id)
        .order_by(WorkspaceMember.created_at)
    ).all()
    return [{"id": str(ws.id), "name": ws.name, "slug": ws.slug, "role": role,
             "is_personal": ws.owner_user_id == user.id,
             "brand_name": ws.brand_name if ws.white_label_enabled else None}
            for ws, role in rows]


def members(db: Session, ws: Workspace) -> list[dict]:
    rows = db.execute(
        select(WorkspaceMember, User.email)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == ws.id)
        .order_by(WorkspaceMember.created_at)
    ).all()
    return [{"user_id": str(m.user_id), "email": email, "role": m.role,
             "joined_at": m.created_at.isoformat() if m.created_at else None,
             # True for owner/manager regardless of the stored column (their
             # role alone already grants it); the column only matters, and is
             # only editable, for an sdr or viewer (sequence-permissions).
             "can_manage_sequences": _can_manage_sequences(m.role, m)}
            for m, email in rows]


def approvers(db: Session, ws: Workspace) -> list[uuid.UUID]:
    return list(db.execute(select(WorkspaceMember.user_id).where(
        WorkspaceMember.workspace_id == ws.id,
        WorkspaceMember.role.in_(["owner", "manager"]))).scalars())


def _require(ctx: Context, minimum: str, what: str) -> None:
    if not rbac.at_least(ctx.role, minimum):
        raise HTTPException(status_code=403, detail=f"{what} needs a {minimum} or above.")


def _may_manage(ctx: Context, target_role: str) -> bool:
    """Owners manage anyone but the owner; managers manage SDRs and viewers."""
    if target_role == "owner":
        return False
    if ctx.role == "owner":
        return True
    return ctx.role == "manager" and target_role in ("sdr", "viewer")


def set_role(db: Session, ctx: Context, user_id, role: str) -> None:
    if role not in ("manager", "sdr", "viewer"):
        raise HTTPException(status_code=422, detail="role must be manager, sdr or viewer")
    member = db.execute(select(WorkspaceMember).where(
        WorkspaceMember.workspace_id == ctx.workspace.id,
        WorkspaceMember.user_id == uuid.UUID(str(user_id)))).scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=404, detail="member not found")
    if not (_may_manage(ctx, member.role) and _may_manage(ctx, role)):
        raise HTTPException(status_code=403, detail="You cannot give or change that role.")
    member.role = role
    db.commit()


def set_sequence_permission(db: Session, ctx: Context, user_id, can_manage: bool) -> None:
    """Grant or revoke one sdr/viewer member's ability to handle sequences
    (sequence-permissions). Owner and manager always have it through their
    role; the column is irrelevant for them, so changing it there is refused
    rather than silently doing nothing."""
    member = db.execute(select(WorkspaceMember).where(
        WorkspaceMember.workspace_id == ctx.workspace.id,
        WorkspaceMember.user_id == uuid.UUID(str(user_id)))).scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=404, detail="member not found")
    if not _may_manage(ctx, member.role):
        raise HTTPException(status_code=403,
                            detail="You cannot change that member's permissions.")
    if member.role in ("owner", "manager"):
        raise HTTPException(status_code=409, detail={
            "error": "sequence_permission_not_applicable",
            "message": f"{member.role.capitalize()}s can already handle sequences; "
                       "there is nothing to grant or revoke."})
    member.can_manage_sequences = bool(can_manage)
    db.commit()


def remove_member(db: Session, ctx: Context, user_id) -> None:
    uid = uuid.UUID(str(user_id))
    member = db.execute(select(WorkspaceMember).where(
        WorkspaceMember.workspace_id == ctx.workspace.id, WorkspaceMember.user_id == uid)
    ).scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=404, detail="member not found")
    leaving = uid == ctx.actor.id
    if member.role == "owner":
        raise HTTPException(status_code=403, detail="The owner cannot be removed.")
    if not leaving and not _may_manage(ctx, member.role):
        raise HTTPException(status_code=403, detail="You cannot remove that member.")
    db.delete(member)
    db.commit()


# --------------------------------------------------------------------------
# Invitations
# --------------------------------------------------------------------------


def invite(db: Session, ctx: Context, email: str, role: str) -> tuple[WorkspaceInvitation, str]:
    email = (email or "").strip().lower()
    if not _EMAIL.match(email):
        raise HTTPException(status_code=422, detail="enter a valid email address")
    if role not in ("manager", "sdr", "viewer"):
        raise HTTPException(status_code=422, detail="role must be manager, sdr or viewer")
    _require(ctx, "manager", "Inviting people")
    if not _may_manage(ctx, role):
        raise HTTPException(status_code=403, detail="Only the owner can invite managers.")
    existing_user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if existing_user is not None and role_in(db, ctx.workspace.id, existing_user.id):
        raise HTTPException(status_code=409, detail="already a member of this workspace")
    for pending in db.execute(select(WorkspaceInvitation).where(
            WorkspaceInvitation.workspace_id == ctx.workspace.id,
            WorkspaceInvitation.email == email,
            WorkspaceInvitation.accepted_at.is_(None),
            WorkspaceInvitation.revoked_at.is_(None))).scalars():
        pending.revoked_at = _now()   # a re-invite replaces the old link
    token = secrets.token_urlsafe(32)
    invitation = WorkspaceInvitation(workspace_id=ctx.workspace.id, email=email, role=role,
                                     token_hash=_hash(token), invited_by_user_id=ctx.actor.id,
                                     expires_at=_now() + INVITE_TTL)
    db.add(invitation)
    db.commit()
    db.refresh(invitation)
    _send_invite(ctx, email, role, token)
    return invitation, token


def invite_link(token: str) -> str:
    return f"{settings.frontend_url.rstrip('/')}/invite?token={token}"


def _send_invite(ctx: Context, email: str, role: str, token: str) -> None:
    from app.services.email_sender import send_email  # noqa: PLC0415

    brand = (ctx.workspace.brand_name if ctx.workspace.white_label_enabled else None) \
        or "Vectorae"
    link = invite_link(token)
    subject = f"{ctx.actor.email} invited you to {ctx.workspace.name} on {brand}"
    text = (f"{ctx.actor.email} invited you to join {ctx.workspace.name} as {role}.\n\n"
            f"Accept: {link}\n\nThe link expires in 7 days.")
    html = (f"<p>{escape(ctx.actor.email)} invited you to join "
            f"<strong>{escape(ctx.workspace.name)}</strong> as {escape(role)}.</p>"
            f'<p><a href="{escape(link)}">Accept the invitation</a></p>'
            "<p>The link expires in 7 days.</p>")
    try:
        send_email(to=email, subject=subject, html=html, text=text)
    except Exception as exc:  # noqa: BLE001 -- the invitation stands; it can be resent
        # No address (R-S5) and no traceback: an unexpected exception's text
        # is not ours to vouch for.
        logger.error("could not email the invitation for workspace %s: %s",
                     ctx.workspace.id, type(exc).__name__)


def invitations(db: Session, ws: Workspace) -> list[dict]:
    rows = db.execute(select(WorkspaceInvitation).where(
        WorkspaceInvitation.workspace_id == ws.id, WorkspaceInvitation.accepted_at.is_(None),
        WorkspaceInvitation.revoked_at.is_(None)).order_by(WorkspaceInvitation.created_at)
    ).scalars().all()
    now = _now()
    return [{"id": str(i.id), "email": i.email, "role": i.role,
             "expires_at": i.expires_at.isoformat(), "expired": _aware(i.expires_at) < now}
            for i in rows]


def revoke_invitation(db: Session, ctx: Context, invitation_id) -> None:
    _require(ctx, "manager", "Revoking invitations")
    inv = db.get(WorkspaceInvitation, uuid.UUID(str(invitation_id)))
    if inv is None or inv.workspace_id != ctx.workspace.id:
        raise HTTPException(status_code=404, detail="invitation not found")
    inv.revoked_at = _now()
    db.commit()


def accept(db: Session, actor: User, token: str) -> dict:
    inv = db.execute(select(WorkspaceInvitation).where(
        WorkspaceInvitation.token_hash == _hash(token or ""))).scalar_one_or_none()
    if inv is None or inv.revoked_at is not None:
        raise HTTPException(status_code=404, detail="invitation not found")
    if inv.accepted_at is not None:
        raise HTTPException(status_code=409, detail="invitation already used")
    if _aware(inv.expires_at) < _now():
        raise HTTPException(status_code=410, detail="invitation expired -- ask for a new one")
    if actor.email.strip().lower() != inv.email:
        raise HTTPException(status_code=403,
                            detail="This invitation was sent to a different email address.")
    if role_in(db, inv.workspace_id, actor.id) is None:
        db.add(WorkspaceMember(workspace_id=inv.workspace_id, user_id=actor.id, role=inv.role,
                               invited_by_user_id=inv.invited_by_user_id))
    inv.accepted_at = _now()
    db.commit()
    ws = db.get(Workspace, inv.workspace_id)
    return {"workspace_id": str(ws.id), "name": ws.name, "role": inv.role}


# --------------------------------------------------------------------------
# White label
# --------------------------------------------------------------------------


def default_branding() -> dict:
    return {"white_label": False, "brand_name": "Vectorae", "logo_url": None,
            "primary_color": None, "support_email": None}


def branding_out(ws: Workspace, *, private: bool = False) -> dict:
    out = {
        "white_label": bool(ws.white_label_enabled),
        "brand_name": ws.brand_name or ("Vectorae" if not ws.white_label_enabled else ws.name),
        "logo_url": ws.logo_url, "primary_color": ws.primary_color,
        "support_email": ws.support_email,
    }
    if private:
        base = settings.white_label_base_domain
        status = domain_status(ws)
        out.update({
            "subdomain": f"{ws.slug}.{base}" if base else None,
            "custom_domain": ws.custom_domain,
            # `domain_verified` is OWNERSHIP and nothing more. A branded link
            # loads on `domain_live`, which needs routing too.
            "domain_verified": ws.domain_verified_at is not None,
            "domain_routing_verified": ws.domain_routing_verified_at is not None,
            "domain_status": status,
            "domain_live": status == STATUS_LIVE,
            "domain_problem": _PROBLEMS.get(status, ""),
            "domain_records": domain_records(ws),
            # Kept for clients written against the old shape; both are now
            # also in `domain_records`, which is what the UI should read.
            "verification_record": ({"type": "TXT",
                                     "name": f"{VERIFY_PREFIX}.{ws.custom_domain}",
                                     "value": ws.domain_verification_token}
                                    if ws.custom_domain else None),
            "cname_target": settings.white_label_cname_target or None,
            "approval_required": bool(ws.approval_required),
        })
    return out


def update_branding(db: Session, ctx: Context, changes: dict) -> Workspace:
    from app.services import system_settings  # noqa: PLC0415

    _require(ctx, "owner", "Changing branding")
    ws = ctx.workspace
    if changes.get("white_label_enabled") and not system_settings.get(db, "white_label_allowed"):
        raise HTTPException(status_code=403, detail="White label is disabled on this deployment.")
    if "primary_color" in changes and changes["primary_color"] is not None \
            and not _HEX.match(changes["primary_color"]):
        raise HTTPException(status_code=422, detail="primary_color must look like #1d4ed8")
    if changes.get("support_email") and not _EMAIL.match(changes["support_email"]):
        raise HTTPException(status_code=422, detail="support_email is not a valid address")
    if "custom_domain" in changes:
        domain = (changes["custom_domain"] or "").strip().lower().rstrip(".") or None
        if domain is not None and not _DOMAIN.match(domain):
            raise HTTPException(status_code=422, detail="custom_domain must be a hostname "
                                                        "like app.youragency.com")
        if domain != ws.custom_domain:
            taken = domain and db.execute(select(Workspace.id).where(
                Workspace.custom_domain == domain, Workspace.id != ws.id)).first()
            if taken:
                raise HTTPException(status_code=409, detail="that domain is already in use")
            ws.custom_domain = domain
            ws.domain_verified_at = None
            ws.domain_routing_verified_at = None
            ws.domain_verification_token = secrets.token_hex(16) if domain else None
    for key in ("white_label_enabled", "brand_name", "primary_color", "support_email", "name",
                "approval_required"):
        if key in changes:
            value = changes[key]
            setattr(ws, key, value.strip() if isinstance(value, str) else value)
    db.commit()
    db.refresh(ws)
    return ws


def _txt_records(name: str) -> list[str]:
    """Factory tests monkeypatch."""
    import dns.resolver  # noqa: PLC0415

    answers = dns.resolver.resolve(name, "TXT", lifetime=5)
    return [b"".join(r.strings).decode(errors="replace") for r in answers]


def _cname(name: str) -> str | None:
    import dns.resolver  # noqa: PLC0415

    answers = dns.resolver.resolve(name, "CNAME", lifetime=5)
    return str(answers[0].target).rstrip(".").lower() if answers else None


def _a_records(name: str) -> set[str]:
    """Factory tests monkeypatch."""
    import dns.resolver  # noqa: PLC0415

    answers = dns.resolver.resolve(name, "A", lifetime=5)
    return {r.address for r in answers}


# Domain status values, most-broken first. `live` is the only one a branded
# link loads on.
STATUS_NO_DOMAIN = "no_domain"
STATUS_NOT_CONFIGURED = "not_configured"
STATUS_PENDING = "pending"
STATUS_OWNERSHIP_ONLY = "ownership_only"
STATUS_ROUTING_ONLY = "routing_only"
STATUS_LIVE = "live"

_PROBLEMS = {
    STATUS_NO_DOMAIN: "No custom domain is set.",
    STATUS_NOT_CONFIGURED: ("This deployment has no branded-link target configured "
                            "(WHITE_LABEL_CNAME_TARGET), so there is no address to "
                            "point a domain at yet. An administrator sets it before "
                            "any branded link can work."),
    STATUS_PENDING: ("Neither record is visible yet. Add both, then verify. DNS can "
                     "take up to an hour to publish."),
    STATUS_OWNERSHIP_ONLY: ("Ownership is proven, but the hostname does not point at "
                            "us yet, so the link cannot load. Add the CNAME record."),
    STATUS_ROUTING_ONLY: ("The hostname points at us, but ownership is not proven "
                          "yet. Add the TXT record."),
    STATUS_LIVE: "",
}


def domain_records(ws: Workspace) -> list[dict]:
    """BOTH DNS records a branded domain needs, always, with what each is for.

    Returned whatever the current status, because the single worst thing the
    old flow did was HIDE the instructions the moment ownership passed: a
    customer saw "verified", stopped, and the link never loaded. A record is
    marked `ok` once its own check has passed; it is never dropped.

    The routing record is omitted only when this deployment has no target to
    point at -- asking a customer to CNAME a domain at nothing is worse than
    saying the feature is not set up here.
    """
    if not ws.custom_domain:
        return []
    records = [{
        "purpose": "ownership",
        "type": "TXT",
        "name": f"{VERIFY_PREFIX}.{ws.custom_domain}",
        "value": ws.domain_verification_token,
        "why": "Proves you control the domain. It does not route any traffic.",
        "ok": ws.domain_verified_at is not None,
    }]
    target = (settings.white_label_cname_target or "").rstrip(".").lower()
    if target:
        records.append({
            "purpose": "routing",
            "type": "CNAME",
            "name": ws.custom_domain,
            "value": target,
            "why": "Points the hostname at us. Without it the link cannot load, "
                   "however well ownership is proven.",
            "ok": ws.domain_routing_verified_at is not None,
        })
    return records


def domain_status(ws: Workspace) -> str:
    if not ws.custom_domain:
        return STATUS_NO_DOMAIN
    if not (settings.white_label_cname_target or "").strip():
        return STATUS_NOT_CONFIGURED
    owned = ws.domain_verified_at is not None
    routed = ws.domain_routing_verified_at is not None
    if owned and routed:
        return STATUS_LIVE
    if owned:
        return STATUS_OWNERSHIP_ONLY
    if routed:
        return STATUS_ROUTING_ONLY
    return STATUS_PENDING


def _ownership_ok(ws: Workspace) -> bool:
    try:
        return ws.domain_verification_token in _txt_records(
            f"{VERIFY_PREFIX}.{ws.custom_domain}")
    except Exception:  # noqa: BLE001 -- NXDOMAIN, timeout: simply not proven yet
        return False


def _routing_ok(ws: Workspace) -> bool:
    """Whether the hostname actually resolves to this deployment.

    A CNAME is the answer we want and the one we ask for. Where a DNS
    provider flattens it (an ALIAS/ANAME at an apex, or Cloudflare), there is
    no CNAME to read, so the host's own A records are compared with the
    target's. A host behind a proxy that answers with the PROXY's addresses
    cannot be proven this way and reads as not routed -- which is honest: we
    cannot see that traffic reaches us, so we do not claim it does.
    """
    target = (settings.white_label_cname_target or "").rstrip(".").lower()
    if not target:
        return False
    try:
        if _cname(ws.custom_domain) == target:
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        ours = _a_records(target)
        return bool(ours) and bool(_a_records(ws.custom_domain) & ours)
    except Exception:  # noqa: BLE001
        return False


def verify_domain(db: Session, ctx: Context) -> dict:
    """Check OWNERSHIP and ROUTING separately and record each.

    These were one boolean OR-ed together, and that is the whole defect: a
    TXT record alone set `domain_verified_at`, the UI printed "verified" and
    hid the instructions, and the branded link never loaded because nothing
    pointed at us. They answer different questions and are stored in
    different columns (migration 0130); a domain is served only when both
    hold.

    Neither is ever cleared by a failed check here: DNS is the customer's and
    a timeout is not evidence that a record was withdrawn. `update_branding`
    clears both when the domain itself changes, which is the only event that
    actually invalidates them.
    """
    _require(ctx, "owner", "Verifying a domain")
    ws = ctx.workspace
    if not ws.custom_domain:
        raise HTTPException(status_code=409, detail="set a custom domain first")

    if _ownership_ok(ws):
        ws.domain_verified_at = ws.domain_verified_at or _now()
    if _routing_ok(ws):
        ws.domain_routing_verified_at = ws.domain_routing_verified_at or _now()
    db.commit()

    status = domain_status(ws)
    if status != STATUS_LIVE:
        logger.info("workspace domain not live", workspace_id=str(ws.id),
                    domain_status=status)
    return {
        "status": status,
        "live": status == STATUS_LIVE,
        # Kept so an existing client reading `verified` is not silently
        # broken -- but it now means OWNERSHIP, which is all it ever proved.
        "verified": ws.domain_verified_at is not None,
        "ownership_verified": ws.domain_verified_at is not None,
        "routing_verified": ws.domain_routing_verified_at is not None,
        "problem": _PROBLEMS.get(status, ""),
        "records": domain_records(ws),
    }


def branding_for_host(db: Session, host: str | None) -> dict:
    """Public: the branding a visitor to `host` should see."""
    host = (host or "").split(":", 1)[0].strip().lower().rstrip(".")
    ws = None
    base = (settings.white_label_base_domain or "").lower()
    if host and base and host.endswith("." + base):
        ws = db.execute(select(Workspace).where(
            Workspace.slug == host[: -len(base) - 1])).scalar_one_or_none()
    elif host:
        # BOTH facts, not just ownership: a request can only arrive here at
        # all if the hostname routes to us, so serving a branded page for a
        # domain we never saw route is answering for a host we cannot show
        # belongs here.
        ws = db.execute(select(Workspace).where(
            Workspace.custom_domain == host,
            Workspace.domain_verified_at.isnot(None),
            Workspace.domain_routing_verified_at.isnot(None))
        ).scalar_one_or_none()
    if ws is None or not ws.white_label_enabled:
        return default_branding()
    return branding_out(ws)
