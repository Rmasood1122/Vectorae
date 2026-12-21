"""Billing holds: stop charging one account while it keeps working
(docs/features/billing-hold.md).

An administrator presses one button and the account stops being charged, but
keeps every bit of the product for a window (30 days by default). That is a
different thing from `users.is_suspended`, which blocks sign-in
(`app/api/deps.py` require_admin) -- a hold deliberately never touches it.

TWO THINGS THIS MODULE IS CAREFUL ABOUT

1. Stripe is the source of truth for money, not this table. For a monthly or
   annual tier the charge is raised BY STRIPE, so a local flag alone stops
   nothing: the card keeps being debited. The hold therefore calls
   `pause_collection` (behaviour `void`, which leaves the subscription ACTIVE
   so plan entitlements survive) and records whether Stripe accepted it. When
   it did not, `stripe_paused` stays False, `stripe_error` says why, and every
   answer carries `still_charging: True`. Never report a hold as "payment
   stopped" while that is set.

2. A held pay-per-meeting charge is DEFERRED, not forgiven. `billing._charge_one`
   leaves the row `pending`, so it is charged after the hold is released.
   Waiving it would lose the money for good, because `charge_due_meetings`
   only ever selects `pending` rows.
"""
from __future__ import annotations

import datetime as dt
import uuid

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import BillingHold, BillingSubscription, User
from app.integrations import stripe_billing
from app.services import security_audit

logger = get_logger("services.billing_hold")

AUDIT_PLACED = "admin.billing_hold_placed"
AUDIT_RELEASED = "admin.billing_hold_released"
AUDIT_EXPIRED = "admin.billing_hold_expired"

# How long an account keeps working unpaid when nobody says otherwise. The
# founder's rule: "stop payment ... and keep account working for a month".
DEFAULT_HOLD_DAYS = 30
MAX_HOLD_DAYS = 365

# What the sweep does when the window closes. `notify` is the default on
# purpose: ending a customer's access is irreversible from their point of view
# (R-S8), so it is opt-in per hold rather than something a sweep decides.
EXPIRY_NOTIFY = "notify"
EXPIRY_SUSPEND = "suspend"
EXPIRY_ACTIONS = (EXPIRY_NOTIFY, EXPIRY_SUSPEND)

REASON_MAX = 500


class UnknownAccount(Exception):
    """No account has this id (or the id is not a UUID)."""


class AlreadyHeld(Exception):
    """This account already has a live hold; release it before placing another."""

    def __init__(self, hold: BillingHold):
        self.hold = hold
        self.message = (
            "Not changed: this account is already on a billing hold until "
            f"{hold.access_until:%Y-%m-%d}. Release that hold before placing another.")
        super().__init__(self.message)


class NoHold(Exception):
    """Release was asked for an account that is not on hold."""


class InvalidExpiryAction(Exception):
    """on_expiry was neither `notify` nor `suspend`."""

    def __init__(self, value: str):
        self.value = value
        self.message = (f"Unknown expiry action {value!r}. Use "
                        f"{EXPIRY_NOTIFY!r} (leave the account alone and report it) "
                        f"or {EXPIRY_SUSPEND!r}.")
        super().__init__(self.message)


class InvalidWindow(Exception):
    """days was not between 1 and MAX_HOLD_DAYS."""

    def __init__(self, days):
        self.days = days
        self.message = (f"A hold must run for 1 to {MAX_HOLD_DAYS} days, not {days!r}.")
        super().__init__(self.message)


class ReasonRequired(Exception):
    """A hold is a money decision; it is recorded with a reason or not at all."""

    message = "Give a reason for the hold: it is kept as the record of why charging stopped."


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _aware(value: dt.datetime | None) -> dt.datetime | None:
    """SQLite gives naive datetimes back; compare in UTC either way."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def _account(db: Session, user_id) -> User:
    # A UUID, not the path string: a malformed id is "no such account".
    try:
        key = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
    except (ValueError, AttributeError, TypeError):
        raise UnknownAccount(str(user_id)) from None
    user = db.get(User, key)
    if user is None:
        raise UnknownAccount(str(user_id))
    return user


def active_hold(db: Session, user_id) -> BillingHold | None:
    """The account's live hold, expired or not. None when it has none.

    Deliberately includes an EXPIRED hold: the window having passed does not
    release it, and an operator still needs to see it and decide.
    """
    return db.execute(
        select(BillingHold)
        .where(BillingHold.user_id == user_id, BillingHold.released_at.is_(None))
        .order_by(BillingHold.created_at.desc())
    ).scalars().first()


def is_on_hold(db: Session, user_id, now: dt.datetime | None = None) -> bool:
    """Is charging stopped for this account right now?

    False once the window has passed, whatever the expiry sweep has done --
    so a sweep that has not run yet cannot keep an account free for ever.
    """
    hold = active_hold(db, user_id)
    if hold is None:
        return False
    return (now or _now()) <= _aware(hold.access_until)


def live_for(db: Session, user_ids, now: dt.datetime | None = None) -> dict[str, dict]:
    """One query for a page of accounts, keyed by `str(user_id)`.

    Exists so Admin > Users can show the column without a query per row
    (M-97's neighbourhood: a list screen must not fan out per row).
    """
    ids = [u for u in user_ids if u is not None]
    if not ids:
        return {}
    moment = now or _now()
    rows = db.execute(
        select(BillingHold)
        .where(BillingHold.user_id.in_(ids), BillingHold.released_at.is_(None))
        .order_by(BillingHold.created_at.desc())
    ).scalars().all()
    out: dict[str, dict] = {}
    for hold in rows:
        key = str(hold.user_id)
        if key in out:        # newest wins; the index allows only one anyway
            continue
        until = _aware(hold.access_until)
        out[key] = {
            "hold_id": str(hold.id),
            "reason": hold.reason,
            "access_until": until.isoformat(),
            "on_expiry": hold.on_expiry,
            "charging_stopped": moment <= until,
            "expired": hold.expired_at is not None,
            "stripe_paused": bool(hold.stripe_paused),
            # True = Stripe refused the pause, so the card is STILL being
            # charged. The screen must say so (see the spec).
            "still_charging": bool(hold.stripe_error) and not hold.stripe_paused,
            "stripe_error": hold.stripe_error,
        }
    return out


def _subscription(db: Session, user_id) -> BillingSubscription | None:
    return db.execute(
        select(BillingSubscription).where(BillingSubscription.user_id == user_id)
    ).scalars().first()


def _pause_in_stripe(sub: BillingSubscription | None) -> tuple[bool, str | None, bool]:
    """(paused, error, still_charging).

    still_charging is the operator-facing fact: True only when Stripe WAS
    collecting and we failed to stop it. An account with no subscription, or a
    stub one, is not being charged at all, so nothing is still running.
    """
    if sub is None or not sub.stripe_subscription_id or sub.is_stub:
        return False, None, False
    try:
        stripe_billing.pause_collection(sub.stripe_subscription_id)
    except Exception as exc:  # noqa: BLE001 -- any failure means the card is live
        detail = f"{type(exc).__name__}: {exc}"[:REASON_MAX]
        logger.error("billing_hold.stripe_pause_failed subscription=%s error=%s",
                     sub.stripe_subscription_id, detail)
        return False, detail, True
    return True, None, False


def _resume_in_stripe(sub: BillingSubscription | None) -> tuple[bool, str | None]:
    if sub is None or not sub.stripe_subscription_id or sub.is_stub:
        return False, None
    try:
        stripe_billing.resume_collection(sub.stripe_subscription_id)
    except Exception as exc:  # noqa: BLE001
        detail = f"{type(exc).__name__}: {exc}"[:REASON_MAX]
        logger.error("billing_hold.stripe_resume_failed subscription=%s error=%s",
                     sub.stripe_subscription_id, detail)
        return False, detail
    return True, None


def _out(hold: BillingHold, *, status: str, still_charging: bool,
         stripe_error: str | None = None) -> dict:
    return {
        "status": status,
        "user_id": str(hold.user_id),
        "hold_id": str(hold.id),
        "access_until": _aware(hold.access_until).isoformat(),
        "on_expiry": hold.on_expiry,
        "stripe_paused": bool(hold.stripe_paused),
        # True means the money did NOT stop. Surface it; never swallow it.
        "still_charging": still_charging,
        "stripe_error": stripe_error if stripe_error is not None else hold.stripe_error,
    }


def place(db: Session, user_id, admin: User, *, reason: str,
          days: int = DEFAULT_HOLD_DAYS, on_expiry: str = EXPIRY_NOTIFY,
          now: dt.datetime | None = None, request: Request | None = None) -> dict:
    """Stop charging this account while it keeps working for `days`.

    Raises UnknownAccount, AlreadyHeld, InvalidExpiryAction, InvalidWindow or
    ReasonRequired -- nothing is written in any of those cases.
    """
    if on_expiry not in EXPIRY_ACTIONS:
        raise InvalidExpiryAction(on_expiry)
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= MAX_HOLD_DAYS:
        raise InvalidWindow(days)
    cleaned = (reason or "").strip()
    if not cleaned:
        raise ReasonRequired(ReasonRequired.message)

    user = _account(db, user_id)
    existing = active_hold(db, user.id)
    if existing is not None:
        raise AlreadyHeld(existing)

    moment = now or _now()
    sub = _subscription(db, user.id)
    paused, stripe_error, still_charging = _pause_in_stripe(sub)

    hold = BillingHold(
        id=uuid.uuid4(), user_id=user.id, placed_by_user_id=admin.id,
        reason=cleaned[:REASON_MAX], access_until=moment + dt.timedelta(days=days),
        on_expiry=on_expiry, stripe_paused=paused, stripe_error=stripe_error,
    )
    db.add(hold)
    # ids, dates and flags only: never an address or a name (R-S5).
    security_audit.record(
        db, action=AUDIT_PLACED, request=request, user_id=admin.id,
        owner_user_id=user.id, target_type="user", target_id=user.id,
        details={"days": days, "on_expiry": on_expiry, "stripe_paused": paused,
                 "still_charging": still_charging})
    db.commit()
    db.refresh(hold)
    logger.info(AUDIT_PLACED, user_id=str(user.id), by=str(admin.id), days=days,
                on_expiry=on_expiry, stripe_paused=paused, still_charging=still_charging)
    return _out(hold, status="held", still_charging=still_charging,
                stripe_error=stripe_error)


def release(db: Session, user_id, admin: User, *, reason: str | None = None,
            now: dt.datetime | None = None, request: Request | None = None) -> dict:
    """Lift the hold and let Stripe collect again. Raises UnknownAccount or NoHold.

    Any pay-per-meeting charge deferred while the hold stood is still `pending`,
    so the next sweep charges it.
    """
    user = _account(db, user_id)
    hold = active_hold(db, user.id)
    if hold is None:
        raise NoHold(str(user.id))

    sub = _subscription(db, user.id)
    resumed, stripe_error = _resume_in_stripe(sub)

    hold.released_at = now or _now()
    hold.released_by_user_id = admin.id
    hold.release_reason = (reason or "").strip()[:REASON_MAX] or None
    if stripe_error:
        hold.stripe_error = stripe_error
    security_audit.record(
        db, action=AUDIT_RELEASED, request=request, user_id=admin.id,
        owner_user_id=user.id, target_type="user", target_id=user.id,
        details={"stripe_resumed": resumed, "was_expired": hold.expired_at is not None})
    db.commit()
    logger.info(AUDIT_RELEASED, user_id=str(user.id), by=str(admin.id),
                stripe_resumed=resumed)
    return {
        "status": "released", "user_id": str(user.id), "hold_id": str(hold.id),
        "stripe_resumed": resumed, "stripe_error": stripe_error,
        # Stripe refused to resume: the customer is NOT being charged yet.
        "still_paused": bool(stripe_error),
    }


def expire_due(db: Session, now: dt.datetime | None = None, limit: int = 500) -> dict:
    """Mark every hold whose window has closed, and suspend the accounts whose
    administrator asked for that. Idempotent: `expired_at` is the once-only key.

    A hold is NOT released here. Charging stays paused in Stripe until a person
    releases it, because resuming collection on an account that has not paid is
    a decision, not a sweep's job.
    """
    moment = now or _now()
    rows = db.execute(
        select(BillingHold)
        .where(BillingHold.released_at.is_(None), BillingHold.expired_at.is_(None),
               BillingHold.access_until <= moment)
        .order_by(BillingHold.access_until).limit(limit)
    ).scalars().all()

    counts = {"expired": 0, "suspended": 0, "errors": 0}
    for hold in rows:
        try:
            hold.expired_at = moment
            suspended = False
            if hold.on_expiry == EXPIRY_SUSPEND:
                user = db.get(User, hold.user_id)
                if user is not None and not user.is_suspended:
                    user.is_suspended = True
                    user.suspended_at = moment
                    user.suspended_reason = (
                        f"billing hold expired: {hold.reason}")[:500]
                    suspended = True
            security_audit.record(
                db, action=AUDIT_EXPIRED, user_id=hold.placed_by_user_id,
                owner_user_id=hold.user_id, target_type="user", target_id=hold.user_id,
                details={"on_expiry": hold.on_expiry, "suspended": suspended})
            db.commit()
            counts["expired"] += 1
            counts["suspended"] += int(suspended)
            logger.warning(AUDIT_EXPIRED, user_id=str(hold.user_id),
                           on_expiry=hold.on_expiry, suspended=suspended)
        except Exception:  # noqa: BLE001 -- one bad row must not end the sweep
            logger.exception("billing_hold: expiring hold %s failed", hold.id)
            db.rollback()
            counts["errors"] += 1
    return {"processed": len(rows), **counts}
