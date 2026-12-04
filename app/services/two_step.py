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
account's second step for LOCK_SECONDS (time-boxed: nobody is locked out for
ever); SENDS_PER_HOUR bounds emailed and texted codes per account.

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

GRANT_SECOND_STEP = "second_step"
GRANT_PRE_EXISTING = "pre_existing"
ADMIN_RESET_REASON = "two_step_admin_reset"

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

ERROR_CODES = (
    API_KEY_REFUSED, PASSWORD_INCORRECT, REQUIRED, CODE_INVALID, CODE_EXPIRED, LOCKED,
    CHALLENGE_INVALID, RESEND_COOLDOWN, SEND_LIMIT, SEND_FAILED, METHOD_NOT_ENABLED,
    ALREADY_ENABLED, NOT_STARTED, NOT_ENABLED, SMS_NOT_CONFIGURED, PHONE_NOT_VERIFIED,
    EMAIL_UNAVAILABLE,
)

WRONG_CODE = "That code is not right. Check it and try again."
CHALLENGE_DEAD = "This sign-in has expired or was already used. Sign in again."
TOO_MANY_WRONG = "Too many wrong codes. Sign in again with your password."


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
    locked = _aware(row.locked_until) if row is not None else None
    return {
        "enabled": bool(enabled_methods(row)),
        "methods": methods,
        "preferred": _preferred(row) if row is not None else None,
        "recovery_codes_remaining": _recovery_remaining(db, user.id),
        "locked_until": locked.isoformat() if locked is not None and locked > now else None,
        "code_ttl_seconds": CODE_TTL_SECONDS,
        "resend_cooldown_seconds": RESEND_COOLDOWN_SECONDS,
    }


# --------------------------------------------------------------------------
# Lockout (per account, in the database)
# --------------------------------------------------------------------------


def _check_lock(row: TwoStepSettings, now: datetime) -> None:
    locked = _aware(row.locked_until)
    if locked is not None and locked > now:
        wait = max(int((locked - now).total_seconds()), 1)
        raise TwoStepError(LOCKED, "Too many wrong codes. 2-step verification is paused "
                           "for this account for a few minutes; try again later.", 429,
                           retry_after=wait)


def _note_failure(db: Session, row: TwoStepSettings, now: datetime) -> None:
    """Count one wrong code; lock the second step at the threshold. Commits."""
    started = _aware(row.failed_window_started_at)
    if started is None or now - started > timedelta(seconds=LOCK_WINDOW_SECONDS):
        db.execute(update(TwoStepSettings).where(TwoStepSettings.id == row.id)
                   .values(failed_attempts=1, failed_window_started_at=now)
                   .execution_options(synchronize_session=False))
    else:
        # In SQL, so two concurrent wrong codes both count.
        db.execute(update(TwoStepSettings).where(TwoStepSettings.id == row.id)
                   .values(failed_attempts=TwoStepSettings.failed_attempts + 1)
                   .execution_options(synchronize_session=False))
    db.flush()
    db.refresh(row)
    if row.failed_attempts >= LOCK_THRESHOLD:
        row.locked_until = now + timedelta(seconds=LOCK_SECONDS)
        row.failed_attempts = 0
        row.failed_window_started_at = None
        logger.warning("two_step.locked", user_id=str(row.user_id))
    db.commit()


def _clear_failures(row: TwoStepSettings) -> None:
    if row.failed_attempts or row.failed_window_started_at is not None:
        row.failed_attempts = 0
        row.failed_window_started_at = None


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


def _issue_code(db: Session, user: User, method: str, purpose: str, binding: str,
                now: datetime) -> dict:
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
    sent = db.execute(select(func.count(), func.min(TwoStepCode.created_at))
                      .where(TwoStepCode.user_id == user.id,
                             TwoStepCode.created_at > hour_ago)).one()
    if int(sent[0]) >= SENDS_PER_HOUR:
        oldest = _aware(sent[1]) or now
        wait = max(int((oldest + timedelta(hours=1) - now).total_seconds()), 1)
        raise TwoStepError(SEND_LIMIT, "Too many codes were sent to this account in the "
                           "last hour. Try again later, or use another method.", 429,
                           retry_after=wait)
    # Housekeeping: rows too old to matter for the hourly count.
    db.execute(delete(TwoStepCode).where(TwoStepCode.user_id == user.id,
                                         TwoStepCode.created_at <= hour_ago)
               .execution_options(synchronize_session=False))
    # Only the newest code for a purpose may ever verify.
    db.execute(update(TwoStepCode)
               .where(TwoStepCode.user_id == user.id, TwoStepCode.purpose == purpose,
                      TwoStepCode.method == method, TwoStepCode.consumed_at.is_(None),
                      TwoStepCode.expires_at > now)
               .values(expires_at=now).execution_options(synchronize_session=False))
    code = f"{secrets.randbelow(10 ** CODE_DIGITS):0{CODE_DIGITS}d}"
    expires = now + timedelta(seconds=CODE_TTL_SECONDS)
    row = TwoStepCode(id=uuid.uuid4(), user_id=user.id, purpose=purpose, method=method,
                      binding=binding,
                      code_hash=_code_hash(user.id, purpose, method, binding, code),
                      expires_at=expires, attempts=0, created_at=now)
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
    candidate = _digits(code)
    actual = _code_hash(user.id, purpose, method, binding, candidate) if candidate else ""
    if not actual or not hmac.compare_digest(row.code_hash, actual):
        db.execute(update(TwoStepCode).where(TwoStepCode.id == row.id)
                   .values(attempts=TwoStepCode.attempts + 1)
                   .execution_options(synchronize_session=False))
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
    _check_lock(row, now)
    try:
        if method == TOTP:
            accepted = _totp_accept(db, row, code, now)
        elif method == RECOVERY:
            accepted = _recovery_accept(db, user, code, now)
        else:
            accepted = _sent_code_accept(db, user, method, purpose, binding, code, now)
    except TwoStepError:
        db.commit()
        raise
    if not accepted:
        _note_failure(db, row, now)
        raise TwoStepError(CODE_INVALID, WRONG_CODE)
    db.refresh(row)
    _clear_failures(row)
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


def _grant_live_sign_ins(db: Session, user_id) -> None:
    """2-step was just switched on: the sign-ins that already exist keep
    working (a product choice, stated on the screen). Each gets a grant."""
    families = db.execute(
        select(AuthSession.family_id).where(AuthSession.user_id == user_id,
                                            AuthSession.revoked_at.is_(None)).distinct()
    ).scalars().all()
    for family_id in families:
        grant_family(db, user_id, family_id, GRANT_PRE_EXISTING)


def _enable(db: Session, user: User, row: TwoStepSettings, method: str, now: datetime,
            request: Request | None) -> dict:
    """Switch `method` on. The FIRST method also creates the recovery codes
    (returned once) and grants the existing sign-ins. Commits, then notifies."""
    first = not enabled_methods(row)
    setattr(row, f"{method}_enabled_at", now)
    if row.preferred_method not in METHODS or first:
        row.preferred_method = method
    _clear_failures(row)
    out: dict = {"status": "enabled", "method": method}
    if first:
        out["recovery_codes"] = _new_recovery_codes(db, user.id)
        _grant_live_sign_ins(db, user.id)
    security_audit.record(db, action=security_audit.AUTH_TWO_STEP_METHOD_ENABLED,
                          request=request, user_id=user.id, target_type="user",
                          target_id=user.id, details={"method": method})
    db.commit()
    _notify(user, "2-step verification was switched on for your Vectorae account using "
            f"{_METHOD_WORDS[method]}." if first else
            f"A 2-step verification method was added to your Vectorae account: "
            f"{_METHOD_WORDS[method]}.")
    return out


def start_totp(db: Session, user: User, *, now: datetime | None = None) -> dict:
    """A new authenticator secret, shown ONCE. Nothing is switched on until
    confirm_totp proves the app shows the right code."""
    from app.core import crypto  # noqa: PLC0415

    now = now or _now()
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


def confirm_totp(db: Session, user: User, code: str | None, *,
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
    _check_lock(row, now)
    candidate = _digits(code)
    step = (_matching_step(crypto.decrypt(row.pending_secret_encrypted), candidate, now)
            if candidate else None)
    if step is None:
        _note_failure(db, row, now)
        raise TwoStepError(CODE_INVALID, WRONG_CODE)
    row.secret_encrypted = row.pending_secret_encrypted
    row.pending_secret_encrypted = None
    row.pending_secret_at = None
    row.totp_last_step = step        # the confirming code cannot sign in as well
    return _enable(db, user, row, TOTP, now, request)


def start_sent_method(db: Session, user: User, method: str, *,
                      now: datetime | None = None) -> dict:
    """Send the code that proves the account's email address or verified
    phone number can receive one."""
    now = now or _now()
    problem = _unavailable(user, method)
    if problem is not None:
        raise problem
    row = _settings(db, user.id, create=True)
    if getattr(row, f"{method}_enabled_at") is not None:
        raise TwoStepError(ALREADY_ENABLED, "That method is already switched on.", 409)
    db.commit()
    return _issue_code(db, user, method, ENROLL, _binding(_destination(user, method)), now)


def confirm_sent_method(db: Session, user: User, method: str, code: str | None, *,
                        request: Request | None = None, now: datetime | None = None) -> dict:
    now = now or _now()
    row = _settings(db, user.id)
    if row is None:
        raise TwoStepError(NOT_STARTED, "Ask for a code first.", 409)
    if getattr(row, f"{method}_enabled_at") is not None:
        raise TwoStepError(ALREADY_ENABLED, "That method is already switched on.", 409)
    _check_lock(row, now)
    try:
        accepted = _sent_code_accept(db, user, method, ENROLL,
                                     _binding(_destination(user, method)), code, now)
    except TwoStepError:
        db.commit()
        raise
    if not accepted:
        _note_failure(db, row, now)
        raise TwoStepError(CODE_INVALID, WRONG_CODE)
    db.refresh(row)
    return _enable(db, user, row, method, now, request)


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
    return row, user


def send_login_code(db: Session, token: str | None, method: str, *,
                    now: datetime | None = None) -> dict:
    """Email or text a code for a live challenge."""
    now = now or _now()
    challenge, user = _load_challenge(db, token, now)
    if method not in SENT_METHODS or method not in enabled_methods(_settings(db, user.id)):
        raise TwoStepError(METHOD_NOT_ENABLED, "That method is not switched on for this "
                           "account.")
    if challenge.sends >= CHALLENGE_MAX_SENDS:
        raise TwoStepError(SEND_LIMIT, "No more codes can be sent for this sign-in. Sign "
                           "in again with your password.", 429,
                           retry_after=CHALLENGE_TTL_SECONDS)
    out = _issue_code(db, user, method, LOGIN, str(challenge.id), now)
    db.execute(update(TwoStepChallenge).where(TwoStepChallenge.id == challenge.id)
               .values(sends=TwoStepChallenge.sends + 1)
               .execution_options(synchronize_session=False))
    db.commit()
    return out


def complete_login(db: Session, token: str | None, method: str | None, code: str | None, *,
                   request: Request | None = None,
                   now: datetime | None = None) -> tuple[User, bool, str]:
    """Verify the second step for a challenge. Returns (user, keep me signed
    in, method used); the caller creates the session. Raises TwoStepError."""
    now = now or _now()
    challenge, user = _load_challenge(db, token, now)
    try:
        used = verify_factor(db, user, method, code, purpose=LOGIN,
                             binding=str(challenge.id), request=request, now=now)
    except TwoStepError as exc:
        if exc.code == NOT_ENABLED:
            raise _dead() from None      # switched off meanwhile: sign in again
        if exc.code != CODE_INVALID:
            raise
        db.execute(update(TwoStepChallenge).where(TwoStepChallenge.id == challenge.id)
                   .values(attempts=TwoStepChallenge.attempts + 1)
                   .execution_options(synchronize_session=False))
        db.flush()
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
    it is on: only one that passed the second step, or that already existed
    when 2-step was switched on."""
    if not is_enabled(db, user_id):
        return True
    return db.execute(select(TwoStepSessionGrant.id).where(
        TwoStepSessionGrant.user_id == user_id,
        TwoStepSessionGrant.family_id == family_id)).first() is not None


def rotate_secrets(db: Session) -> dict[str, int]:
    """Re-encrypt every stored authenticator secret with the current primary
    key (app/core/crypto.py rotate_all_secrets calls this). Does not commit."""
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
