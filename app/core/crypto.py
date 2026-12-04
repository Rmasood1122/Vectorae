"""
Fernet-based encryption for secrets stored at rest in PostgreSQL.

All integration tokens (Gmail OAuth refresh_token, WhatsApp access_token,
Apollo API key, Hunter API key, Calendly token) are encrypted before being
written to the DB and decrypted on read.

Key management:
  - Primary key: ENCRYPTION_KEY env var (base64-url-encoded 32-byte key)
  - Rotation: use ENCRYPTION_KEY_PREVIOUS to decrypt old values while re-encrypting
    with the new key. After rotation, ENCRYPTION_KEY_PREVIOUS can be cleared.

Generating a key:
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

NEVER commit the generated key to version control.
"""
from __future__ import annotations

import base64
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
)

#: Ciphertext columns re-encrypted by their own service, which
#: rotate_all_secrets calls (app/services/two_step.py rotate_secrets).
ROTATED_ELSEWHERE: frozenset[tuple[str, str]] = frozenset({
    ("two_step_settings", "secret_encrypted"),
    ("two_step_settings", "pending_secret_encrypted"),
})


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


def _rotate_column(db_session, table_name: str, column_name: str,
                   flag: str | None) -> dict[str, int]:
    """Re-encrypt one column under the primary key. NULL and empty values are
    skipped; a value that already decrypts under the primary key alone is
    left as it is (`current`), so a second run changes nothing; a value that
    decrypts under no loaded key is counted `failed` and left untouched. Logs
    the row id and the error TYPE only. Does not commit."""
    from sqlalchemy import select, update

    from app.db.base import Base

    counts = {"rotated": 0, "current": 0, "failed": 0}
    table = Base.metadata.tables.get(table_name)
    if table is None or column_name not in table.c:
        return counts
    column = table.c[column_name]
    query = select(table.c.id, column).where(column.is_not(None))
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
        except InvalidToken:
            pass
        except Exception:
            pass                        # not text / not a token: decided below
        try:
            plaintext = _get_fernet().decrypt(value.encode("utf-8")).decode("utf-8")
            db_session.execute(
                update(table).where(table.c.id == row_id)
                .values({column_name: encrypt(plaintext)})
                .execution_options(synchronize_session=False))
            counts["rotated"] += 1
        except Exception as e:
            logger.error("crypto.rotation_failed", table=table_name, column=column_name,
                         row_id=str(row_id), error=type(e).__name__)
            counts["failed"] += 1
    return counts


def rotate_all_secrets(db_session) -> dict:
    """
    Re-encrypt EVERY stored secret from the old key to the new key: each
    column in ENCRYPTED_COLUMNS (integration tokens, Gmail and Microsoft 365
    token sets, SMTP mailbox passwords, webhook signing secrets, encrypted
    tool settings) and the 2-step authenticator secrets.

    Call via POST /admin/rotate-encryption-key (which handles key swap in env).
    Returns {"rotated": N, "failed": M, "tables": {"<table>.<column>":
    {"rotated", "current", "failed"}}}. `current` rows already decrypt under
    the new key alone, so running it twice is safe and the second run rotates
    nothing. DO NOT remove ENCRYPTION_KEY_PREVIOUS while `failed` is not 0.

    Steps:
      1. Set ENCRYPTION_KEY = new_key and ENCRYPTION_KEY_PREVIOUS = old_key in env
      2. Call this function — it decrypts with the old key (via MultiFernet) and
         re-encrypts with the new primary key
      3. Verify all tokens are accessible
      4. Remove ENCRYPTION_KEY_PREVIOUS from env

    NOT COVERED, and it cannot be: tokens that have already LEFT the system
    are ciphertext too -- the unsubscribe link in every delivered email
    (sequence_engine.make_unsubscribe_token), WhatsApp opt-in and video links,
    OAuth state. Re-encrypting a database copy does not change the link a
    recipient holds, so those stop decrypting the moment
    ENCRYPTION_KEY_PREVIOUS is removed. See SECURITY.md before step 4.

    See SECURITY.md for the full rotation procedure.
    """
    _get_fernet.cache_clear()  # force re-read of new key config

    rotated = 0
    failed = 0
    tables: dict[str, dict[str, int]] = {}
    for table_name, column_name, flag in ENCRYPTED_COLUMNS:
        counts = _rotate_column(db_session, table_name, column_name, flag)
        tables[f"{table_name}.{column_name}"] = counts
        rotated += counts["rotated"]
        failed += counts["failed"]

    # 2-step verification: the authenticator secrets in two_step_settings
    # (docs/features/two-step-verification.md).
    from app.services import two_step

    two_step_result = two_step.rotate_secrets(db_session)
    tables["two_step_settings"] = {"rotated": two_step_result["rotated"],
                                   "failed": two_step_result["failed"]}
    rotated += two_step_result["rotated"]
    failed += two_step_result["failed"]

    db_session.commit()
    logger.info("crypto.rotation_complete", rotated=rotated, failed=failed)
    return {"rotated": rotated, "failed": failed, "tables": tables}
