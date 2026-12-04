"""The one-time onboarding email, sent once an account's address is verified.

FLOW
    user clicks the verification link -> /auth/verify commits email_verified
    -> notification_tasks.enqueue_onboarding_email(user_id)
    -> worker: send_once(db, user_id)

Before this module a new account received exactly one email -- "Verify your
Vectorae account" -- and nothing after it. This is the second and last
automatic email of signup: what to do next, in order.

ONCE PER ACCOUNT, ENFORCED BY THE DATABASE
`users.onboarding_email_sent_at` (migration 0098) is claimed with a single
conditional UPDATE ... WHERE onboarding_email_sent_at IS NULL before anything
is sent. Two workers, a Celery retry, or a link opened twice can each try; only
the one whose UPDATE changed a row sends. If the transport then fails, the
claim is released so the retry can take it again -- an account is never marked
"sent" for a message that did not go out.

WHO IS NEVER MAILED
Unverified accounts (the address is unproven), suspended accounts, and
passwordless pre-auth rows nobody has claimed. All three answer a status
instead of raising: they are ordinary outcomes, not errors, and the worker must
not retry them.

WHAT IT SAYS
Only the steps this account still has to take: the identity and phone checks
if it is held by them, choosing a plan if the deployment requires one and it
has none, then the product steps. It is a service message about an account the
recipient just created and verified -- no offers, no prices, no tracking pixel,
and no marketing (CAN-SPAM "transactional or relationship" content). The
links are the same in-app routes as the onboarding checklist
(app/api/onboarding.py STEP_ACTIONS); tests/test_onboarding_email.py keeps
them in step.
"""

from __future__ import annotations

import html as _html
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import User
from app.services.email_sender import send_email

logger = logging.getLogger(__name__)

__all__ = [
    "send_once",
    "render",
    "SENT",
    "ALREADY_SENT",
    "NOT_ELIGIBLE",
    "NO_SUCH_USER",
    "catch_up",
    "CATCH_UP_WINDOW",
    "CATCH_UP_LIMIT",
    "CATCH_UP_SCAN_FACTOR",
    "ineligibility",
    "REASON_NOT_VERIFIED",
    "REASON_SUSPENDED",
    "REASON_NO_PASSWORD",
    "AUDIT_ADMIN_SEND",
    "AUDIT_ADMIN_VERIFICATION",
]

# send_once() outcomes.
SENT = "sent"
ALREADY_SENT = "already_sent"
NOT_ELIGIBLE = "not_eligible"
NO_SUCH_USER = "no_such_user"

# Why send_once() answers NOT_ELIGIBLE, in the order ineligibility() reports them.
REASON_NO_PASSWORD = "no_password"
REASON_SUSPENDED = "suspended"
REASON_NOT_VERIFIED = "email_not_verified"

# security_audit_events actions for the two Admin > Users buttons
# (app/api/admin.py). details_json is {"result": <outcome>} and nothing else.
AUDIT_ADMIN_SEND = "admin.onboarding_email"
AUDIT_ADMIN_VERIFICATION = "admin.verification_email"

# The catch-up sweep (catch_up below) only looks at accounts whose address was
# verified this recently. Migration 0098 did no backfill, so every account
# verified before it has a NULL onboarding_email_sent_at: without a window the
# first sweep would send a "your account is ready" email to every long-standing
# customer. Accounts that migration 0015 marked verified have no
# email_verified_at at all and are never matched.
CATCH_UP_WINDOW = timedelta(days=7)
# Most accounts one sweep will try. The sweep is hourly, so a larger backlog
# clears over the following hours instead of going out as one burst.
CATCH_UP_LIMIT = 50
#: Candidates read per run, as a multiple of the cap on sends: what bounds a
#: run in which addresses keep failing (catch_up).
CATCH_UP_SCAN_FACTOR = 4

# (label, in-app path). The paths are the onboarding checklist's own
# (app/api/onboarding.py STEP_ACTIONS), so a link here is never a dead route.
_ACCOUNT_QUESTIONS = "Answer a few questions about you and your company"
_PHONE_CHECK = "verify your phone number"
_CHECKS_PATH = "/onboarding/verify"  # where the Shell sends an account held by them
_CHOOSE_PLAN = ("Choose a plan", "/pricing")
PRODUCT_STEPS = (
    ("Connect your Gmail account, so outreach goes out from your own address",
     "/settings?tab=integrations"),
    ("Describe your product and run your first strategy", "/strategies/new"),
    ("Review the leads it finds before anything is sent", "/strategies"),
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _needs_plan(db: Session, user: User) -> bool:
    if not settings.active_plan_required:
        return False
    from app.services import billing  # noqa: PLC0415 -- heavy module, used once

    try:
        return not billing.plan_access(db, user)["has_active_plan"]
    except Exception:  # noqa: BLE001
        # Wording, not access control: if the lookup fails, mention the plan
        # step. Telling a paying user to "choose a plan" is a lesser fault than
        # failing the whole email over it.
        logger.warning("onboarding email: plan lookup failed for %s", user.id)
        return True


def steps_for(db: Session, user: User) -> list[tuple[str, str]]:
    """The ordered steps this account still has in front of it."""
    from app.services import identity  # noqa: PLC0415

    steps: list[tuple[str, str]] = []
    if getattr(user, "identity_required", False):
        need_identity = not identity.identity_complete(user)
        need_phone = (identity.phone_verification_required()
                      and not getattr(user, "phone_verified", False))
        if need_identity and need_phone:
            steps.append((f"{_ACCOUNT_QUESTIONS}, then {_PHONE_CHECK}", _CHECKS_PATH))
        elif need_identity:
            steps.append((_ACCOUNT_QUESTIONS, _CHECKS_PATH))
        elif need_phone:
            steps.append((_PHONE_CHECK.capitalize(), _CHECKS_PATH))
    if _needs_plan(db, user):
        steps.append(_CHOOSE_PLAN)
    steps.extend(PRODUCT_STEPS)
    return steps


def render(user: User, steps: list[tuple[str, str]]) -> tuple[str, str, str]:
    """(subject, html, text). Every link is absolute, on FRONTEND_URL."""
    app = settings.app_name
    base = settings.frontend_url.rstrip("/")
    name = (user.full_name or "").strip()
    greeting = f"Hi {name}," if name else "Hi,"
    subject = f"Your {app} account is ready: what to do next"

    text_steps = "\n".join(
        f"{i}. {label}\n   {base}{path}" for i, (label, path) in enumerate(steps, 1))
    footer = (f"You are receiving this because you created and verified a {app} "
              f"account with {user.email}. It is a one-time message about that "
              "account, not marketing; there is nothing to unsubscribe from.")
    text = (
        f"{greeting}\n\n"
        f"Your email address is verified and your {app} account is ready.\n\n"
        f"Here is what to do next, in order:\n\n"
        f"{text_steps}\n\n"
        f"Sign in: {base}/login\n\n"
        f"Questions? Reply to this email or open Help inside the app: {base}/help\n\n"
        f"-- The {app} team\n\n"
        f"{footer}\n"
    )

    esc = _html.escape
    html_steps = "".join(
        f'<li style="margin:0 0 10px"><a href="{esc(base + path)}" '
        f'style="color:#1d4ed8">{esc(label)}</a></li>'
        for label, path in steps)
    html = (
        '<!doctype html><html><body style="font-family:system-ui,-apple-system,'
        'Segoe UI,Roboto,sans-serif;line-height:1.6;color:#111">'
        f"<p>{esc(greeting)}</p>"
        f"<p>Your email address is verified and your {esc(app)} account is ready.</p>"
        "<p>Here is what to do next, in order:</p>"
        f'<ol style="padding-left:20px">{html_steps}</ol>'
        f'<p style="margin:24px 0"><a href="{esc(base)}/login" '
        'style="background:#1d4ed8;color:#fff;padding:12px 20px;'
        'border-radius:8px;text-decoration:none;display:inline-block">'
        f"Sign in to {esc(app)}</a></p>"
        "<p>Questions? Reply to this email or open "
        f'<a href="{esc(base)}/help" style="color:#1d4ed8">Help</a> inside the app.</p>'
        f"<p>&mdash; The {esc(app)} team</p>"
        '<hr style="border:none;border-top:1px solid #eee;margin:24px 0">'
        f'<p style="font-size:12px;color:#777">{esc(footer)}</p>'
        "</body></html>"
    )
    return subject, html, text


def _claim(db: Session, user_id: uuid.UUID) -> bool:
    """Atomically take the once-only slot. True only for the caller that
    changed the row; commits so a concurrent claimer sees it immediately."""
    result = db.execute(
        update(User)
        .where(User.id == user_id,
               User.onboarding_email_sent_at.is_(None),
               User.email_verified.is_(True),
               User.is_suspended.is_(False),
               User.password_hash.is_not(None))
        .values(onboarding_email_sent_at=_now())
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return result.rowcount == 1


def _release(db: Session, user_id: uuid.UUID) -> None:
    db.execute(
        update(User).where(User.id == user_id)
        .values(onboarding_email_sent_at=None)
        .execution_options(synchronize_session=False)
    )
    db.commit()


def send_once(db: Session, user_id) -> str:
    """Send the onboarding email to this account if it has never had it.

    Returns SENT, ALREADY_SENT, NOT_ELIGIBLE or NO_SUCH_USER. Re-raises
    whatever building or sending the email raised (EmailSendError from the
    transport) -- after releasing the claim, so the caller (a Celery task
    with retries, or the next catch-up) can try again.
    """
    uid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
    user = db.get(User, uid)
    if user is None:
        return NO_SUCH_USER
    if user.onboarding_email_sent_at is not None:
        return ALREADY_SENT
    if not user.email_verified or user.is_suspended or not user.password_hash:
        return NOT_ELIGIBLE

    if not _claim(db, uid):
        # Lost the race to another sender, or the account changed under us.
        db.refresh(user)
        return ALREADY_SENT if user.onboarding_email_sent_at is not None else NOT_ELIGIBLE

    # Everything between the claim and the hand-over is inside the `try`:
    # building the email can fail too (a steps lookup, a template), and a
    # claim kept with nothing sent means the account never gets the email.
    try:
        db.refresh(user)
        subject, html, text = render(user, steps_for(db, user))
        send_email(to=user.email, subject=subject, html=html, text=text)
    except Exception:
        db.rollback()               # a failed lookup must not block the release
        _release(db, uid)
        logger.error("onboarding email FAILED for user %s; claim released", uid)
        raise
    logger.info("onboarding email sent to user %s", uid)
    return SENT


def ineligibility(user: User) -> list[str]:
    """Why send_once() would answer NOT_ELIGIBLE for this account; [] if it
    would not. The same three tests, in words an admin can be shown."""
    reasons = []
    if not user.password_hash:
        reasons.append(REASON_NO_PASSWORD)
    if user.is_suspended:
        reasons.append(REASON_SUSPENDED)
    if not user.email_verified:
        reasons.append(REASON_NOT_VERIFIED)
    return reasons


def catch_up(db: Session, *, now: datetime | None = None,
             limit: int = CATCH_UP_LIMIT) -> dict:
    """Send the onboarding email to recently verified accounts that never got it.

    The normal trigger is one Celery message published by /auth/verify. If the
    broker was down then, or the worker was, or the task used up its retries,
    the account is left with onboarding_email_sent_at NULL and nothing else
    sends it. This sweep does, hourly (beat entry `onboarding-email-catch-up`).

    Every send goes through send_once(), so the once-only claim holds against
    the normal task, a second sweep and the admin button. One account's
    failure is counted and does not stop the others; send_once has already
    released that account's claim, so the next sweep tries it again.

    At most `limit` emails are SENT per run, the longest-verified first. The
    cap used to be on accounts TRIED, so `limit` addresses that fail every
    time (a dead mailbox, a refused domain) filled every run for the whole
    window and no newer sign-up was ever reached. Now up to
    `limit * CATCH_UP_SCAN_FACTOR` candidates are read and the run stops once
    `limit` have been sent, so failures cost tries, not other people's email.
    `candidates` counts the accounts tried; `more` says some were left.

    Log lines carry user ids and counts only, never an address.
    """
    cutoff = (now or _now()) - CATCH_UP_WINDOW
    scan = max(limit, 0) * CATCH_UP_SCAN_FACTOR
    ids = db.execute(
        select(User.id)
        .where(User.onboarding_email_sent_at.is_(None),
               User.email_verified.is_(True),
               User.is_suspended.is_(False),
               User.password_hash.is_not(None),
               User.email_verified_at >= cutoff)
        .order_by(User.email_verified_at.asc(), User.id.asc())
        .limit(scan + 1)
    ).scalars().all()
    more, ids = len(ids) > scan, ids[:scan]

    counts = {"candidates": 0, SENT: 0, ALREADY_SENT: 0, NOT_ELIGIBLE: 0,
              "failed": 0, "limit": limit, "more": more}
    for uid in ids:
        if counts[SENT] >= limit:
            counts["more"] = more = True        # the cap on SENDS; the rest wait
            break
        counts["candidates"] += 1
        try:
            outcome = send_once(db, uid)
        except Exception as exc:  # noqa: BLE001 -- one account must not stop the rest
            db.rollback()
            counts["failed"] += 1
            # The exception text is a mail provider's and can quote the address.
            logger.error("onboarding_email_catch_up_failed user_id=%s error_type=%s",
                         uid, type(exc).__name__)
            continue
        counts[outcome if outcome in counts else NOT_ELIGIBLE] += 1
    logger.info(
        "onboarding_email_catch_up_complete candidates=%d sent=%d already_sent=%d "
        "not_eligible=%d failed=%d limit=%d more=%s",
        counts["candidates"], counts[SENT], counts[ALREADY_SENT], counts[NOT_ELIGIBLE],
        counts["failed"], limit, more)
    return counts
