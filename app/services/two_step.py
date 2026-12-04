"""2-step verification (docs/features/two-step-verification.md).

Opt-in per account. Three second factors, any of which the person may use:

  totp   an authenticator app (RFC 6238, SHA-1, 6 digits, 30-second step),
         implemented here with the standard library only;
  email  a 6-digit code sent to the account's verified address;
  sms    a 6-digit code sent to the account's VERIFIED phone number through
         app/integrations/sms.py (the one SMS sender there is).

plus single-use recovery codes.

WHAT IS STORED. The authenticator secret as Fernet ciphertext
(app/core/crypto.py); every emailed or texted code as an HMAC keyed by the
signing secret and bound to the account, the purpose, the method and what it
was sent for; every recovery code as a SHA-256. Nothing in this module logs,
returns or stores a code, a secret or a recovery code in clear, except the two
answers that exist to show them once (enrolment start, recovery codes).

LIMITS LIVE IN THE DATABASE. The Redis rate limiter fails open (ERRORS.md
ERR-D5), so the limits that matter are rows: five wrong codes kill a sign-in
challenge; LOCK_THRESHOLD wrong codes inside LOCK_WINDOW_SECONDS lock the
second step for LOCK_SECONDS (time-boxed: nobody is locked out for ever);
SENDS_PER_HOUR bounds emailed and texted codes per account (plus a small
reserve for addresses the account has signed in from, up to
SENDS_PER_HOUR_CEILING -- THE OWNER'S RESERVE below). Every one of
them is COUNTED BEFORE THE CODE IS LOOKED AT, by one conditional UPDATE that
only succeeds while the count is under the limit, so two requests racing on
the same row cannot both get a guess the limit would have refused.

TWO LOCKS, NOT ONE. Wrong codes at SIGN-IN (which needs the password) count
on failed_attempts / locked_until; wrong codes on a step-up or an enrolment
made with a signed-in session count on step_up_failed_attempts /
step_up_locked_until. A stolen session or access token can therefore pause
step-ups, and can never lock the owner out of signing in.

ONCE 2-STEP IS ON, THE PASSWORD IS NOT ENOUGH TO CHANGE IT. Adding a method,
changing the preferred one, new recovery codes, removing a method and
turning it off all need the password AND a current second factor (or a
recovery code). Only the very first enrolment is password-only -- and it ends
every other sign-in of the account (_enable), so nobody who was already
signed in keeps a session that never met the second step.

SIGN-IN. /auth/login, after the password, calls start_challenge() instead of
creating a session. The challenge is a signed token with its own `typ`, so it
is refused wherever an access or refresh token is expected, and a
two_step_challenges row that holds the wrong-code count. complete_login()
verifies the second factor and claims the row; only then does the router
create the session and record a grant for it (grant_family). While 2-step is
on, auth_sessions.rotate refuses any sign-in with no grant (session_allowed).

Every public function takes `now`; the default is _now(), which tests pin.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import struct
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import jwt
from fastapi import Request
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_logger
from app.db.models import (
    AuthSession,
    TwoStepChallenge,
    TwoStepCode,
    TwoStepRecoveryCode,
    TwoStepSessionGrant,
    TwoStepSettings,
    User,
)
from app.services import security_audit

logger = get_logger("services.two_step")

TOTP = "totp"
EMAIL = "email"
SMS = "sms"
RECOVERY = "recovery"
METHODS = (TOTP, EMAIL, SMS)
SENT_METHODS = (EMAIL, SMS)

# Product choices. Each is a constant so a founder can change it in one place
# (docs/features/two-step-verification.md, "Choices a founder can change").
ISSUER = "Vectorae"
CODE_DIGITS = 6
TOTP_STEP_SECONDS = 30
TOTP_WINDOW_STEPS = 1               # the current step, one before, one after
CODE_TTL_SECONDS = 600              # emailed / texted codes
RESEND_COOLDOWN_SECONDS = 60
CODE_MAX_ATTEMPTS = 5               # wrong guesses against one sent code
CHALLENGE_TTL_SECONDS = 300
CHALLENGE_MAX_ATTEMPTS = 5
CHALLENGE_MAX_SENDS = 5
SENDS_PER_HOUR = 10                 # emailed + texted codes per account
LOCK_THRESHOLD = 10                 # wrong codes ...
LOCK_WINDOW_SECONDS = 900           # ... inside this window ...
LOCK_SECONDS = 900                  # ... lock the second step for this long
RECOVERY_CODE_COUNT = 10
PENDING_SECRET_TTL_SECONDS = 600
PASSWORD_MAX_CHARS = 256
CODE_MAX_CHARS = 64

CHALLENGE_TYP = "two_step_challenge"

LOGIN = "login"
ENROLL = "enroll"
ACTION = "action"

# THE OWNER'S RESERVE. Someone who knows the password can ask for sign-in
# codes until SENDS_PER_HOUR is spent, and would leave the owner with none.
# So past SENDS_PER_HOUR a SIGN-IN code is still sent -- up to
# SENDS_RESERVED_PER_ADDRESS an hour per address, and never past
# SENDS_PER_HOUR_CEILING for the account -- but ONLY to a network address this
# account has SIGNED IN from with its second step (_known_address): one found
# on an auth_sessions row of a sign-in that holds a two_step_session_grants
# row, created in the last KNOWN_ADDRESS_DAYS.
#
# Why the grant and not "any address", or any past sign-in. The address is
# request.client.host, which behind a proxy chain is whatever the forwarded
# header says and may be chosen by the caller: a reserve for every address
# with few codes this hour was a reserve for an attacker rotating addresses
# (20 codes in 20 seconds, the owner refused for an hour). A grant exists only
# for a sign-in that passed the second step, or the one that switched 2-step
# on; a password alone cannot create one, and the sign-ins a password holder
# made before 2-step was on were ended, and their grants never existed.
#
# Why KNOWN_ADDRESS_DAYS. Addresses are reassigned, so an old one is weak
# evidence of the owner. 90 days is three times the longest a sign-in lives
# without being renewed (JWT_REFRESH_TTL_SECONDS, 30 days), and every renewal
# writes a new row with the address it came from, so a device in use stays
# known and one unused for a quarter does not.
#
# What is NOT protected: the owner on an address they have never signed in
# from, once the base allowance is spent, is refused until it frees up (the
# authenticator app and recovery codes are not sent, so they still work).
SENDS_RESERVED_PER_ADDRESS = 2
SENDS_PER_HOUR_CEILING = 20
KNOWN_ADDRESS_DAYS = 90
# What app.core.rate_limiting.client_ip answers when it cannot tell. Every
# such caller shares it, so it is nobody's known address.
UNKNOWN_ADDRESS = "unknown"
# Repeated wrong codes: email the account once per window (no code in it).
FAILURE_NOTICE_THRESHOLD = 3
FAILURE_NOTICE_WINDOW_SECONDS = 3600

GRANT_SECOND_STEP = "second_step"
# The one sign-in that switched 2-step on. Every other sign-in is ended then.
GRANT_ENROLLED_HERE = "enrolled_here"
ADMIN_RESET_REASON = "two_step_admin_reset"
# auth_sessions.revoked_reason for the sign-ins ended when 2-step is switched on.
ENABLED_REASON = "two_step_enabled"

# Machine-readable refusals (ERRORS.md section 3).
API_KEY_REFUSED = "two_step_api_key_refused"
PASSWORD_INCORRECT = "two_step_password_incorrect"
REQUIRED = "two_step_required"
CODE_INVALID = "two_step_code_invalid"
CODE_EXPIRED = "two_step_code_expired"
LOCKED = "two_step_locked"
CHALLENGE_INVALID = "two_step_challenge_invalid"
RESEND_COOLDOWN = "two_step_resend_cooldown"
SEND_LIMIT = "two_step_send_limit"
SEND_FAILED = "two_step_send_failed"
METHOD_NOT_ENABLED = "two_step_method_not_enabled"
ALREADY_ENABLED = "two_step_already_enabled"
NOT_STARTED = "two_step_not_started"
NOT_ENABLED = "two_step_not_enabled"
SMS_NOT_CONFIGURED = "two_step_sms_not_configured"
PHONE_NOT_VERIFIED = "two_step_phone_not_verified"
EMAIL_UNAVAILABLE = "two_step_email_unavailable"
SESSION_UNKNOWN = "two_step_session_unknown"

ERROR_CODES = (
    API_KEY_REFUSED, PASSWORD_INCORRECT, REQUIRED, CODE_INVALID, CODE_EXPIRED, LOCKED,
    CHALLENGE_INVALID, RESEND_COOLDOWN, SEND_LIMIT, SEND_FAILED, METHOD_NOT_ENABLED,
    ALREADY_ENABLED, NOT_STARTED, NOT_ENABLED, SMS_NOT_CONFIGURED, PHONE_NOT_VERIFIED,
    EMAIL_UNAVAILABLE, SESSION_UNKNOWN,
)

WRONG_CODE = "That code is not right. Check it and try again."
CHALLENGE_DEAD = "This sign-in has expired or was already used. Sign in again."
TOO_MANY_WRONG = "Too many wrong codes. Sign in again with your password."
SESSION_UNKNOWN_MESSAGE = (
    "Switching 2-step verification on signs out every other device and connected app, "
    "and we could not tell which sign-in this request came from, so nothing was changed. "
    "Sign in again and retry.")


class TwoStepError(Exception):
    """A refusal the API answers as `detail={"error": code, "message": ...}`.
    The message is a fixed sentence: it never carries what was typed."""

    def __init__(self, code: str, message: str, status_code: int = 400, *,
                 retry_after: int | None = None, extra: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retry_after = retry_after
        self.extra = extra or {}


class AccountSuspended(TwoStepError):
    """The account is suspended: no challenge is honoured and no code is
    sent. The API answers it exactly as every other route answers a suspended
    account -- 403 "account suspended" (app/services/auth.py)."""

    def __init__(self):
        super().__init__("account_suspended", "account suspended", 403)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _signing_secret() -> str:
    from app.services.auth import _secret  # noqa: PLC0415 -- the one signing key

    return _secret()


# --------------------------------------------------------------------------
# RFC 4226 / RFC 6238 one-time codes (standard library only)
# --------------------------------------------------------------------------


def new_secret() -> str:
    """160 random bits, base32 (32 characters, no padding)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii")


def _secret_bytes(secret_b32: str) -> bytes:
    cleaned = re.sub(r"[\s-]", "", secret_b32 or "").upper()
    return base64.b32decode(cleaned + "=" * (-len(cleaned) % 8))


def hotp(key: bytes, counter: int, digits: int = CODE_DIGITS) -> str:
    """RFC 4226 section 5.3: HMAC-SHA-1, dynamic truncation."""
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % (10 ** digits)).zfill(digits)


def totp_step(at: datetime) -> int:
    return int(at.timestamp()) // TOTP_STEP_SECONDS


def totp_code(secret_b32: str, at: datetime, digits: int = CODE_DIGITS) -> str:
    """The code an authenticator shows for this secret at this moment."""
    return hotp(_secret_bytes(secret_b32), totp_step(at), digits)


def otpauth_uri(secret_b32: str, account_email: str) -> str:
    """The Key URI an authenticator app scans. Shown once, at enrolment."""
    label = quote(f"{ISSUER}:{account_email}", safe=":")
    return (f"otpauth://totp/{label}?secret={secret_b32}&issuer={quote(ISSUER)}"
            f"&algorithm=SHA1&digits={CODE_DIGITS}&period={TOTP_STEP_SECONDS}")


def _matching_step(secret_b32: str, candidate: str, now: datetime) -> int | None:
    """The time step `candidate` is the code for, inside the window. Every
    step is computed and compared in constant time; no early exit."""
    key = _secret_bytes(secret_b32)
    current = totp_step(now)
    matched = None
    for step in range(current - TOTP_WINDOW_STEPS, current + TOTP_WINDOW_STEPS + 1):
        if hmac.compare_digest(hotp(key, step), candidate) and matched is None:
            matched = step
    return matched


def _digits(code: str | None) -> str:
    """The digits of what was typed ("123 456" -> "123456"); "" unless it is
    exactly CODE_DIGITS of them."""
    if not code or len(code) > CODE_MAX_CHARS:
        return ""
    found = re.sub(r"\D", "", code)
    return found if len(found) == CODE_DIGITS else ""


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------


def _settings(db: Session, user_id, *, create: bool = False) -> TwoStepSettings | None:
    row = db.execute(select(TwoStepSettings).where(
        TwoStepSettings.user_id == user_id)).scalar_one_or_none()
    if row is None and create:
        row = TwoStepSettings(id=uuid.uuid4(), user_id=user_id, failed_attempts=0)
        db.add(row)
        db.flush()
    return row


def enabled_methods(row: TwoStepSettings | None) -> list[str]:
    if row is None:
        return []
    return [name for name, at in ((TOTP, row.totp_enabled_at), (EMAIL, row.email_enabled_at),
                                  (SMS, row.sms_enabled_at)) if at is not None]


def is_enabled(db: Session, user_id) -> bool:
    return bool(enabled_methods(_settings(db, user_id)))


def _preferred(row: TwoStepSettings) -> str | None:
    methods = enabled_methods(row)
    if row.preferred_method in methods:
        return row.preferred_method
    return methods[0] if methods else None


def mask_email(email: str | None) -> str:
    local, _, domain = (email or "").partition("@")
    if not local or not domain:
        return ""
    return f"{local[0]}{'*' * max(len(local) - 1, 1)}@{domain}"


def _unavailable(user: User, method: str) -> TwoStepError | None:
    """Why this account cannot use `method` on this deployment right now."""
    if method == EMAIL:
        # The console transport delivers nothing and writes the whole message
        # to the application log: a code must never be handed to it.
        if (settings.email_provider or "").strip().lower() in ("", "console"):
            return TwoStepError(EMAIL_UNAVAILABLE, "Email codes are not set up on this "
                                "Vectorae deployment.", 409)
        if not user.email_verified:
            return TwoStepError(EMAIL_UNAVAILABLE, "Verify your email address first.", 409)
    if method == SMS:
        from app.services import identity  # noqa: PLC0415

        if identity.sms_transport_state() != identity.SMS_DELIVERS:
            return TwoStepError(SMS_NOT_CONFIGURED, "Text-message codes are not set up on "
                                "this Vectorae deployment. Use an authenticator app or an "
                                "email code instead.", 409)
        if not (user.phone_verified and user.phone_number):
            return TwoStepError(PHONE_NOT_VERIFIED, "Verify a phone number on your account "
                                "first, then switch on text-message codes.", 409)
    return None


def _destination(user: User, method: str) -> str:
    return (user.phone_number or "") if method == SMS else (user.email or "")


def _masked_destination(user: User, method: str) -> str | None:
    if method == SMS:
        from app.integrations.sms import mask_phone  # noqa: PLC0415

        return mask_phone(user.phone_number) if user.phone_number else None
    if method == EMAIL:
        return mask_email(user.email) or None
    return None


def status(db: Session, user: User, *, now: datetime | None = None) -> dict:
    """What the Security page shows. Never a secret, a code or a full number."""
    now = now or _now()
    row = _settings(db, user.id)
    methods: dict[str, dict] = {}
    for name, at in ((TOTP, row.totp_enabled_at if row else None),
                     (EMAIL, row.email_enabled_at if row else None),
                     (SMS, row.sms_enabled_at if row else None)):
        problem = _unavailable(user, name)
        methods[name] = {
            "enabled": at is not None,
            "enabled_at": _aware(at).isoformat() if at is not None else None,
            "available": problem is None,
            "unavailable_reason": problem.message if problem is not None else None,
            "destination": _masked_destination(user, name),
        }
    # Two locks (see the module docstring). `locked_until` is the one that
    # stops THIS signed-in person's step-ups; `sign_in_locked_until` is the
    # sign-in second step, which someone with the password can trip.
    step_lock = _aware(row.step_up_locked_until) if row is not None else None
    sign_in_lock = _aware(row.locked_until) if row is not None else None

    def running(lock: datetime | None) -> str | None:
        return lock.isoformat() if lock is not None and lock > now else None

    return {
        "enabled": bool(enabled_methods(row)),
        "methods": methods,
        "preferred": _preferred(row) if row is not None else None,
        "recovery_codes_remaining": _recovery_remaining(db, user.id),
        "locked_until": running(step_lock),
        "sign_in_locked_until": running(sign_in_lock),
        "code_ttl_seconds": CODE_TTL_SECONDS,
        "resend_cooldown_seconds": RESEND_COOLDOWN_SECONDS,
    }


# --------------------------------------------------------------------------
# Lockout (per account, in the database)
# --------------------------------------------------------------------------


# Which three columns of two_step_settings hold which lock.
_LOCK_COLUMNS = {
    LOGIN: ("failed_attempts", "failed_window_started_at", "locked_until"),
    ACTION: ("step_up_failed_attempts", "step_up_window_started_at", "step_up_locked_until"),
}


def lock_scope(purpose: str) -> str:
    """LOGIN for the sign-in second step; ACTION for everything done with a
    signed-in session (step-ups and enrolment confirms)."""
    return LOGIN if purpose == LOGIN else ACTION


def _locked_error(wait: int) -> TwoStepError:
    return TwoStepError(LOCKED, "Too many wrong codes. 2-step verification is paused "
                        "for this account for a few minutes; try again later.", 429,
                        retry_after=max(int(wait), 1))


def _reserve_attempt(db: Session, row: TwoStepSettings, now: datetime, scope: str) -> None:
    """Count one guess BEFORE the code is looked at, or raise LOCKED.

    One conditional UPDATE: it adds to the count only while the lock is not
    running and the count is under LOCK_THRESHOLD, so of two requests racing
    on the same row exactly as many get a guess as the limit allows. A right
    code clears the count (_clear_failures); a wrong one leaves it and, at
    the threshold, starts the lock (_note_failure). Does not commit."""
    count_name, window_name, locked_name = _LOCK_COLUMNS[scope]
    count = getattr(TwoStepSettings, count_name)
    window = getattr(TwoStepSettings, window_name)
    locked = getattr(TwoStepSettings, locked_name)
    # A window that has run out starts again from nothing.
    db.execute(update(TwoStepSettings)
               .where(TwoStepSettings.id == row.id, window.is_not(None),
                      window <= now - timedelta(seconds=LOCK_WINDOW_SECONDS))
               .values(**{count_name: 0, window_name: None})
               .execution_options(synchronize_session=False))
    reserved = db.execute(
        update(TwoStepSettings)
        .where(TwoStepSettings.id == row.id, or_(locked.is_(None), locked <= now),
               count < LOCK_THRESHOLD)
        .values(**{count_name: count + 1, window_name: func.coalesce(window, now)})
        .execution_options(synchronize_session=False)).rowcount
    if reserved:
        return
    until = _aware(db.execute(select(locked).where(TwoStepSettings.id == row.id)).scalar())
    if until is None or until <= now:
        # At the threshold with no lock running (two guesses raced to it).
        until = now + timedelta(seconds=LOCK_SECONDS)
        db.execute(update(TwoStepSettings).where(TwoStepSettings.id == row.id)
                   .values(**{locked_name: until, count_name: 0, window_name: None})
                   .execution_options(synchronize_session=False))
    db.commit()
    raise _locked_error((until - now).total_seconds())


def _refund_attempt(db: Session, row: TwoStepSettings, scope: str) -> None:
    """Give back a reserved guess that turned out not to be one (the code had
    expired, say). Does not commit."""
    count_name = _LOCK_COLUMNS[scope][0]
    count = getattr(TwoStepSettings, count_name)
    db.execute(update(TwoStepSettings).where(TwoStepSettings.id == row.id, count > 0)
               .values(**{count_name: count - 1})
               .execution_options(synchronize_session=False))


def _note_failure(db: Session, user: User, row: TwoStepSettings, now: datetime,
                  scope: str) -> None:
    """The guess _reserve_attempt counted was wrong: start the lock at the
    threshold, and tell the account by email once repeated wrong codes add
    up. Commits."""
    count_name, window_name, locked_name = _LOCK_COLUMNS[scope]
    count = getattr(TwoStepSettings, count_name)
    failures = int(db.execute(select(count).where(TwoStepSettings.id == row.id)).scalar() or 0)
    locked = db.execute(
        update(TwoStepSettings)
        .where(TwoStepSettings.id == row.id, count >= LOCK_THRESHOLD)
        .values(**{locked_name: now + timedelta(seconds=LOCK_SECONDS), count_name: 0,
                   window_name: None})
        .execution_options(synchronize_session=False)).rowcount
    if locked:
        logger.warning("two_step.locked", user_id=str(row.user_id), scope=scope)
    notify = False
    if failures >= FAILURE_NOTICE_THRESHOLD:
        notice = TwoStepSettings.failure_notice_sent_at
        notify = bool(db.execute(
            update(TwoStepSettings)
            .where(TwoStepSettings.id == row.id,
                   or_(notice.is_(None),
                       notice <= now - timedelta(seconds=FAILURE_NOTICE_WINDOW_SECONDS)))
            .values(failure_notice_sent_at=now)
            .execution_options(synchronize_session=False)).rowcount)
    db.commit()
    db.refresh(row)
    if notify:
        _notify_failures(user, scope)


def _clear_failures(db: Session, row: TwoStepSettings, scope: str) -> None:
    """A right code: the count for this lock starts again. Does not commit."""
    count_name, window_name, _locked = _LOCK_COLUMNS[scope]
    db.execute(update(TwoStepSettings).where(TwoStepSettings.id == row.id)
               .values(**{count_name: 0, window_name: None})
               .execution_options(synchronize_session=False))


def _notify_failures(user: User, scope: str) -> None:
    """Repeated wrong codes: the owner should know. Fixed wording, no code,
    nothing of what was typed. Never raises."""
    from app.services.email_sender import send_email  # noqa: PLC0415

    subject = "Wrong 2-step verification codes on your Vectorae account"
    if scope == LOGIN:
        first = ("Someone entered your Vectorae password correctly and then entered wrong "
                 "2-step verification codes several times. They were not signed in.")
        second = ("If this was you, there is nothing to do. If it was not, someone knows "
                  "your password: change it now from Settings, Security.")
    else:
        first = ("Wrong 2-step verification codes were entered several times from a device "
                 "that is signed in to your Vectorae account. The action they were for was "
                 "refused.")
        second = ("If this was you, there is nothing to do. If it was not, change your "
                  "password from Settings, Security: that signs out every device.")
    text = f"{first}\n\n{second}\n"
    html = ('<!doctype html><html><body style="font-family:system-ui,-apple-system,'
            f"sans-serif\"><p>{first}</p><p>{second}</p></body></html>")
    try:
        send_email(to=user.email, subject=subject, html=html, text=text)
    except Exception as exc:  # the refusal stands; only the notice is lost
        logger.error("two_step.failure_notice_failed", error=type(exc).__name__)


# --------------------------------------------------------------------------
# Recovery codes
# --------------------------------------------------------------------------

_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"   # no 0/o, 1/i/l
_RECOVERY_CHARS = 16                                     # about 79 bits


def _recovery_normal(code: str | None) -> str:
    if not code or len(code) > CODE_MAX_CHARS:
        return ""
    return re.sub(r"[^a-z0-9]", "", code.lower())


def _recovery_hash(user_id, normal: str) -> str:
    return hashlib.sha256(f"{user_id}:{normal}".encode()).hexdigest()


def _recovery_remaining(db: Session, user_id) -> int:
    return int(db.execute(select(func.count()).select_from(TwoStepRecoveryCode).where(
        TwoStepRecoveryCode.user_id == user_id,
        TwoStepRecoveryCode.used_at.is_(None))).scalar_one())


def _new_recovery_codes(db: Session, user_id) -> list[str]:
    """Replace the account's recovery codes. Returns the new ones, to be shown
    once; only their hashes are stored. Does not commit."""
    db.execute(delete(TwoStepRecoveryCode).where(TwoStepRecoveryCode.user_id == user_id)
               .execution_options(synchronize_session=False))
    shown = []
    for _ in range(RECOVERY_CODE_COUNT):
        normal = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(_RECOVERY_CHARS))
        db.add(TwoStepRecoveryCode(id=uuid.uuid4(), user_id=user_id,
                                   code_hash=_recovery_hash(user_id, normal)))
        shown.append("-".join(normal[i:i + 4] for i in range(0, _RECOVERY_CHARS, 4)))
    return shown


def _recovery_accept(db: Session, user: User, code: str | None, now: datetime) -> bool:
    normal = _recovery_normal(code)
    if len(normal) != _RECOVERY_CHARS:
        return False
    claimed = db.execute(
        update(TwoStepRecoveryCode)
        .where(TwoStepRecoveryCode.user_id == user.id,
               TwoStepRecoveryCode.code_hash == _recovery_hash(user.id, normal),
               TwoStepRecoveryCode.used_at.is_(None))
        .values(used_at=now).execution_options(synchronize_session=False)).rowcount
    return bool(claimed)


# --------------------------------------------------------------------------
# Emailed and texted codes
# --------------------------------------------------------------------------


def _code_hash(user_id, purpose: str, method: str, binding: str, code: str) -> str:
    message = f"{user_id}:{purpose}:{method}:{binding}:{code}".encode()
    return hmac.new(_signing_secret().encode(), message, hashlib.sha256).hexdigest()


def _binding(value: str) -> str:
    """Fits the 64-character column whatever the address is."""
    return hashlib.sha256(value.encode()).hexdigest()


def _latest_code(db: Session, user_id, purpose: str, method: str,
                 binding: str) -> TwoStepCode | None:
    return db.execute(
        select(TwoStepCode)
        .where(TwoStepCode.user_id == user_id, TwoStepCode.purpose == purpose,
               TwoStepCode.method == method, TwoStepCode.binding == binding)
        .order_by(TwoStepCode.created_at.desc(), TwoStepCode.id.desc())
    ).scalars().first()


def code_state(db: Session, row: TwoStepCode, now: datetime) -> str:
    """live | consumed | locked | expired -- in that order of precedence."""
    if row.consumed_at is not None:
        return "consumed"
    if row.attempts >= CODE_MAX_ATTEMPTS:
        return "locked"
    if _aware(row.expires_at) <= now:
        return "expired"
    return "live"


def _code_email(code: str) -> tuple[str, str, str]:
    minutes = CODE_TTL_SECONDS // 60
    # The subject carries no code: email_sender logs the subject line.
    subject = "Your Vectorae verification code"
    text = (f"Your Vectorae verification code is {code}.\n\n"
            f"It expires in {minutes} minutes and works once. Never share this code: "
            "Vectorae staff will never ask for it.\n\n"
            "If you did not ask for it, someone may know your password. Change it from "
            "Settings, Security.\n")
    html = ('<!doctype html><html><body style="font-family:system-ui,-apple-system,'
            'sans-serif"><p>Your Vectorae verification code is</p>'
            f'<p style="font-size:28px;letter-spacing:4px"><strong>{code}</strong></p>'
            f"<p>It expires in {minutes} minutes and works once. Never share this code: "
            "Vectorae staff will never ask for it.</p>"
            "<p>If you did not ask for it, someone may know your password. Change it "
            "from Settings, Security.</p></body></html>")
    return subject, html, text


def _deliver_code(user: User, method: str, code: str) -> None:
    """Hand the code to the transport. Raises the transport's own error."""
    if method == SMS:
        from app.integrations import sms  # noqa: PLC0415

        minutes = CODE_TTL_SECONDS // 60
        sms.send_sms(user.phone_number, f"Your Vectorae verification code is {code}. "
                     f"It expires in {minutes} minutes. Never share this code.")
        return
    from app.services.email_sender import send_email  # noqa: PLC0415

    subject, html, text = _code_email(code)
    send_email(to=user.email, subject=subject, html=html, text=text)


def _known_address(db: Session, user_id, ip: str | None, now: datetime) -> bool:
    """Has this account signed in from `ip` WITH its second step, recently?
    (THE OWNER'S RESERVE, above.) Filtered by the account on both tables."""
    ip = (ip or "")[:64]            # as auth_sessions stores it
    if not ip or ip == UNKNOWN_ADDRESS:
        return False
    since = now - timedelta(days=KNOWN_ADDRESS_DAYS)
    return db.execute(
        select(AuthSession.id)
        .join(TwoStepSessionGrant, TwoStepSessionGrant.family_id == AuthSession.family_id)
        .where(AuthSession.user_id == user_id, TwoStepSessionGrant.user_id == user_id,
               AuthSession.oauth_client_id.is_(None), AuthSession.ip == ip,
               AuthSession.created_at > since)
        .limit(1)).first() is not None


def _send_cap_reached(db: Session, user: User, purpose: str, ip: str | None,
                      now: datetime) -> int | None:
    """Seconds to wait when this account may be sent no further code right
    now, else None. Below SENDS_PER_HOUR nothing but the count is looked at.
    Past it only a sign-in code to a known address is sent (THE OWNER'S
    RESERVE, above)."""
    hour_ago = now - timedelta(hours=1)
    recent = (TwoStepCode.user_id == user.id, TwoStepCode.created_at > hour_ago)
    total, oldest = db.execute(select(func.count(), func.min(TwoStepCode.created_at))
                               .where(*recent)).one()
    total = int(total)
    if total < SENDS_PER_HOUR:
        return None
    wait = max(int(((_aware(oldest) or now) + timedelta(hours=1) - now).total_seconds()), 1)
    if (purpose != LOGIN or total >= SENDS_PER_HOUR_CEILING
            or not _known_address(db, user.id, ip, now)):
        return wait
    from_here = int(db.execute(select(func.count()).where(
        *recent, TwoStepCode.purpose == LOGIN,
        TwoStepCode.ip == (ip or "")[:64])).scalar_one())      # as _issue_code stores it
    return None if from_here < SENDS_RESERVED_PER_ADDRESS else wait


def _issue_code(db: Session, user: User, method: str, purpose: str, binding: str,
                now: datetime, *, ip: str | None = None) -> dict:
    """Create, store (hashed) and send one code. Commits before the send, so
    the code is durable by the time it can be typed."""
    problem = _unavailable(user, method)
    if problem is not None:
        raise problem
    latest = _latest_code(db, user.id, purpose, method, binding)
    if latest is not None and latest.consumed_at is None:
        available = _aware(latest.created_at) + timedelta(seconds=RESEND_COOLDOWN_SECONDS)
        if available > now:
            raise TwoStepError(RESEND_COOLDOWN, "A code was just sent. Wait a moment "
                               "before asking for another.", 429,
                               retry_after=max(int((available - now).total_seconds()), 1))
    hour_ago = now - timedelta(hours=1)
    wait = _send_cap_reached(db, user, purpose, ip, now)
    if wait is not None:
        raise TwoStepError(SEND_LIMIT, "Too many codes were sent to this account in the "
                           "last hour. Try again later, or use another method.", 429,
                           retry_after=wait)
    # Housekeeping: rows too old to matter for the hourly count.
    db.execute(delete(TwoStepCode).where(TwoStepCode.user_id == user.id,
                                         TwoStepCode.created_at <= hour_ago)
               .execution_options(synchronize_session=False))
    # Only the newest code for THIS purpose and binding may ever verify. The
    # binding is part of the filter on purpose: a sign-in code belongs to one
    # challenge, and asking for a code on another challenge (which anyone who
    # knows the password can do) must not expire the one the owner is typing.
    db.execute(update(TwoStepCode)
               .where(TwoStepCode.user_id == user.id, TwoStepCode.purpose == purpose,
                      TwoStepCode.method == method, TwoStepCode.binding == binding,
                      TwoStepCode.consumed_at.is_(None),
                      TwoStepCode.expires_at > now)
               .values(expires_at=now).execution_options(synchronize_session=False))
    code = f"{secrets.randbelow(10 ** CODE_DIGITS):0{CODE_DIGITS}d}"
    expires = now + timedelta(seconds=CODE_TTL_SECONDS)
    row = TwoStepCode(id=uuid.uuid4(), user_id=user.id, purpose=purpose, method=method,
                      binding=binding,
                      code_hash=_code_hash(user.id, purpose, method, binding, code),
                      expires_at=expires, attempts=0, created_at=now,
                      ip=(ip or "")[:64] or None)
    db.add(row)
    db.commit()
    try:
        _deliver_code(user, method, code)
    except Exception as exc:  # EmailSendError / SmsSendError: provider text, never shown
        row.expires_at = now      # an undelivered code must not stay live
        db.commit()
        # The type only: a transport error's text can carry the address.
        logger.error("two_step.code_send_failed", method=method, error=type(exc).__name__)
        raise TwoStepError(SEND_FAILED, "We could not send the code right now. Try again, "
                           "or use another method.", 502) from None
    return {"status": "sent", "method": method,
            "destination": _masked_destination(user, method),
            "expires_at": expires.isoformat(),
            "resend_available_at": (now + timedelta(
                seconds=RESEND_COOLDOWN_SECONDS)).isoformat()}


def _sent_code_accept(db: Session, user: User, method: str, purpose: str, binding: str,
                      code: str | None, now: datetime) -> bool:
    """Is `code` the live code for this purpose? Raises CODE_EXPIRED when the
    only thing wrong is its age. A right code is consumed atomically."""
    row = _latest_code(db, user.id, purpose, method, binding)
    if row is None:
        return False
    state = code_state(db, row, now)
    if state == "expired":
        raise TwoStepError(CODE_EXPIRED, "That code has expired. Ask for a new one.")
    if state != "live":
        return False
    # Count the guess first, in one conditional UPDATE: a code gets
    # CODE_MAX_ATTEMPTS looks in total, however many requests race for them.
    reserved = db.execute(update(TwoStepCode)
                          .where(TwoStepCode.id == row.id,
                                 TwoStepCode.attempts < CODE_MAX_ATTEMPTS,
                                 TwoStepCode.consumed_at.is_(None))
                          .values(attempts=TwoStepCode.attempts + 1)
                          .execution_options(synchronize_session=False)).rowcount
    if not reserved:
        return False
    candidate = _digits(code)
    actual = _code_hash(user.id, purpose, method, binding, candidate) if candidate else ""
    if not actual or not hmac.compare_digest(row.code_hash, actual):
        return False
    claimed = db.execute(update(TwoStepCode)
                         .where(TwoStepCode.id == row.id, TwoStepCode.consumed_at.is_(None))
                         .values(consumed_at=now)
                         .execution_options(synchronize_session=False)).rowcount
    return bool(claimed)


# --------------------------------------------------------------------------
# Verifying a factor
# --------------------------------------------------------------------------


def _totp_accept(db: Session, row: TwoStepSettings, code: str | None, now: datetime) -> bool:
    from app.core import crypto  # noqa: PLC0415

    candidate = _digits(code)
    if not candidate or not row.secret_encrypted:
        return False
    step = _matching_step(crypto.decrypt(row.secret_encrypted), candidate, now)
    if step is None:
        return False
    # Replay: a step is accepted once, and never an older one after a newer.
    claimed = db.execute(
        update(TwoStepSettings)
        .where(TwoStepSettings.id == row.id,
               or_(TwoStepSettings.totp_last_step.is_(None),
                   TwoStepSettings.totp_last_step < step))
        .values(totp_last_step=step).execution_options(synchronize_session=False)).rowcount
    return bool(claimed)


def verify_factor(db: Session, user: User, method: str | None, code: str | None, *,
                  purpose: str, binding: str = "", request: Request | None = None,
                  now: datetime | None = None) -> str:
    """Prove a second factor for an account that has 2-step on. Returns the
    method used, or raises TwoStepError. Commits either way: a wrong code is
    counted towards the account lockout, a right one is consumed."""
    now = now or _now()
    row = _settings(db, user.id)
    methods = enabled_methods(row)
    if row is None or not methods:
        raise TwoStepError(NOT_ENABLED, "2-step verification is not on for this account.",
                           409)
    method = method or _preferred(row)
    if method != RECOVERY and method not in methods:
        raise TwoStepError(METHOD_NOT_ENABLED, "That method is not switched on for this "
                           "account.")
    scope = lock_scope(purpose)
    _reserve_attempt(db, row, now, scope)
    try:
        if method == TOTP:
            accepted = _totp_accept(db, row, code, now)
        elif method == RECOVERY:
            accepted = _recovery_accept(db, user, code, now)
        else:
            accepted = _sent_code_accept(db, user, method, purpose, binding, code, now)
    except TwoStepError:
        _refund_attempt(db, row, scope)     # an expired code is not a guess
        db.commit()
        raise
    if not accepted:
        _note_failure(db, user, row, now, scope)
        raise TwoStepError(CODE_INVALID, WRONG_CODE)
    _clear_failures(db, row, scope)
    db.flush()
    db.refresh(row)
    if method == RECOVERY:
        security_audit.record(
            db, action=security_audit.AUTH_TWO_STEP_RECOVERY_USED, request=request,
            user_id=user.id, target_type="user", target_id=user.id,
            details={"remaining": _recovery_remaining(db, user.id)})
    db.commit()
    return method


# --------------------------------------------------------------------------
# Enrolment
# --------------------------------------------------------------------------


def _notify(user: User, sentence: str) -> None:
    """Tell the account by email that its 2-step settings changed. Fixed
    wording, no code, no secret. Never raises: the change is already saved."""
    from app.services.email_sender import send_email  # noqa: PLC0415

    subject = "Your Vectorae 2-step verification settings changed"
    tail = ("If this was you, there is nothing to do. If it was not, change your "
            "password now from Settings, Security, and check where your account is "
            "signed in.")
    text = f"{sentence}\n\n{tail}\n"
    html = ('<!doctype html><html><body style="font-family:system-ui,-apple-system,'
            f"sans-serif\"><p>{sentence}</p><p>{tail}</p></body></html>")
    try:
        send_email(to=user.email, subject=subject, html=html, text=text)
    except Exception as exc:  # the change stands; only the notice is lost
        logger.error("two_step.notice_failed", error=type(exc).__name__)


_METHOD_WORDS = {TOTP: "an authenticator app", EMAIL: "codes by email",
                 SMS: "codes by text message"}


def _session_unknown() -> TwoStepError:
    return TwoStepError(SESSION_UNKNOWN, SESSION_UNKNOWN_MESSAGE, 409)


def _live_family(db: Session, user_id, family_id, now: datetime) -> bool:
    """Is this one of the account's own sign-ins, still live, and a web or
    app sign-in (not a connector)?"""
    if family_id is None:
        return False
    return db.execute(select(AuthSession.id).where(
        AuthSession.user_id == user_id, AuthSession.family_id == family_id,
        AuthSession.revoked_at.is_(None), AuthSession.expires_at > now,
        AuthSession.oauth_client_id.is_(None)).limit(1)).first() is not None


def _require_first_enrolment_session(db: Session, user: User, row: TwoStepSettings | None,
                                     keep_family_id, now: datetime) -> None:
    """The FIRST enrolment ends every other sign-in, so it must know which
    sign-in is making it. Refused -- before anything is shown, sent or
    consumed -- when it does not, rather than guessing."""
    if not enabled_methods(row) and not _live_family(db, user.id, keep_family_id, now):
        raise _session_unknown()


def _end_other_sign_ins(db: Session, user: User, keep_family_id, now: datetime) -> int:
    """2-step was just switched on: every OTHER sign-in of the account -- web,
    mobile and connected apps -- is ended, and the one that switched it on is
    the only one granted. A session that existed before never met the second
    step, so it must not go on renewing itself. API keys are separate
    credentials and are left alone. Returns how many sign-ins ended."""
    from app.services import auth_sessions  # noqa: PLC0415

    ended = auth_sessions.revoke_other_families(db, user.id, keep_family_id,
                                                ENABLED_REASON, now)
    db.execute(delete(TwoStepSessionGrant).where(TwoStepSessionGrant.user_id == user.id)
               .execution_options(synchronize_session=False))
    grant_family(db, user.id, keep_family_id, GRANT_ENROLLED_HERE)
    return ended


def _drop_other_pending(db: Session, user: User, row: TwoStepSettings, method: str,
                        now: datetime) -> None:
    """An enrolment STARTED while 2-step was off needed only the password. It
    must not be finished after 2-step is on, so the first method to be
    switched on discards every other half-finished one."""
    if method != TOTP:
        row.pending_secret_encrypted = None
        row.pending_secret_at = None
    db.execute(update(TwoStepCode)
               .where(TwoStepCode.user_id == user.id, TwoStepCode.purpose == ENROLL,
                      TwoStepCode.consumed_at.is_(None), TwoStepCode.expires_at > now)
               .values(expires_at=now).execution_options(synchronize_session=False))


def _enable(db: Session, user: User, row: TwoStepSettings, method: str, now: datetime,
            request: Request | None, keep_family_id=None) -> dict:
    """Switch `method` on. The FIRST method also creates the recovery codes
    (returned once) and ends every other sign-in. Commits, then notifies."""
    first = not enabled_methods(row)
    if first and not _live_family(db, user.id, keep_family_id, now):
        raise _session_unknown()
    setattr(row, f"{method}_enabled_at", now)
    if row.preferred_method not in METHODS or first:
        row.preferred_method = method
    _clear_failures(db, row, ACTION)
    out: dict = {"status": "enabled", "method": method}
    details: dict = {"method": method}
    if first:
        _drop_other_pending(db, user, row, method, now)
        out["recovery_codes"] = _new_recovery_codes(db, user.id)
        ended = _end_other_sign_ins(db, user, keep_family_id, now)
        out["other_sign_ins_ended"] = ended
        details["sign_ins_ended"] = ended
        # Its own row: auth_sessions refuses a pre-session refresh token
        # issued before it (auth_sessions.legacy_token_ended).
        security_audit.record(db, action=security_audit.AUTH_TWO_STEP_OTHERS_SIGNED_OUT,
                              request=request, user_id=user.id, target_type="user",
                              target_id=user.id, details={"sign_ins_ended": ended})
    security_audit.record(db, action=security_audit.AUTH_TWO_STEP_METHOD_ENABLED,
                          request=request, user_id=user.id, target_type="user",
                          target_id=user.id, details=details)
    db.commit()
    _notify(user, "2-step verification was switched on for your Vectorae account using "
            f"{_METHOD_WORDS[method]}. Every other device and connected app was signed "
            "out and has to sign in again. API keys were not changed." if first else
            f"A 2-step verification method was added to your Vectorae account: "
            f"{_METHOD_WORDS[method]}.")
    return out


def start_totp(db: Session, user: User, *, keep_family_id=None,
               now: datetime | None = None) -> dict:
    """A new authenticator secret, shown ONCE. Nothing is switched on until
    confirm_totp proves the app shows the right code. The caller (the route)
    has checked the password and, when 2-step is already on, a current second
    factor (require_factor_to_change)."""
    from app.core import crypto  # noqa: PLC0415

    now = now or _now()
    _require_first_enrolment_session(db, user, _settings(db, user.id), keep_family_id, now)
    row = _settings(db, user.id, create=True)
    if row.totp_enabled_at is not None:
        raise TwoStepError(ALREADY_ENABLED, "An authenticator app is already switched on. "
                           "Remove it first to set up a new one.", 409)
    secret = new_secret()
    row.pending_secret_encrypted = crypto.encrypt(secret)
    row.pending_secret_at = now
    db.commit()
    return {"secret": secret, "otpauth_uri": otpauth_uri(secret, user.email),
            "issuer": ISSUER, "account": user.email, "digits": CODE_DIGITS,
            "period_seconds": TOTP_STEP_SECONDS,
            "expires_in_seconds": PENDING_SECRET_TTL_SECONDS}


def confirm_totp(db: Session, user: User, code: str | None, *, keep_family_id=None,
                 request: Request | None = None, now: datetime | None = None) -> dict:
    from app.core import crypto  # noqa: PLC0415

    now = now or _now()
    row = _settings(db, user.id)
    if row is not None and row.totp_enabled_at is not None:
        raise TwoStepError(ALREADY_ENABLED, "An authenticator app is already switched on.",
                           409)
    started = _aware(row.pending_secret_at) if row is not None else None
    if (row is None or not row.pending_secret_encrypted or started is None
            or now - started > timedelta(seconds=PENDING_SECRET_TTL_SECONDS)):
        raise TwoStepError(NOT_STARTED, "Start setting up the authenticator app again: "
                           "the key shown earlier is no longer valid.", 409)
    _require_first_enrolment_session(db, user, row, keep_family_id, now)
    _reserve_attempt(db, row, now, ACTION)
    candidate = _digits(code)
    step = (_matching_step(crypto.decrypt(row.pending_secret_encrypted), candidate, now)
            if candidate else None)
    if step is None:
        _note_failure(db, user, row, now, ACTION)
        raise TwoStepError(CODE_INVALID, WRONG_CODE)
    db.flush()
    db.refresh(row)
    row.secret_encrypted = row.pending_secret_encrypted
    row.pending_secret_encrypted = None
    row.pending_secret_at = None
    row.totp_last_step = step        # the confirming code cannot sign in as well
    return _enable(db, user, row, TOTP, now, request, keep_family_id)


def start_sent_method(db: Session, user: User, method: str, *, keep_family_id=None,
                      now: datetime | None = None) -> dict:
    """Send the code that proves the account's email address or verified
    phone number can receive one. Same preconditions as start_totp."""
    now = now or _now()
    problem = _unavailable(user, method)
    if problem is not None:
        raise problem
    _require_first_enrolment_session(db, user, _settings(db, user.id), keep_family_id, now)
    row = _settings(db, user.id, create=True)
    if getattr(row, f"{method}_enabled_at") is not None:
        raise TwoStepError(ALREADY_ENABLED, "That method is already switched on.", 409)
    db.commit()
    return _issue_code(db, user, method, ENROLL, _binding(_destination(user, method)), now)


def confirm_sent_method(db: Session, user: User, method: str, code: str | None, *,
                        keep_family_id=None, request: Request | None = None,
                        now: datetime | None = None) -> dict:
    now = now or _now()
    row = _settings(db, user.id)
    if row is None:
        raise TwoStepError(NOT_STARTED, "Ask for a code first.", 409)
    if getattr(row, f"{method}_enabled_at") is not None:
        raise TwoStepError(ALREADY_ENABLED, "That method is already switched on.", 409)
    _require_first_enrolment_session(db, user, row, keep_family_id, now)
    _reserve_attempt(db, row, now, ACTION)
    try:
        accepted = _sent_code_accept(db, user, method, ENROLL,
                                     _binding(_destination(user, method)), code, now)
    except TwoStepError:
        _refund_attempt(db, row, ACTION)
        db.commit()
        raise
    if not accepted:
        _note_failure(db, user, row, now, ACTION)
        raise TwoStepError(CODE_INVALID, WRONG_CODE)
    db.flush()
    db.refresh(row)
    return _enable(db, user, row, method, now, request, keep_family_id)


def send_action_code(db: Session, user: User, method: str, *,
                     now: datetime | None = None) -> dict:
    """A code for proving the second factor while signed in (creating an API
    key, approving a connector, changing these settings)."""
    now = now or _now()
    row = _settings(db, user.id)
    if method not in SENT_METHODS or method not in enabled_methods(row):
        raise TwoStepError(METHOD_NOT_ENABLED, "That method is not switched on for this "
                           "account.")
    return _issue_code(db, user, method, ACTION, "", now)


def set_preferred(db: Session, user: User, method: str) -> dict:
    """Which method the sign-in page offers first. Caller has proved password
    and factor."""
    row = _settings(db, user.id)
    if method not in enabled_methods(row):
        raise TwoStepError(METHOD_NOT_ENABLED, "That method is not switched on for this "
                           "account.")
    row.preferred_method = method
    db.commit()
    return {"preferred": method}


# --------------------------------------------------------------------------
# Step-up: a fresh second factor for a sensitive action
# --------------------------------------------------------------------------


def step_up(db: Session, user: User, method: str | None, code: str | None, *,
            action: str, request: Request | None = None, must_be_enabled: bool = False,
            now: datetime | None = None) -> str | None:
    """Require a current second factor when 2-step is on. Returns the method
    used, or None when the account has 2-step off (nothing to prove). Records
    a passed or failed step-up. `action` is one of our own words (never input).
    """
    now = now or _now()
    row = _settings(db, user.id)
    methods = enabled_methods(row)
    if not methods:
        if must_be_enabled:
            raise TwoStepError(NOT_ENABLED, "2-step verification is not on for this "
                               "account.", 409)
        return None
    if not code:
        raise TwoStepError(REQUIRED, "Enter a current 2-step verification code to do "
                           "this.", 403,
                           extra={"methods": methods, "preferred": _preferred(row)})
    try:
        used = verify_factor(db, user, method, code, purpose=ACTION, request=request, now=now)
    except TwoStepError as exc:
        if exc.code == CODE_INVALID:
            security_audit.record(db, action=security_audit.AUTH_TWO_STEP_STEP_UP_FAILED,
                                  request=request, user_id=user.id, target_type="user",
                                  target_id=user.id, details={"action": action})
            db.commit()
        raise
    security_audit.record(db, action=security_audit.AUTH_TWO_STEP_STEP_UP_PASSED,
                          request=request, user_id=user.id, target_type="user",
                          target_id=user.id, details={"action": action, "method": used})
    db.commit()
    return used


def require_factor_to_change(db: Session, user: User, method: str | None,
                             code: str | None, *, action: str,
                             request: Request | None = None,
                             now: datetime | None = None) -> str | None:
    """The gate in front of ADDING to 2-step (a new method). While 2-step is
    off there is nothing to prove beyond the password the route has already
    checked (returns None). Once ANY method is on, a current second factor --
    or a recovery code -- is required, exactly as for removing one: otherwise
    whoever has the password and a live session could enrol a factor of their
    own and then use it to sign in and turn 2-step off."""
    if not is_enabled(db, user.id):
        return None
    return step_up(db, user, method, code, action=action, request=request,
                   must_be_enabled=True, now=now)


# --------------------------------------------------------------------------
# Recovery codes, removing a method, turning it off
# --------------------------------------------------------------------------


def regenerate_recovery_codes(db: Session, user: User, *,
                              request: Request | None = None) -> dict:
    """A new set; every older code stops working. Caller has proved password
    and factor."""
    codes = _new_recovery_codes(db, user.id)
    security_audit.record(db, action=security_audit.AUTH_TWO_STEP_RECOVERY_REGENERATED,
                          request=request, user_id=user.id, target_type="user",
                          target_id=user.id)
    db.commit()
    _notify(user, "New 2-step verification recovery codes were created for your Vectorae "
            "account. The older codes no longer work.")
    return {"recovery_codes": codes}


def _delete_everything(db: Session, user_id) -> None:
    for model in (TwoStepCode, TwoStepChallenge, TwoStepRecoveryCode, TwoStepSessionGrant,
                  TwoStepSettings):
        db.execute(delete(model).where(model.user_id == user_id)
                   .execution_options(synchronize_session=False))
    db.expire_all()


def turn_off(db: Session, user: User, *, request: Request | None = None) -> dict:
    """2-step off entirely: the secret, every code and every recovery code are
    deleted. Caller has proved password and factor."""
    methods = enabled_methods(_settings(db, user.id))
    _delete_everything(db, user.id)
    security_audit.record(db, action=security_audit.AUTH_TWO_STEP_DISABLED, request=request,
                          user_id=user.id, target_type="user", target_id=user.id,
                          details={"methods": ", ".join(methods)})
    db.commit()
    _notify(user, "2-step verification was turned off for your Vectorae account. Signing "
            "in now needs only your password.")
    return {"status": "disabled", "enabled": False, "methods_removed": methods}


def remove_method(db: Session, user: User, method: str, *,
                  request: Request | None = None) -> dict:
    """Switch one method off. Removing the last one turns 2-step off."""
    row = _settings(db, user.id)
    methods = enabled_methods(row)
    if method not in methods:
        raise TwoStepError(METHOD_NOT_ENABLED, "That method is not switched on for this "
                           "account.")
    if methods == [method]:
        return turn_off(db, user, request=request)
    setattr(row, f"{method}_enabled_at", None)
    if method == TOTP:
        row.secret_encrypted = None
        row.pending_secret_encrypted = None
        row.pending_secret_at = None
        row.totp_last_step = None
    else:
        db.execute(delete(TwoStepCode).where(TwoStepCode.user_id == user.id,
                                             TwoStepCode.method == method)
                   .execution_options(synchronize_session=False))
    row.preferred_method = _preferred(row)
    security_audit.record(db, action=security_audit.AUTH_TWO_STEP_METHOD_DISABLED,
                          request=request, user_id=user.id, target_type="user",
                          target_id=user.id, details={"method": method})
    db.commit()
    _notify(user, "A 2-step verification method was removed from your Vectorae account: "
            f"{_METHOD_WORDS[method]}.")
    return {"status": "method_removed", "enabled": True, "methods_removed": [method]}


def admin_reset(db: Session, target: User, admin: User, *, request: Request | None = None,
                now: datetime | None = None) -> dict:
    """An administrator turns 2-step off for someone who lost every factor.
    Every sign-in of that account is ended, the account is told by email, and
    the audit row names the administrator."""
    from app.services import auth_sessions  # noqa: PLC0415

    now = now or _now()
    methods = enabled_methods(_settings(db, target.id))
    if not methods:
        raise TwoStepError(NOT_ENABLED, "2-step verification is not on for this account.",
                           409)
    _delete_everything(db, target.id)
    revoked = auth_sessions.revoke_all_for_user(db, target.id, ADMIN_RESET_REASON, now)
    security_audit.record(db, action=security_audit.AUTH_TWO_STEP_ADMIN_RESET,
                          request=request, user_id=admin.id, owner_user_id=target.id,
                          target_type="user", target_id=target.id,
                          details={"methods": ", ".join(methods),
                                   "sessions_revoked": revoked})
    db.commit()
    logger.warning("two_step.admin_reset", admin_id=str(admin.id), user_id=str(target.id))
    _notify(target, "A Vectorae administrator turned off 2-step verification for your "
            "account and signed it out everywhere. Signing in now needs only your "
            "password. Switch 2-step verification on again from Settings, Security.")
    return {"status": "reset", "user_id": str(target.id), "methods_removed": methods,
            "sessions_revoked": revoked}


# --------------------------------------------------------------------------
# Sign-in: the challenge between the password and the session
# --------------------------------------------------------------------------


def start_challenge(db: Session, user: User, *, persistent: bool,
                    now: datetime | None = None) -> dict | None:
    """The /auth/login answer for an account with 2-step on, or None when it
    is off (the caller then signs in as before). Commits."""
    now = now or _now()
    row = _settings(db, user.id)
    methods = enabled_methods(row)
    if not methods:
        return None
    db.execute(delete(TwoStepChallenge).where(TwoStepChallenge.user_id == user.id,
                                              TwoStepChallenge.expires_at <= now)
               .execution_options(synchronize_session=False))
    expires = now + timedelta(seconds=CHALLENGE_TTL_SECONDS)
    challenge = TwoStepChallenge(id=uuid.uuid4(), user_id=user.id, persistent=persistent,
                                 attempts=0, sends=0, expires_at=expires, created_at=now)
    db.add(challenge)
    db.commit()
    token = jwt.encode({"sub": str(user.id), "typ": CHALLENGE_TYP, "jti": str(challenge.id),
                        "iat": now, "exp": expires}, _signing_secret(), algorithm="HS256")
    return {"two_factor_required": True, "challenge": token, "methods": methods,
            "preferred": _preferred(row)}


def _dead() -> TwoStepError:
    return TwoStepError(CHALLENGE_INVALID, CHALLENGE_DEAD)


def _load_challenge(db: Session, token: str | None,
                    now: datetime) -> tuple[TwoStepChallenge, User]:
    from app.services.account_erasure import is_tombstone  # noqa: PLC0415
    from app.services.auth_sessions import _issued_before_password_change  # noqa: PLC0415

    if not token or len(token) > 2048:
        raise _dead()
    try:
        # Expiry is checked against the row and `now` below, not the wall clock.
        claims = jwt.decode(token, _signing_secret(), algorithms=["HS256"],
                            options={"verify_exp": False, "verify_iat": False,
                                     "require": ["sub", "jti", "iat"]})
        if claims.get("typ") != CHALLENGE_TYP:
            raise _dead()
        challenge_id = uuid.UUID(str(claims["jti"]))
        user_id = uuid.UUID(str(claims["sub"]))
    except (jwt.InvalidTokenError, ValueError):
        raise _dead() from None
    row = db.get(TwoStepChallenge, challenge_id)
    if (row is None or row.user_id != user_id or row.consumed_at is not None
            or _aware(row.expires_at) <= now or row.attempts >= CHALLENGE_MAX_ATTEMPTS):
        raise _dead()
    user = db.get(User, user_id)
    if user is None or is_tombstone(user) or _issued_before_password_change(user, claims):
        raise _dead()
    # Suspended between the password and the code: nothing more happens for
    # this account -- no code is sent, no session is created.
    if user.is_suspended:
        raise AccountSuspended()
    return row, user


def send_login_code(db: Session, token: str | None, method: str, *,
                    ip: str | None = None, now: datetime | None = None) -> dict:
    """Email or text a code for a live challenge."""
    now = now or _now()
    challenge, user = _load_challenge(db, token, now)
    if method not in SENT_METHODS or method not in enabled_methods(_settings(db, user.id)):
        raise TwoStepError(METHOD_NOT_ENABLED, "That method is not switched on for this "
                           "account.")
    # Counted first, in one conditional UPDATE (see _reserve_attempt). It also
    # requires the challenge to be unconsumed: complete_login may finish the
    # sign-in between the read in _load_challenge and this line.
    reserved = db.execute(update(TwoStepChallenge)
                          .where(TwoStepChallenge.id == challenge.id,
                                 TwoStepChallenge.consumed_at.is_(None),
                                 TwoStepChallenge.sends < CHALLENGE_MAX_SENDS)
                          .values(sends=TwoStepChallenge.sends + 1)
                          .execution_options(synchronize_session=False)).rowcount
    if not reserved:
        consumed = db.execute(select(TwoStepChallenge.consumed_at)
                              .where(TwoStepChallenge.id == challenge.id)).scalar_one_or_none()
        if consumed is not None:
            raise _dead()
        raise TwoStepError(SEND_LIMIT, "No more codes can be sent for this sign-in. Sign "
                           "in again with your password.", 429,
                           retry_after=CHALLENGE_TTL_SECONDS)
    try:
        return _issue_code(db, user, method, LOGIN, str(challenge.id), now, ip=ip)
    except TwoStepError as exc:
        if exc.code != SEND_FAILED:      # nothing was sent: the slot is given back
            db.execute(update(TwoStepChallenge)
                       .where(TwoStepChallenge.id == challenge.id,
                              TwoStepChallenge.sends > 0)
                       .values(sends=TwoStepChallenge.sends - 1)
                       .execution_options(synchronize_session=False))
        db.commit()
        raise


def complete_login(db: Session, token: str | None, method: str | None, code: str | None, *,
                   request: Request | None = None,
                   now: datetime | None = None) -> tuple[User, bool, str]:
    """Verify the second step for a challenge. Returns (user, keep me signed
    in, method used); the caller creates the session. Raises TwoStepError."""
    now = now or _now()
    challenge, user = _load_challenge(db, token, now)
    # Count the guess BEFORE looking at the code, in one conditional UPDATE:
    # a challenge gets CHALLENGE_MAX_ATTEMPTS guesses in total, however many
    # requests race for them (the read in _load_challenge is not the limit).
    reserved = db.execute(update(TwoStepChallenge)
                          .where(TwoStepChallenge.id == challenge.id,
                                 TwoStepChallenge.attempts < CHALLENGE_MAX_ATTEMPTS,
                                 TwoStepChallenge.consumed_at.is_(None),
                                 TwoStepChallenge.expires_at > now)
                          .values(attempts=TwoStepChallenge.attempts + 1)
                          .execution_options(synchronize_session=False)).rowcount
    if not reserved:
        db.commit()
        raise _dead()
    try:
        used = verify_factor(db, user, method, code, purpose=LOGIN,
                             binding=str(challenge.id), request=request, now=now)
    except TwoStepError as exc:
        if exc.code != CODE_INVALID:
            # Not a guess (locked, expired code, method off): give it back.
            db.execute(update(TwoStepChallenge)
                       .where(TwoStepChallenge.id == challenge.id,
                              TwoStepChallenge.attempts > 0)
                       .values(attempts=TwoStepChallenge.attempts - 1)
                       .execution_options(synchronize_session=False))
            db.commit()
            if exc.code == NOT_ENABLED:
                raise _dead() from None      # switched off meanwhile: sign in again
            raise
        db.refresh(challenge)
        left = max(CHALLENGE_MAX_ATTEMPTS - challenge.attempts, 0)
        security_audit.record(db, action=security_audit.AUTH_TWO_STEP_FAILED,
                              request=request, user_id=user.id, target_type="user",
                              target_id=user.id,
                              details={"method": method if method in (*METHODS, RECOVERY)
                                       else "unknown", "attempts_left": left})
        db.commit()
        if left <= 0:
            raise TwoStepError(CHALLENGE_INVALID, TOO_MANY_WRONG) from None
        exc.extra = {"attempts_left": left}
        raise
    claimed = db.execute(update(TwoStepChallenge)
                         .where(TwoStepChallenge.id == challenge.id,
                                TwoStepChallenge.consumed_at.is_(None))
                         .values(consumed_at=now)
                         .execution_options(synchronize_session=False)).rowcount
    db.commit()
    if not claimed:
        raise _dead()
    return user, bool(challenge.persistent), used


# --------------------------------------------------------------------------
# Which sign-ins may renew themselves
# --------------------------------------------------------------------------


def grant_family(db: Session, user_id, family_id, reason: str) -> None:
    """Record that this sign-in may be refreshed while 2-step is on. Does not
    commit. Idempotent."""
    exists = db.execute(select(TwoStepSessionGrant.id).where(
        TwoStepSessionGrant.family_id == family_id)).first()
    if exists is None:
        db.add(TwoStepSessionGrant(id=uuid.uuid4(), user_id=user_id, family_id=family_id,
                                   reason=reason))
        db.flush()


def session_allowed(db: Session, user_id, family_id) -> bool:
    """May this sign-in renew its tokens? Always, while 2-step is off. While
    it is on: only one that passed the second step, or the one that switched
    2-step on (every other sign-in was ended at that moment)."""
    if not is_enabled(db, user_id):
        return True
    return db.execute(select(TwoStepSessionGrant.id).where(
        TwoStepSessionGrant.user_id == user_id,
        TwoStepSessionGrant.family_id == family_id)).first() is not None


def rotate_secrets(db: Session) -> dict[str, int]:
    """Re-encrypt every stored authenticator secret with the current primary
    key. Does not commit. NOTHING calls this: `rotate_all_secrets` rotates the
    2-step columns through app/core/crypto.py ENCRYPTED_COLUMNS instead
    (docs/features/key-rotation.md)."""
    from app.core import crypto  # noqa: PLC0415

    rotated = failed = 0
    for row in db.execute(select(TwoStepSettings)).scalars():
        for column in ("secret_encrypted", "pending_secret_encrypted"):
            value = getattr(row, column)
            if not value:
                continue
            try:
                setattr(row, column, crypto.encrypt(crypto.decrypt(value)))
                rotated += 1
            except Exception as exc:
                logger.error("two_step.rotation_failed", settings_id=str(row.id),
                             error=type(exc).__name__)
                failed += 1
    return {"rotated": rotated, "failed": failed}
