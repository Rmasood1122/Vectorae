"""Rotating ENCRYPTION_KEY: the read-only pre-flight, the run, and what the
operator does next (SECURITY.md, docs/features/key-rotation.md).

The key itself is changed by a person, in the hosting dashboard, on the API
and the worker. Nothing here reads a key from anywhere but the process's own
configuration, and nothing here returns, logs or stores one: every answer is
a NAME, a count, a state word or a row id.

    preflight(db)            read-only: does everything decrypt, and would
                             links already delivered still verify?
    run(db, dry_run=...)     crypto.rotate_all_secrets plus the next steps
"""

from __future__ import annotations

import os

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import crypto
from app.core.logging import get_logger
from app.db.models import Message

logger = get_logger("services.key_rotation")

#: The audit action of a rotation run (security_audit_events.action).
AUDIT_KEY_ROTATED = "admin.encryption_key_rotated"
AUDIT_KEY_ROTATION_DRY_RUN = "admin.encryption_key_rotation_dry_run"

#: How many delivered emails the pre-flight reads from each end (newest and
#: oldest) to check that the unsubscribe link in them still verifies.
DELIVERED_SAMPLE = 50

#: What to do after a real run that left nothing behind, in order. Variable
#: NAMES only.
NEXT_STEPS_DONE = (
    "1. Check that sending still works: GET /health/channels, or send one test email.",
    "2. On the API service AND on the worker service: copy the value of "
    "ENCRYPTION_KEY_PREVIOUS to the END of LINK_TOKEN_KEYS_RETIRED (a comma between "
    "keys). Do this BEFORE step 3. Never delete that key: the unsubscribe link in every "
    "email already delivered is encrypted under it.",
    "3. On the API service AND on the worker service: clear ENCRYPTION_KEY_PREVIOUS.",
    "4. Redeploy the API first, then the worker.",
    "5. Open GET /admin/encryption-key/preflight and confirm safe_to_rotate_again is "
    "true and delivered_links.unverifiable is 0.",
)
NEXT_STEPS_DRY_RUN = (
    "Nothing was changed. If `failed` is 0, run it for real: POST "
    "/admin/rotate-encryption-key with {\"dry_run\": false}.",
)
NEXT_STEPS_INCOMPLETE = (
    "Do NOT clear ENCRYPTION_KEY_PREVIOUS. Some values could not be read with either "
    "key (see `unreadable`: table and row id) or a column failed (see `errors`). They "
    "were left exactly as they were. Each unreadable row is a credential the owner must "
    "enter again (reconnect the mailbox or integration); then run this again -- it is "
    "safe to repeat.",
)


def _key_states() -> dict:
    """The state of every key setting, by NAME. Never a value."""
    current = os.getenv("ENCRYPTION_KEY", "").strip()
    if not current:
        current_state = "not_set"
    else:
        current_state = "valid" if crypto._fernet_or_none(current) else "invalid"
    dedicated = crypto._setting(crypto.LINK_TOKEN_KEY_SETTING)
    if not dedicated:
        dedicated_state = "not_set"
    else:
        dedicated_state = "valid" if crypto._fernet_or_none(dedicated) else "invalid"
    retired, invalid = crypto.retired_link_keys()
    return {
        "ENCRYPTION_KEY": current_state,
        "ENCRYPTION_KEY_PREVIOUS": crypto.previous_key_state(),
        crypto.LINK_TOKEN_KEY_SETTING: dedicated_state,
        crypto.LINK_TOKEN_KEYS_RETIRED_SETTING: {"usable": len(retired), "invalid": invalid},
    }


def _link_round_trip() -> bool:
    """A link token minted now verifies now, under the configured key set."""
    try:
        probe = {"purpose": "preflight"}
        return crypto.decrypt_link_json(crypto.encrypt_link_json(probe)) == probe
    except Exception as exc:  # noqa: BLE001 -- reported as False, never raised
        logger.error("key_rotation.link_round_trip_failed", error=type(exc).__name__)
        return False


def _delivered_links(db: Session) -> dict:
    """Do the unsubscribe links in mail ALREADY SENT still verify?

    Every sent email's unsubscribe token is kept on its row
    (messages.unsubscribe_token). This reads the newest and the oldest
    DELIVERED_SAMPLE of them and tries each against the configured key set.
    It is the only place a key removed too early can be SEEN: a process
    cannot know what a variable used to hold, but a link it can no longer
    read is evidence. Deployment-wide and counts only: no token, address or
    message id is returned or logged.

    A sample, not a proof: at most 2 x DELIVERED_SAMPLE messages, and an
    erased account's rows no longer hold a token (account_erasure clears it).
    """
    base = select(Message.id, Message.unsubscribe_token).where(
        Message.sent_at.is_not(None), Message.unsubscribe_token.is_not(None))
    tokens: dict = {}
    for query in (base.order_by(Message.sent_at.desc()).limit(DELIVERED_SAMPLE),
                  base.order_by(Message.sent_at.asc()).limit(DELIVERED_SAMPLE)):
        for message_id, token in db.execute(query).all():
            tokens[message_id] = token
    checked = unverifiable = 0
    for token in tokens.values():
        if not token:
            continue
        checked += 1
        try:
            crypto.decrypt_link_json(token)
        except Exception:  # noqa: BLE001 -- no configured key made this link
            unverifiable += 1
    return {"checked": checked, "unverifiable": unverifiable,
            "sample_per_end": DELIVERED_SAMPLE}


def preflight(db: Session) -> dict:
    """Read-only report an operator reads BEFORE changing any variable, and
    again after a rotation. Writes nothing; returns no value, key or token.

    `safe_to_rotate`: every stored secret decrypts with the configured data
    keys and link tokens verify -- generating a new key and starting the
    procedure will not lose anything.
    `rotation_in_progress`: ENCRYPTION_KEY_PREVIOUS is set and usable.
    `pending`: values still under the previous key (a rotation run will move
    them).
    """
    crypto._get_fernet.cache_clear()
    keys = _key_states()
    problems: list[str] = []
    columns: dict[str, dict[str, int]] = {}
    unreadable: list[dict[str, str]] = []
    pending = 0

    if keys["ENCRYPTION_KEY"] != "valid":
        problems.append("ENCRYPTION_KEY is not set or is not a valid Fernet key: nothing "
                        "can be decrypted.")
    else:
        for table_name, column_name, flag in crypto.ENCRYPTED_COLUMNS:
            counts, bad_ids = crypto.scan_column(db, table_name, column_name, flag,
                                                 write=False)
            columns[f"{table_name}.{column_name}"] = {
                "values": counts["current"] + counts["rotated"] + counts["failed"],
                "under_current_key": counts["current"],
                "under_previous_key": counts["rotated"],
                "unreadable": counts["failed"],
            }
            pending += counts["rotated"]
            unreadable.extend({"table": table_name, "column": column_name, "row_id": row_id}
                              for row_id in bad_ids)
        if unreadable:
            problems.append(
                f"{len(unreadable)} stored value(s) cannot be decrypted with any configured "
                "data key (see `unreadable`: table and row id). Rotating will not fix or "
                "lose them, but each is a credential that already does not work; the owner "
                "must enter it again.")

    if keys["ENCRYPTION_KEY_PREVIOUS"] == "invalid":
        problems.append("ENCRYPTION_KEY_PREVIOUS is set but is not a valid Fernet key.")
    if keys["ENCRYPTION_KEY_PREVIOUS"] == "same_as_current":
        problems.append("ENCRYPTION_KEY_PREVIOUS is the same key as ENCRYPTION_KEY: "
                        "clear it, or put the NEW key in ENCRYPTION_KEY.")
    if keys[crypto.LINK_TOKEN_KEY_SETTING] == "invalid":
        problems.append("LINK_TOKEN_KEY is set but is not a valid Fernet key: no new "
                        "unsubscribe link can be created, so no email can be sent.")
    if keys[crypto.LINK_TOKEN_KEYS_RETIRED_SETTING]["invalid"]:
        problems.append(
            f"{keys[crypto.LINK_TOKEN_KEYS_RETIRED_SETTING]['invalid']} entry(ies) in "
            "LINK_TOKEN_KEYS_RETIRED are not valid Fernet keys: links made under them do "
            "not verify. Paste each old key again, exactly, separated by commas.")

    link_ok = keys["ENCRYPTION_KEY"] == "valid" and _link_round_trip()
    if keys["ENCRYPTION_KEY"] == "valid" and not link_ok:
        problems.append("A link token minted now does not verify: unsubscribe links in "
                        "new email would not work.")
    delivered = (_delivered_links(db) if keys["ENCRYPTION_KEY"] == "valid"
                 else {"checked": 0, "unverifiable": 0, "sample_per_end": DELIVERED_SAMPLE})
    if delivered["unverifiable"]:
        problems.append(
            f"{delivered['unverifiable']} of {delivered['checked']} sampled emails already "
            "sent carry an unsubscribe link that NO configured key can read. A key those "
            "emails were sent under is missing: put it back, in LINK_TOKEN_KEYS_RETIRED, on "
            "the API and the worker. Until then those recipients cannot unsubscribe.")

    in_progress = keys["ENCRYPTION_KEY_PREVIOUS"] == "ready"
    safe = not problems
    return {
        "safe_to_rotate": safe and not in_progress,
        "rotation_in_progress": in_progress,
        # After a finished rotation: nothing pending, nothing wrong, previous cleared.
        "safe_to_rotate_again": safe and not in_progress and pending == 0,
        "pending": pending,
        "keys": keys,
        "columns": columns,
        "unreadable": unreadable[:crypto.UNREADABLE_REPORT_LIMIT],
        "unreadable_truncated": len(unreadable) > crypto.UNREADABLE_REPORT_LIMIT,
        "link_tokens": {"round_trip": link_ok,
                        "verification_keys": (len(crypto._link_verify_fernets())
                                              if keys["ENCRYPTION_KEY"] == "valid" else 0)},
        "delivered_links": delivered,
        "problems": problems,
    }


def run(db: Session, *, dry_run: bool) -> dict:
    """One rotation run (or its dry run) and what to do next. Raises
    crypto.RotationRefused when there is no usable previous key."""
    result = crypto.rotate_all_secrets(db, dry_run=dry_run)
    complete = result["failed"] == 0 and not result["errors"]
    if not complete:
        steps = NEXT_STEPS_INCOMPLETE
    elif dry_run:
        steps = NEXT_STEPS_DRY_RUN
    else:
        steps = NEXT_STEPS_DONE
    return {**result, "status": "ok" if complete else "incomplete",
            "next_steps": list(steps)}


def audit_details(result: dict) -> dict:
    """Counts only, for the audit row: no table row id, no value."""
    return {"dry_run": bool(result["dry_run"]), "rotated": int(result["rotated"]),
            "failed": int(result["failed"]), "column_errors": len(result["errors"]),
            "columns": len(result["tables"])}
