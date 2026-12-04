"""
Fernet-based encryption for secrets stored at rest in PostgreSQL.

All integration tokens (Gmail OAuth refresh_token, WhatsApp access_token,
Apollo API key, Hunter API key, Calendly token) are encrypted before being
written to the DB and decrypted on read.

Key management:
  - Primary key: ENCRYPTION_KEY env var (base64-url-encoded 32-byte key)
  - Rotation: use ENCRYPTION_KEY_PREVIOUS to decrypt old values while re-encrypting
    with the new key. After the rotation the old key is MOVED to
    LINK_TOKEN_KEYS_RETIRED, never deleted (see "Link tokens" below and
    SECURITY.md).

TWO KINDS OF CIPHERTEXT, TWO KEY SETS (docs/features/key-rotation.md)
  - Data at rest (`encrypt` / `decrypt`): columns in the database. Read with
    ENCRYPTION_KEY, then ENCRYPTION_KEY_PREVIOUS. A rotation re-encrypts
    every one, so nothing else is ever needed -- and a retired key does NOT
    decrypt data at rest.
  - Link tokens (`encrypt_link_json` / `decrypt_link_json`): tokens that
    LEAVE the system inside a link -- the unsubscribe link in every email,
    WhatsApp opt-in links, video page links, OAuth `state`. A rotation
    cannot re-encrypt a link a recipient already holds, so these verify
    under LINK_TOKEN_KEY (when set), ENCRYPTION_KEY, ENCRYPTION_KEY_PREVIOUS
    and every key in LINK_TOKEN_KEYS_RETIRED -- except OAuth `state`, which
    is never in delivered mail and reads with `allow_retired=False` (never
    under a retired key). New ones are minted under LINK_TOKEN_KEY when it is
    set, else under ENCRYPTION_KEY.

Generating a key:
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

NEVER commit the generated key to version control.
"""
from __future__ import annotations

import base64
import hmac
import os
from functools import lru_cache
from typing import Optional

from cryptography.fernet import Fernet, MultiFernet, InvalidToken

from app.core.logging import get_logger

logger = get_logger("core.crypto")


class EncryptionKeyError(Exception):
    """Raised when the encryption key is missing or invalid."""
    pass


@lru_cache(maxsize=1)
def _get_fernet() -> MultiFernet:
    """
    Build a MultiFernet from ENCRYPTION_KEY (primary) and optionally
    ENCRYPTION_KEY_PREVIOUS (for rotation grace period).

    MultiFernet.encrypt() always uses the first key.
    MultiFernet.decrypt() tries all keys in order — so old values encrypted
    with the previous key continue to decrypt during rotation.
    """
    primary_key = os.getenv("ENCRYPTION_KEY", "")
    if not primary_key:
        raise EncryptionKeyError(
            "ENCRYPTION_KEY environment variable is not set. "
            "Run: python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
        )

    try:
        primary_fernet = Fernet(primary_key.encode() if isinstance(primary_key, str) else primary_key)
    except Exception as e:
        raise EncryptionKeyError(f"ENCRYPTION_KEY is not a valid Fernet key: {e}") from e

    fernets = [primary_fernet]

    previous_key = os.getenv("ENCRYPTION_KEY_PREVIOUS", "")
    if previous_key:
        try:
            previous_fernet = Fernet(
                previous_key.encode() if isinstance(previous_key, str) else previous_key
            )
            fernets.append(previous_fernet)
            logger.info("crypto.previous_key_loaded_for_rotation")
        except Exception as e:
            logger.warning("crypto.previous_key_invalid", error=str(e))

    return MultiFernet(fernets)


def encrypt(plaintext: str) -> str:
    """
    Encrypt a plaintext string and return a base64-encoded ciphertext string.
    Safe to store in a TEXT column.
    """
    if not plaintext:
        return plaintext
    fernet = _get_fernet()
    ciphertext_bytes = fernet.encrypt(plaintext.encode("utf-8"))
    return ciphertext_bytes.decode("utf-8")


def decrypt(ciphertext: str) -> str:
    """
    Decrypt a ciphertext string (output of encrypt()) back to plaintext.
    Raises InvalidToken if the ciphertext is corrupt or the key is wrong.
    """
    if not ciphertext:
        return ciphertext
    fernet = _get_fernet()
    try:
        plaintext_bytes = fernet.decrypt(ciphertext.encode("utf-8"))
        return plaintext_bytes.decode("utf-8")
    except InvalidToken as e:
        logger.error("crypto.decryption_failed", error="InvalidToken — key mismatch or corrupt data")
        raise


def encrypt_json(data: dict) -> str:
    """Encrypt a JSON-serializable dict. Convenience wrapper around encrypt()."""
    import json
    return encrypt(json.dumps(data))


def decrypt_json(ciphertext: str) -> dict:
    """Decrypt a ciphertext produced by encrypt_json() back to a dict."""
    import json
    return json.loads(decrypt(ciphertext))


# --------------------------------------------------------------------------
# Link tokens: ciphertext that leaves the system inside a link
# --------------------------------------------------------------------------
#
# An unsubscribe link must work for as long as the email exists, and no
# rotation can reach a link that has been delivered. So link tokens are
# VERIFIED under more keys than data at rest is: a key retired from data use
# stays in LINK_TOKEN_KEYS_RETIRED for verification only. The token format is
# unchanged (Fernet), so every link already delivered keeps working.

#: Setting NAMES (values are never logged, returned or compared in the clear).
LINK_TOKEN_KEY_SETTING = "LINK_TOKEN_KEY"
LINK_TOKEN_KEYS_RETIRED_SETTING = "LINK_TOKEN_KEYS_RETIRED"


def _setting(name: str) -> str:
    """One of the two link-key settings, read through app.config.settings."""
    from app.config import settings  # noqa: PLC0415 -- config imports nothing from here

    return (getattr(settings, name, "") or "").strip()


def _fernet_or_none(key: str) -> Fernet | None:
    try:
        return Fernet(key.encode())
    except Exception:  # noqa: BLE001 -- not a Fernet key; the caller counts it
        return None


def retired_link_keys() -> tuple[list[Fernet], int]:
    """(usable retired keys in the order listed, how many entries are not
    valid Fernet keys). The list is comma-separated; blanks are ignored."""
    usable: list[Fernet] = []
    invalid = 0
    for entry in _setting(LINK_TOKEN_KEYS_RETIRED_SETTING).split(","):
        entry = entry.strip()
        if not entry:
            continue
        fernet = _fernet_or_none(entry)
        if fernet is None:
            invalid += 1
        else:
            usable.append(fernet)
    return usable, invalid


def _link_mint_fernet() -> Fernet:
    """The key a NEW link token is minted under: LINK_TOKEN_KEY when it is
    set (it does not rotate with the data key), else ENCRYPTION_KEY. An
    invalid LINK_TOKEN_KEY raises: minting under a different key than the
    operator configured would hide the mistake."""
    dedicated = _setting(LINK_TOKEN_KEY_SETTING)
    if dedicated:
        fernet = _fernet_or_none(dedicated)
        if fernet is None:
            raise EncryptionKeyError(f"{LINK_TOKEN_KEY_SETTING} is not a valid Fernet key.")
        return fernet
    return _primary_fernet()


def _link_verify_fernets(*, allow_retired: bool = True) -> list[Fernet]:
    """Every key a link token may have been minted under, newest first:
    LINK_TOKEN_KEY, ENCRYPTION_KEY, ENCRYPTION_KEY_PREVIOUS, then (unless
    allow_retired is False) the retired list. An unusable optional key is
    skipped, never fatal: one bad entry must not break every other link."""
    fernets: list[Fernet] = []
    dedicated = _fernet_or_none(_setting(LINK_TOKEN_KEY_SETTING)) \
        if _setting(LINK_TOKEN_KEY_SETTING) else None
    if dedicated is not None:
        fernets.append(dedicated)
    fernets.append(_primary_fernet())
    previous = os.getenv("ENCRYPTION_KEY_PREVIOUS", "").strip()
    if previous:
        fernet = _fernet_or_none(previous)
        if fernet is not None:
            fernets.append(fernet)
    if allow_retired:
        fernets.extend(retired_link_keys()[0])
    return fernets


def encrypt_link_json(data: dict) -> str:
    """Mint a link token (unsubscribe, opt-in, video page, OAuth state)."""
    import json

    return _link_mint_fernet().encrypt(json.dumps(data).encode("utf-8")).decode("utf-8")


def decrypt_link_json(token: str, *, allow_retired: bool = True) -> dict:
    """Read a link token minted by `encrypt_link_json` -- or, before it
    existed, by `encrypt_json`; the format is the same. Raises InvalidToken
    when no configured key made it. Logs nothing: a bad token in a public
    URL is ordinary, and the token itself must not reach a log.

    allow_retired=False is for tokens that are never in delivered mail
    (OAuth `state`): they read only under the keys a token minted during a
    rotation overlap could have been made with, never under a retired key,
    which exists only so links already delivered keep working."""
    import json

    if not token:
        raise InvalidToken
    return json.loads(MultiFernet(_link_verify_fernets(allow_retired=allow_retired))
                      .decrypt(token.encode("utf-8")).decode("utf-8"))


#: EVERY column that holds Fernet ciphertext under ENCRYPTION_KEY, as
#: (table, column, flag column or None). `rotate_all_secrets` re-encrypts
#: exactly these. The flag column, when set, names a boolean on the same row
#: that says whether the value is ciphertext at all
#: (tool_integration_settings.config_value is plain text unless is_encrypted).
#:
#: tests/test_key_rotation.py scans the models and FAILS when a column named
#: like ciphertext (`*_ciphertext`, `*_encrypted`, `encrypted_*`) is in
#: neither this list nor ROTATED_ELSEWHERE: a secret added tomorrow cannot be
#: silently left under the old key, which is what had happened to every
#: mailbox credential (the rotation covered integration_tokens and the 2-step
#: secrets only).
ENCRYPTED_COLUMNS: tuple[tuple[str, str, str | None], ...] = (
    ("integration_tokens", "encrypted_value", None),
    ("gmail_accounts", "token_ciphertext", None),
    ("microsoft365_accounts", "token_ciphertext", None),
    ("custom_smtp_accounts", "smtp_password_ciphertext", None),
    ("webhook_targets", "secret_encrypted", None),
    ("tool_integration_settings", "config_value", "is_encrypted"),
    # The 2-step authenticator secrets. They used to be handed to
    # two_step.rotate_secrets (still defined, called by nothing), which
    # re-encrypts every value on every run and
    # cannot count without writing; here they get the same dry run,
    # "already current" check and per-row report as every other column.
    ("two_step_settings", "secret_encrypted", None),
    ("two_step_settings", "pending_secret_encrypted", None),
)

#: Ciphertext columns re-encrypted by their own service instead of by
#: rotate_all_secrets. Empty: every ciphertext column is in ENCRYPTED_COLUMNS.
ROTATED_ELSEWHERE: frozenset[tuple[str, str]] = frozenset()

#: At most this many unreadable rows are named in one report (table, column
#: and row id -- never the value). The count is always complete.
UNREADABLE_REPORT_LIMIT = 200

#: Why a rotation was refused (ERRORS.md).
NO_PREVIOUS_KEY = "rotation_no_previous_key"
PREVIOUS_KEY_INVALID = "rotation_previous_key_invalid"
PREVIOUS_KEY_IS_CURRENT = "rotation_previous_key_is_current"


class RotationRefused(Exception):
    """There is nothing to rotate FROM. `code` is one of the three above."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _primary_fernet() -> Fernet:
    """The primary key ALONE: what a value must decrypt under once
    ENCRYPTION_KEY_PREVIOUS is removed."""
    primary_key = os.getenv("ENCRYPTION_KEY", "")
    if not primary_key:
        raise EncryptionKeyError("ENCRYPTION_KEY environment variable is not set.")
    try:
        return Fernet(primary_key.encode())
    except Exception as e:
        raise EncryptionKeyError(f"ENCRYPTION_KEY is not a valid Fernet key: {e}") from e


def previous_key_state() -> str:
    """`not_set`, `invalid`, `same_as_current` or `ready` -- the state of
    ENCRYPTION_KEY_PREVIOUS, by NAME; the value goes nowhere."""
    previous = os.getenv("ENCRYPTION_KEY_PREVIOUS", "").strip()
    if not previous:
        return "not_set"
    if _fernet_or_none(previous) is None:
        return "invalid"
    if hmac.compare_digest(previous.encode(), os.getenv("ENCRYPTION_KEY", "").strip().encode()):
        return "same_as_current"
    return "ready"


def require_previous_key() -> None:
    """Raise RotationRefused unless there is a usable, different previous key."""
    state = previous_key_state()
    if state == "not_set":
        raise RotationRefused(
            NO_PREVIOUS_KEY,
            "ENCRYPTION_KEY_PREVIOUS is not set, so there is no old key to rotate from. "
            "Put the NEW key in ENCRYPTION_KEY and the OLD key in ENCRYPTION_KEY_PREVIOUS "
            "on the API and the worker, redeploy both, then run this again.")
    if state == "invalid":
        raise RotationRefused(
            PREVIOUS_KEY_INVALID,
            "ENCRYPTION_KEY_PREVIOUS is not a valid Fernet key, so values under the old "
            "key cannot be read. Paste the old key again, exactly.")
    if state == "same_as_current":
        raise RotationRefused(
            PREVIOUS_KEY_IS_CURRENT,
            "ENCRYPTION_KEY_PREVIOUS is the same key as ENCRYPTION_KEY, so there is "
            "nothing to rotate. ENCRYPTION_KEY must hold the NEW key.")


def scan_column(db_session, table_name: str, column_name: str, flag: str | None, *,
                write: bool) -> tuple[dict[str, int], list[str]]:
    """Classify every value in one column and, when `write`, re-encrypt the
    ones still under the previous key.

    Returns ({"rotated", "current", "failed"}, [row ids no key can read]).
    `current` already decrypts under the primary key alone, so a second run
    changes nothing. `rotated` decrypts only with the previous key: with
    `write` it is re-encrypted under the primary key, without it only
    counted -- the two runs count the same rows. `failed` decrypts under no
    DATA key (a retired link key is deliberately not tried): the value is
    left exactly as it is -- never overwritten, never set to NULL -- and the
    row id is returned. NULL and empty values are skipped. Logs the row id
    and the error TYPE only. Does not commit."""
    from sqlalchemy import select, update

    from app.db.base import Base

    counts = {"rotated": 0, "current": 0, "failed": 0}
    unreadable: list[str] = []
    table = Base.metadata.tables.get(table_name)
    if table is None or column_name not in table.c:
        return counts, unreadable
    column = table.c[column_name]
    query = select(table.c.id, column).where(column.is_not(None)).order_by(table.c.id)
    if flag is not None:
        query = query.where(table.c[flag].is_(True))
    primary = _primary_fernet()
    for row_id, value in db_session.execute(query).all():
        if not value:
            continue
        try:
            primary.decrypt(value.encode("utf-8"))
            counts["current"] += 1
            continue
        except Exception:  # noqa: BLE001 -- not under the primary key: decided below
            pass
        try:
            plaintext = _get_fernet().decrypt(value.encode("utf-8")).decode("utf-8")
        except Exception as e:  # noqa: BLE001 -- no data key reads it
            logger.error("crypto.rotation_failed", table=table_name, column=column_name,
                         row_id=str(row_id), error=type(e).__name__)
            counts["failed"] += 1
            unreadable.append(str(row_id))
            continue
        if write:
            db_session.execute(
                update(table).where(table.c.id == row_id)
                .values({column_name: encrypt(plaintext)})
                .execution_options(synchronize_session=False))
        counts["rotated"] += 1
    return counts, unreadable


def _rotate_column(db_session, table_name: str, column_name: str,
                   flag: str | None) -> dict[str, int]:
    """Re-encrypt one column under the primary key (see scan_column)."""
    return scan_column(db_session, table_name, column_name, flag, write=True)[0]


def rotate_all_secrets(db_session, *, dry_run: bool = False) -> dict:
    """
    Re-encrypt EVERY stored secret from the old key to the new key: each
    column in ENCRYPTED_COLUMNS (integration tokens, Gmail and Microsoft 365
    token sets, SMTP mailbox passwords, webhook signing secrets, encrypted
    tool settings, the 2-step authenticator secrets).

    Call via POST /admin/rotate-encryption-key, AFTER the operator has put
    the new key in ENCRYPTION_KEY and the old one in ENCRYPTION_KEY_PREVIOUS
    on the API and the worker (SECURITY.md). Raises RotationRefused when
    there is no usable, different previous key.

    `dry_run=True` writes nothing and returns the same counts the real run
    would. The real run commits one column at a time, so a failure part-way
    leaves the columns before it rotated and the rest untouched; running it
    again finishes the job, and a second complete run rotates nothing.

    Returns {"dry_run", "rotated", "failed", "tables": {"<table>.<column>":
    {"rotated", "current", "failed"}}, "unreadable": [{"table", "column",
    "row_id"}], "unreadable_truncated", "errors": [{"table", "column",
    "error"}]}. `failed` values decrypt under no data key: they are named by
    table and row id, never by value, and are left untouched. No value, key
    or plaintext is in the result or in a log line.

    NOT COVERED, and it cannot be: tokens that have already LEFT the system
    (the unsubscribe link in every delivered email, WhatsApp opt-in and
    video links, OAuth state). They are read by `decrypt_link_json`, which
    also accepts the keys in LINK_TOKEN_KEYS_RETIRED -- so the old key is
    MOVED there after this run, never deleted (SECURITY.md).
    """
    _get_fernet.cache_clear()  # force re-read of new key config
    require_previous_key()

    rotated = 0
    failed = 0
    tables: dict[str, dict[str, int]] = {}
    unreadable: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    for table_name, column_name, flag in ENCRYPTED_COLUMNS:
        name = f"{table_name}.{column_name}"
        try:
            counts, bad_ids = scan_column(db_session, table_name, column_name, flag,
                                          write=not dry_run)
            if not dry_run:
                db_session.commit()         # one column, one transaction
        except Exception as e:  # noqa: BLE001 -- this column is left as it was
            db_session.rollback()
            logger.error("crypto.rotation_column_failed", table=table_name,
                         column=column_name, error=type(e).__name__)
            errors.append({"table": table_name, "column": column_name,
                           "error": type(e).__name__})
            tables[name] = {"rotated": 0, "current": 0, "failed": 0}
            continue
        tables[name] = counts
        rotated += counts["rotated"]
        failed += counts["failed"]
        unreadable.extend({"table": table_name, "column": column_name, "row_id": row_id}
                          for row_id in bad_ids)

    logger.info("crypto.rotation_complete", rotated=rotated, failed=failed,
                dry_run=dry_run, column_errors=len(errors))
    return {"dry_run": dry_run, "rotated": rotated, "failed": failed, "tables": tables,
            "unreadable": unreadable[:UNREADABLE_REPORT_LIMIT],
            "unreadable_truncated": len(unreadable) > UNREADABLE_REPORT_LIMIT,
            "errors": errors}
