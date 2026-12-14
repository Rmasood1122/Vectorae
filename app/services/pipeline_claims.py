"""Once-only claims for Run Pipeline v2 jobs.

    if pipeline_claims.claim(db, "run", run_id, "kickoff:owner"):
        ... send the mail; on a failed send: pipeline_claims.release(...)

WHY. A job that does something and THEN records that it did it repeats the
thing when a worker dies in between -- the daily call sheet mailed the same
lead twice that way (MEMORY M-110). `claim` writes the record first, in its
own commit, and the table's UNIQUE (scope, scope_id, key) lets the database
decide between two workers. The price is the other failure: a worker that
dies between the claim and the thing leaves a claim for something that never
happened. A caller that can tell (a send that raised) calls `release`.

`claim` and `release` COMMIT the session they are given, and `claim` rolls it
back when it loses. Call them with no unflushed work of your own pending, or
on a session of their own.

Scopes are free text of at most 40 characters; the ones in use are named
here so two callers do not invent two spellings. Holds no personal data: an
id as text and a short key. Tenancy is the caller's: a `scope_id` is an id
the caller has already ownership-checked (R-C4).
"""
from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import PipelineClaim

logger = get_logger(__name__)

SCOPE_RUN = "run"                # scope_id = pipeline_runs.id
SCOPE_STRATEGY = "strategy"      # scope_id = strategies.id

SCOPE_MAX = 40
SCOPE_ID_MAX = 64
KEY_MAX = 60


class ClaimRefused(ValueError):
    """A scope, id or key that is empty or longer than its column. SQLite
    does not enforce a String length, so it is checked here (MEMORY M-100)."""


def _text(value, limit: int, what: str) -> str:
    text = "" if value is None else str(value).strip()
    if not text or len(text) > limit:
        raise ClaimRefused(f"{what} must be 1 to {limit} characters")
    return text


def _parts(scope, scope_id, key) -> tuple[str, str, str]:
    return (_text(scope, SCOPE_MAX, "scope"), _text(scope_id, SCOPE_ID_MAX, "scope_id"),
            _text(key, KEY_MAX, "key"))


def claim(db: Session, scope, scope_id, key) -> bool:
    """Take the claim. True = it is now ours and is COMMITTED; False = it was
    already taken (the session is rolled back). Any other database error
    propagates: a claim that could not be asked is not a claim."""
    scope, scope_id, key = _parts(scope, scope_id, key)
    db.add(PipelineClaim(scope=scope, scope_id=scope_id, key=key))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return False
    return True


def release(db: Session, scope, scope_id, key) -> bool:
    """Give a claim back (the thing it guarded did not happen). Commits.
    True when a row was removed."""
    scope, scope_id, key = _parts(scope, scope_id, key)
    removed = db.execute(
        delete(PipelineClaim).where(PipelineClaim.scope == scope,
                                    PipelineClaim.scope_id == scope_id,
                                    PipelineClaim.key == key)
        .execution_options(synchronize_session=False)).rowcount or 0
    db.commit()
    return bool(removed)


def is_claimed(db: Session, scope, scope_id, key) -> bool:
    scope, scope_id, key = _parts(scope, scope_id, key)
    return db.execute(
        select(PipelineClaim.id).where(PipelineClaim.scope == scope,
                                       PipelineClaim.scope_id == scope_id,
                                       PipelineClaim.key == key).limit(1)
    ).first() is not None


def last_key(db: Session, scope, scope_id, prefix: str = "") -> str | None:
    """The most recently taken key of this scope that starts with `prefix`,
    or None. Newest by `created_at`, then by key, so two claims written in
    the same instant still answer the same way twice. `prefix` is matched
    literally (no wildcard is read from it)."""
    scope = _text(scope, SCOPE_MAX, "scope")
    scope_id = _text(scope_id, SCOPE_ID_MAX, "scope_id")
    prefix = str(prefix or "")
    rows = db.execute(
        select(PipelineClaim.key, PipelineClaim.created_at)
        .where(PipelineClaim.scope == scope, PipelineClaim.scope_id == scope_id)
        .order_by(PipelineClaim.created_at.desc(), PipelineClaim.key.desc())
    ).all()
    for key, _created in rows:
        if key.startswith(prefix):
            return key
    return None


def keys(db: Session, scope, scope_id, prefix: str = "") -> list[str]:
    """Every key taken for this scope that starts with `prefix`, sorted."""
    scope = _text(scope, SCOPE_MAX, "scope")
    scope_id = _text(scope_id, SCOPE_ID_MAX, "scope_id")
    prefix = str(prefix or "")
    return sorted(key for key in db.execute(
        select(PipelineClaim.key).where(PipelineClaim.scope == scope,
                                        PipelineClaim.scope_id == scope_id)
    ).scalars() if key.startswith(prefix))


def for_run(db: Session):
    """`(claim, release)` in the shape `run_notice.deliver` takes:
    `claim(run_id, key) -> bool` and `release(run_id, key)`."""
    return (lambda run_id, key: claim(db, SCOPE_RUN, run_id, key),
            lambda run_id, key: release(db, SCOPE_RUN, run_id, key))
