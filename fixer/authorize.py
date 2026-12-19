"""What a person has actually decided. Nothing is implied by silence.

A grant names the fix AND the exact finding, is spent when it is used, and
dies on its own.

That shape is deliberate. A grant that says "this fix type is allowed" is a
standing permission, and this product already shipped one of those by
accident: ``set_auto_run_schedule`` silently creates a 30-day send
pre-authorization as an undocumented side effect, so one call turns a quiet
account into a month of unattended mail. A Fixer with a blanket per-fix
grant is the same mistake in miniature -- authorize pausing one overlapping
cadence and you have authorized pausing every cadence the Doctor ever
reports.
"""
from __future__ import annotations

import time
from typing import Callable

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Engine

from auditor.persist import auditor_authorizations

#: Hours, not days. A grant cannot be made to last a month by asking nicely.
MAX_GRANT_SECONDS = 8 * 3600


class SqlAuthorizations:
    """Durable grants. The same interface the Fixer reads."""

    def __init__(self, engine: Engine, *, now: Callable[[], int] | None = None):
        self.engine = engine
        self._now = now or (lambda: int(time.time()))

    def grant(self, fix_id: str, fingerprint: str, *, valid_for: int,
              by: str) -> None:
        if not by.strip():
            raise ValueError("an authorization nobody is named on is not one")
        if valid_for <= 0 or valid_for > MAX_GRANT_SECONDS:
            raise ValueError(
                f"valid_for must be between 1 and {MAX_GRANT_SECONDS} seconds")
        at = self._now()
        with self.engine.begin() as conn:
            conn.execute(insert(auditor_authorizations).values(
                fix_id=fix_id, fingerprint=fingerprint, granted_by=by.strip(),
                granted_at=at, expires_at=at + valid_for))

    def _live(self, fix_id: str, fingerprint: str):
        with self.engine.begin() as conn:
            return conn.execute(select(auditor_authorizations).where(
                auditor_authorizations.c.fix_id == fix_id,
                auditor_authorizations.c.fingerprint == fingerprint,
                auditor_authorizations.c.consumed_at.is_(None),
                auditor_authorizations.c.expires_at > self._now())).first()

    def allows(self, fix_id: str, fingerprint: str) -> bool:
        return self._live(fix_id, fingerprint) is not None

    def consume(self, fix_id: str, fingerprint: str) -> bool:
        """Spend the grant. False when there was none to spend."""
        row = self._live(fix_id, fingerprint)
        if row is None:
            return False
        with self.engine.begin() as conn:
            conn.execute(update(auditor_authorizations)
                         .where(auditor_authorizations.c.id == row.id)
                         .values(consumed_at=self._now()))
        return True

    def granted_by(self, fix_id: str, fingerprint: str) -> str | None:
        row = self._live(fix_id, fingerprint)
        return row.granted_by if row else None


class NoAuthorizations:
    """The default: nothing is authorized, ever."""

    def allows(self, fix_id: str, fingerprint: str) -> bool:
        return False

    def consume(self, fix_id: str, fingerprint: str) -> bool:
        return False

    def granted_by(self, fix_id: str, fingerprint: str) -> str | None:
        return None
