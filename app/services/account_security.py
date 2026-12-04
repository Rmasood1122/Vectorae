"""Account security view: where an account is signed in, and what happened to it.

docs/features/account-security-view.md. Three things live here so the REST
routes (app/api/account_security.py) stay thin and a later caller -- the
two-step verification work, a connector tool -- can reuse them:

  * sign-ins: auth_sessions rows grouped by FAMILY, so one sign-in is one
    item however many times its refresh token has rotated;
  * activity: the person's own security_audit_events, with a sentence per
    action and only allow-listed details;
  * the sign-in records login writes (note_sign_in, note_failed_sign_in),
    which never raise: a sign-in must not fail because the audit log did.

EVERY query here is filtered by the PERSON's own user id (R-C4). The caller
passes the signed-in person (request.state.actor), never a workspace owner.

Nothing here returns a session row id (the refresh token's `jti`), a token, a
hash or a scope. The family id IS returned: it is what "end this sign-in"
names, and by itself it cannot be turned into a token.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.rate_limiting import AUTH_WINDOW_SECONDS, client_ip
from app.db.models import AuthSession, OAuthClient, SecurityAuditEvent, User
from app.services import auth_sessions, security_audit
from app.services.device_label import device_label

logger = logging.getLogger(__name__)

# How much of a stored user agent is shown beside the parsed label.
USER_AGENT_SHOWN_CHARS = 160
CONNECTOR_NAME_MAX_CHARS = 100
DEFAULT_CONNECTOR_NAME = "Connected assistant"

EXPIRED = "expired"
ENDED = "ended"

# Why a sign-in is over, in words. A reason with no entry is shown as "Ended".
ENDED_LABELS: dict[str, str] = {
    auth_sessions.LOGOUT: "Signed out",
    auth_sessions.USER_REVOKED: "Signed out from the Security page",
    auth_sessions.USER_REVOKED_OTHERS: "Signed out by \"Sign out everywhere else\"",
    auth_sessions.REUSE_DETECTED: "Ended for safety: its sign-in token was used twice",
    auth_sessions.CONNECTOR_REVOKED: "Disconnected",
    "two_step_enabled": "Signed out when 2-step verification was switched on",
    "two_step_admin_reset": "Signed out by an administrator's 2-step verification reset",
    "password_changed": "Signed out by a password change",
    "password_reset": "Signed out by a password reset",
    EXPIRED: "Expired",
    ENDED: "Ended",
}

# FAILED SIGN-INS ARE COALESCED. /auth/login allows RATE_LIMIT_AUTH attempts
# per account per AUTH_WINDOW_SECONDS, but that limiter fails open when Redis
# errors (ERRORS.md ERR-D5), so the audit table carries its own bound: inside
# one window an account gets one row per client address, and at most
# FAILED_SIGN_IN_ROWS_PER_WINDOW rows in all. Every further failure adds to
# the `attempts` count of an existing row instead of inserting one.
FAILED_SIGN_IN_WINDOW_SECONDS = AUTH_WINDOW_SECONDS
FAILED_SIGN_IN_ROWS_PER_WINDOW = 5


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _iso(value: datetime | None) -> str | None:
    value = _aware(value)
    return value.isoformat() if value is not None else None


def access_token_lifetime_seconds() -> int:
    """How long an access token issued before a sign-in was ended can still
    be used. Access tokens are stateless; only the refresh is refused."""
    return int(settings.jwt_access_ttl_seconds)


def lifetime_words(seconds: int | None = None) -> str:
    """ "15 minutes" from the real setting, never a hard-coded figure."""
    seconds = access_token_lifetime_seconds() if seconds is None else int(seconds)
    if seconds < 120:
        return f"{seconds} seconds"
    minutes = seconds // 60
    return f"{minutes} minutes"


# --------------------------------------------------------------------------
# Sign-ins
# --------------------------------------------------------------------------


def _family_item(rows: list[AuthSession], *, current_family: uuid.UUID | None,
                 connector_names: dict[str, str], now: datetime) -> dict:
    rows = sorted(rows, key=lambda r: (_aware(r.created_at) or now, str(r.id)))
    newest = rows[-1]
    live = [r for r in rows
            if r.revoked_at is None and (_aware(r.expires_at) or now) > now]
    ended_at = None
    ended_reason = None
    if not live:
        stopped = [r for r in rows if r.revoked_at is not None
                   and r.revoked_reason != auth_sessions.ROTATED]
        lapsed = [r for r in rows if r.revoked_at is None]
        if stopped:
            last = max(stopped, key=lambda r: _aware(r.revoked_at))
            ended_at, ended_reason = last.revoked_at, last.revoked_reason or ENDED
        elif lapsed:
            ended_at, ended_reason = max(_aware(r.expires_at) for r in lapsed), EXPIRED
        else:
            ended_at, ended_reason = max(_aware(r.revoked_at) for r in rows), ENDED
    seen = [_aware(r.created_at) for r in rows if r.created_at is not None]
    seen += [_aware(r.last_used_at) for r in rows if r.last_used_at is not None]
    client_id = next((r.oauth_client_id for r in rows if r.oauth_client_id), None)
    agent = newest.user_agent or None
    return {
        "id": str(newest.family_id),
        "kind": "connector" if client_id else "sign_in",
        "connector_name": (connector_names.get(client_id, DEFAULT_CONNECTOR_NAME)
                           if client_id else None),
        "device": device_label(agent),
        "user_agent": agent[:USER_AGENT_SHOWN_CHARS] if agent else None,
        "ip": newest.ip or None,
        "first_seen_at": _iso(min(seen)) if seen else None,
        "last_active_at": _iso(max(seen)) if seen else None,
        "current": current_family is not None and newest.family_id == current_family,
        "active": bool(live),
        "ended_at": _iso(ended_at),
        "ended_reason": ended_reason,
        "ended_label": (ENDED_LABELS.get(ended_reason, ENDED_LABELS[ENDED])
                        if ended_reason else None),
    }


def list_sign_ins(db: Session, user_id: uuid.UUID, *, limit: int, offset: int = 0,
                  active_only: bool = False, current_family: uuid.UUID | None = None,
                  now: datetime | None = None) -> tuple[list[dict], int]:
    """One page of this user's sign-ins, newest first, and how many there are.

    Grouped by family in SQL so `limit` counts sign-ins, not refresh-token
    rotations. "Newest" is the family's latest row, i.e. the last time the
    sign-in was renewed.
    """
    now = now or _now()
    live = case((and_(AuthSession.revoked_at.is_(None), AuthSession.expires_at > now), 1),
                else_=0)
    latest = func.max(AuthSession.created_at)
    families = (select(AuthSession.family_id.label("family_id"), latest.label("latest"))
                .where(AuthSession.user_id == user_id)
                .group_by(AuthSession.family_id))
    if active_only:
        families = families.having(func.sum(live) > 0)
    total = int(db.execute(select(func.count()).select_from(families.subquery())).scalar_one())
    page = db.execute(families.order_by(latest.desc(), AuthSession.family_id)
                      .limit(limit).offset(offset)).all()
    order = [row.family_id for row in page]
    if not order:
        return [], total

    rows = db.execute(select(AuthSession).where(
        AuthSession.user_id == user_id, AuthSession.family_id.in_(order))).scalars().all()
    by_family: dict[uuid.UUID, list[AuthSession]] = {}
    for row in rows:
        by_family.setdefault(row.family_id, []).append(row)

    client_ids = {r.oauth_client_id for r in rows if r.oauth_client_id}
    names: dict[str, str] = {}
    if client_ids:
        for client_id, name in db.execute(
                select(OAuthClient.client_id, OAuthClient.client_name)
                .where(OAuthClient.client_id.in_(client_ids))).all():
            # client_name is whatever an anonymous registration typed
            # (RFC 7591): shown as text, cut to length, never trusted.
            cleaned = " ".join((name or "").split())[:CONNECTOR_NAME_MAX_CHARS]
            if cleaned:
                names[client_id] = cleaned
    return ([_family_item(by_family[family], current_family=current_family,
                          connector_names=names, now=now)
             for family in order if family in by_family], total)


def sign_in_state(db: Session, user_id: uuid.UUID, family_id: uuid.UUID,
                  now: datetime | None = None) -> dict | None:
    """One sign-in of this user (the same item list_sign_ins gives), or None
    when the family is not theirs -- which the route answers 404."""
    now = now or _now()
    rows = db.execute(select(AuthSession).where(
        AuthSession.user_id == user_id, AuthSession.family_id == family_id)).scalars().all()
    if not rows:
        return None
    return _family_item(list(rows), current_family=None, connector_names={}, now=now)


def live_sign_in(db: Session, user_id: uuid.UUID, family_id: uuid.UUID | None,
                 now: datetime | None = None) -> bool:
    """Is this one of the user's own web or app sign-ins, and LIVE right now
    (not signed out, not ended, not expired)?

    This is the test for "which sign-in is asking". Existing is not enough: a
    sign-in that was ended keeps a working access token until it expires
    (ACCESS-TOKEN LAG in app/api/account_security.py) and still holds its dead
    refresh token, so "the family exists" let an ended sign-in name itself and
    sign the live ones out. A connector is never the sign-in a person acts
    from."""
    if family_id is None:
        return False
    state = sign_in_state(db, user_id, family_id, now)
    return state is not None and state["active"] and state["kind"] == "sign_in"


# end_sign_in's answer when the caller's own sign-in cannot be shown to be live.
CALLER_UNKNOWN = "caller_unknown"


def end_sign_in(db: Session, person: User, family_id: uuid.UUID, *,
                acting_family_id: uuid.UUID | None,
                request: Request | None = None, now: datetime | None = None) -> dict | None:
    """End one of this person's sign-ins. None = not theirs (404).

    `acting_family_id` is the sign-in the request came from. Unless it is one
    of this person's own LIVE sign-ins (live_sign_in), nothing is ended and
    the answer is CALLER_UNKNOWN: a sign-in that has itself been ended must
    not be able to end the others one by one. The rule lives here, not in the
    route, so every caller gets it.

    Idempotent: ending a sign-in that is already over changes nothing, writes
    no second audit row and says "already_ended". Commits.
    """
    now = now or _now()
    state = sign_in_state(db, person.id, family_id, now)
    if state is None:
        return None
    is_current = acting_family_id is not None and acting_family_id == family_id
    if not state["active"]:
        return {"status": "already_ended", "kind": state["kind"], "current": is_current}
    if not live_sign_in(db, person.id, acting_family_id, now):
        return {"status": CALLER_UNKNOWN, "kind": state["kind"], "current": False}
    auth_sessions.revoke_family(db, family_id, auth_sessions.USER_REVOKED, now)
    security_audit.record(
        db, action=security_audit.AUTH_SESSION_REVOKED, request=request,
        user_id=person.id, target_type="auth_session_family", target_id=family_id,
        details={"current": bool(is_current), "connector": state["kind"] == "connector"})
    db.commit()
    return {"status": "revoked", "kind": state["kind"], "current": is_current}


def end_other_sign_ins(db: Session, person: User, keep_family_id: uuid.UUID, *,
                       request: Request | None = None, now: datetime | None = None) -> int:
    """End every sign-in of this person except `keep_family_id`, which must be
    one of their own LIVE sign-ins (live_sign_in) -- ValueError otherwise,
    before anything is ended. Connectors are sign-ins too and are ended with
    the rest. Commits."""
    now = now or _now()
    if not live_sign_in(db, person.id, keep_family_id, now):
        raise ValueError("keep_family_id is not a live sign-in of this person")
    ended = auth_sessions.revoke_other_families(
        db, person.id, keep_family_id, auth_sessions.USER_REVOKED_OTHERS, now)
    security_audit.record(
        db, action=security_audit.AUTH_OTHER_SESSIONS_REVOKED, request=request,
        user_id=person.id, target_type="auth_session_family", target_id=keep_family_id,
        details={"sign_ins_ended": ended})
    db.commit()
    return ended


# --------------------------------------------------------------------------
# Activity
# --------------------------------------------------------------------------


ACTOR_YOU = "you"
ACTOR_MEMBER = "member"
ACTOR_ADMIN = "admin"
ACTOR_SYSTEM = "system"


def _actor_kind(event: SecurityAuditEvent, person_id: uuid.UUID,
                admins: set[uuid.UUID], members: set[uuid.UUID]) -> str:
    """WHO did this, as far as the person may be told: you | member | admin |
    system. Decided from what the actor IS, never assumed:

      * no actor on the row            -> system (a scheduled job, a webhook);
      * the person themselves          -> you;
      * a member of the person's own
        workspace                      -> member -- unless the action is one
                                          only the admin panel can perform;
      * a Vectorae administrator       -> admin;
      * anyone else (a former member
        whose membership is gone)      -> member: the only other way an
                                          account's data is acted on.

    Only the kind is returned. The administrator's identity, address and
    device are never shown to the customer."""
    actor = event.user_id
    if actor is None:
        return ACTOR_SYSTEM
    if actor == person_id:
        return ACTOR_YOU
    admin_action = (event.action.startswith("admin.")
                    or event.action == security_audit.AUTH_TWO_STEP_ADMIN_RESET)
    if actor in admins and (admin_action or actor not in members):
        return ACTOR_ADMIN
    return ACTOR_MEMBER


def _actor_sets(db: Session, person_id: uuid.UUID,
                events: list[SecurityAuditEvent]) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """(administrators, members of the person's own workspaces) among the
    other people who appear as actors on these events. Two queries per page."""
    from app.db.models import Workspace, WorkspaceMember  # noqa: PLC0415

    others = {e.user_id for e in events if e.user_id is not None and e.user_id != person_id}
    if not others:
        return set(), set()
    admins = set(db.execute(select(User.id).where(
        User.id.in_(others), User.is_admin.is_(True))).scalars().all())
    members = set(db.execute(
        select(WorkspaceMember.user_id)
        .join(Workspace, Workspace.id == WorkspaceMember.workspace_id)
        .where(Workspace.owner_user_id == person_id,
               WorkspaceMember.user_id.in_(others))).scalars().all())
    return admins, members


def _activity_item(event: SecurityAuditEvent, person_id: uuid.UUID,
                   admins: set[uuid.UUID] | None = None,
                   members: set[uuid.UUID] | None = None) -> dict:
    # by_you: the person signed in and did it. Otherwise it happened TO their
    # data -- a workspace member acting on the owner's records, or a Vectorae
    # administrator -- and the owner is told that it happened and what KIND
    # of actor it was (`actor`), never that actor's address or device.
    by_you = event.user_id == person_id
    agent = event.user_agent if by_you else None
    return {
        "id": str(event.id),
        "action": event.action,
        "label": security_audit.label_for(event.action),
        "at": _iso(event.created_at),
        "by_you": by_you,
        "actor": _actor_kind(event, person_id, admins or set(), members or set()),
        "ip": (event.ip or None) if by_you else None,
        "device": device_label(agent) if by_you else None,
        "details": security_audit.safe_details(event.action, event.details_json),
    }


def list_activity(db: Session, person_id: uuid.UUID, *, limit: int,
                  offset: int = 0) -> tuple[list[dict], int]:
    """One page of this person's security events, newest first, and the total.

    Theirs = they were the ACTOR (user_id), or it was THEIR data
    (owner_user_id). So a workspace member sees what they did, including on
    the owner's records, and never the owner's or another member's events;
    the owner also sees what members did to the owner's data.
    """
    mine = or_(SecurityAuditEvent.user_id == person_id,
               SecurityAuditEvent.owner_user_id == person_id)
    total = int(db.execute(select(func.count(SecurityAuditEvent.id)).where(mine)).scalar_one())
    rows = db.execute(
        select(SecurityAuditEvent).where(mine)
        .order_by(SecurityAuditEvent.created_at.desc(), SecurityAuditEvent.id)
        .limit(limit).offset(offset)).scalars().all()
    admins, members = _actor_sets(db, person_id, list(rows))
    return [_activity_item(row, person_id, admins, members) for row in rows], total


# --------------------------------------------------------------------------
# What /auth/login records
# --------------------------------------------------------------------------


def note_sign_in(db: Session, user: User, request: Request | None,
                 family_id: uuid.UUID | None) -> None:
    """Record a successful sign-in. Never raises: the tokens are already
    issued and committed, and an audit failure must not undo a sign-in."""
    try:
        security_audit.record(
            db, action=security_audit.AUTH_SIGNED_IN, request=request, user_id=user.id,
            target_type="auth_session_family", target_id=family_id)
        db.commit()
    except Exception as exc:  # never fail a sign-in on the audit log
        db.rollback()
        # The type only: a database error's text carries the row's parameters
        # (IP, user agent), which must not reach the application log.
        logger.warning("security audit: could not record a sign-in (%s)", type(exc).__name__)


def note_failed_sign_in(db: Session, user: User | None, request: Request | None,
                        now: datetime | None = None) -> None:
    """Record a failed sign-in, coalesced (see FAILED_SIGN_IN_ROWS_PER_WINDOW).
    Never raises, and stores nothing of what was typed -- not the password,
    and for an unknown address not the address either.

    `user` is the account for a wrong password, or None for an address with
    no account. BOTH do the same work -- one read, one insert or update, one
    commit -- so the sign-in route's response time does not depend on whether
    the address has an account. The rows for unknown addresses name no
    account (user_id and owner_user_id are null), so they appear in nobody's
    activity, and they hold no address of any kind -- not the email typed, not
    the caller's IP or device: one count per window, nothing personal."""
    try:
        if user is None:
            request = None      # nothing about the caller is kept
        now = now or _now()
        since = now - timedelta(seconds=FAILED_SIGN_IN_WINDOW_SECONDS)
        user_id = user.id if user is not None else None
        whose = (SecurityAuditEvent.user_id == user_id if user_id is not None
                 else SecurityAuditEvent.user_id.is_(None))
        recent = db.execute(
            select(SecurityAuditEvent).where(
                whose,
                SecurityAuditEvent.action == security_audit.AUTH_SIGN_IN_FAILED,
                SecurityAuditEvent.created_at >= since)
            .order_by(SecurityAuditEvent.created_at.desc())
            .limit(FAILED_SIGN_IN_ROWS_PER_WINDOW)).scalars().all()
        ip = ((client_ip(request) or "")[:64] or None) if request is not None else None
        row = next((r for r in recent if r.ip == ip), None)
        if row is None and len(recent) >= FAILED_SIGN_IN_ROWS_PER_WINDOW:
            row = recent[0]
        if row is None:
            event = security_audit.record(
                db, action=security_audit.AUTH_SIGN_IN_FAILED, request=request,
                user_id=user_id, target_type="user" if user_id is not None else None,
                target_id=user_id, details={"attempts": 1})
            event.created_at = now
        else:
            details = dict(row.details_json or {})
            details["attempts"] = int(details.get("attempts") or 1) + 1
            details["last_attempt_at"] = now.isoformat()
            if row.ip != ip:
                # Folded in from an address this row does not name.
                details["more_addresses"] = True
            row.details_json = details      # reassigned: JSON is not mutation-tracked
        db.commit()
    except Exception as exc:  # never turn a 401 into a 500
        db.rollback()
        logger.warning("security audit: could not record a failed sign-in (%s)",
                       type(exc).__name__)
