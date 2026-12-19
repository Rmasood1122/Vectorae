"""Persistence for the auditor's own findings.

Its OWN metadata and its own tables. Nothing here joins Vectorae's
migration chain, which must stay linear and single-headed -- two revisions
chained to one parent have crash-looped production here before.

Why persist at all: in memory, nothing can resolve across real time,
because the process that saw the defect is gone by the next sweep. Self
resolution is the feature that keeps this from becoming a second backlog,
and it only works if a finding outlives a restart.

The duplicate is refused by an INDEX, not by application code. A partial
unique index over the open statuses, the shape used for the first-touch
race: the database arbitrates the claim, because application-side checks
lose races. A test drops the index and asserts the refusal stops working,
so the guarantee cannot quietly become application code in a database's
clothes.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict

from sqlalchemy import (
    Column, Index, Integer, MetaData, String, Table, Text, delete, insert,
    select, update,
)
from sqlalchemy.engine import Engine

from auditor.record import Escalation, Evidence, Observation, Option, Subject, severity
from auditor.sweep import (
    OPEN_STATUSES, RESOLVE_AFTER_SWEEPS, DuplicateFinding, Finding, Store,
    fingerprint, state_hash,
)

METADATA = MetaData()

_ADDRESS = re.compile(r"[^\s@]+@[^\s@]+\.[A-Za-z]{2,}")


class RefusedPii(Exception):
    """Something shaped like a recipient address reached the store (R-S5)."""


auditor_findings = Table(
    "auditor_findings", METADATA,
    Column("id", Integer, primary_key=True),
    Column("fingerprint", String(64), nullable=False),
    Column("check_id", String(80), nullable=False),
    Column("status", String(20), nullable=False),
    Column("severity", String(20), nullable=False),
    Column("first_seen", Integer, nullable=False),
    Column("last_seen", Integer, nullable=False),
    Column("absent_sweeps", Integer, nullable=False, default=0),
    Column("resolved_by", String(20)),
    Column("acknowledged_state", String(64)),
    Column("observation_json", Text, nullable=False),
)

# THE constraint. Resolved and rejected rows sit outside the predicate, so a
# defect that returns gets a fresh row with a fresh first_seen.
Index("uq_auditor_open_finding", auditor_findings.c.fingerprint, unique=True,
      sqlite_where=auditor_findings.c.status.in_(OPEN_STATUSES),
      postgresql_where=auditor_findings.c.status.in_(OPEN_STATUSES))

auditor_sweeps = Table(
    "auditor_sweeps", METADATA,
    Column("sweep_no", Integer, primary_key=True),
)

auditor_authorizations = Table(
    "auditor_authorizations", METADATA,
    Column("id", Integer, primary_key=True),
    Column("fix_id", String(80), nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("granted_by", String(120), nullable=False),
    Column("granted_at", Integer, nullable=False),
    Column("expires_at", Integer, nullable=False),
    Column("consumed_at", Integer),
)

# One LIVE grant per (fix, finding). A second grant for the same pair while
# one is unspent is refused by the database, so a double-click cannot buy
# two attempts.
Index("uq_auditor_live_grant", auditor_authorizations.c.fix_id,
      auditor_authorizations.c.fingerprint, unique=True,
      sqlite_where=auditor_authorizations.c.consumed_at.is_(None),
      postgresql_where=auditor_authorizations.c.consumed_at.is_(None))

auditor_fix_attempts = Table(
    "auditor_fix_attempts", METADATA,
    Column("id", Integer, primary_key=True),
    Column("fingerprint", String(64), nullable=False),
    Column("fix_id", String(80)),
    Column("sweep_no", Integer, nullable=False),
    Column("result", String(30), nullable=False),
    Column("detail", Text),
)

auditor_check_runs = Table(
    "auditor_check_runs", METADATA,
    Column("id", Integer, primary_key=True),
    Column("sweep_no", Integer, nullable=False),
    Column("check_id", String(80), nullable=False),
    Column("outcome", String(20), nullable=False),     # ran | errored
    Column("reason", Text),
)


def _dump(obs: Observation) -> str:
    return json.dumps(asdict(obs))


def _load(blob: str) -> Observation:
    raw = json.loads(blob)
    raw["subject"] = Subject(**raw["subject"])
    raw["evidence"] = [Evidence(**e) for e in raw.get("evidence") or []]
    esc = raw.get("escalation")
    if esc:
        esc = dict(esc)
        esc["options"] = [Option(**o) for o in esc["options"]]
        raw["escalation"] = Escalation(**esc)
    return Observation(**raw)


def _refuse_pii(obs: Observation) -> None:
    for text in [obs.statement, obs.suggested_fix,
                 *(e.ref for e in obs.evidence),
                 *((e.observed_value or "") for e in obs.evidence)]:
        if _ADDRESS.search(text or ""):
            raise RefusedPii(
                f"{obs.check_id} carries something shaped like a recipient "
                f"address; a finding must not persist one (R-S5)")


class SqlStore(Store):
    """The same contract as ``Store``, backed by a database.

    It subclasses ``Store`` on purpose: the behavioural suite that proves
    the in-memory store is re-run against this one, so the two cannot drift.

    An explicit ``__init__`` rather than a dataclass field: ``Store`` is a
    dataclass whose own fields come first in the generated signature, so
    ``SqlStore(engine)`` bound the engine to ``findings`` and every call
    failed on ``NoneType has no attribute 'begin'``.
    """

    def __init__(self, engine: Engine) -> None:
        super().__init__()
        self.engine = engine
        with self.engine.begin() as conn:
            rows = conn.execute(select(auditor_sweeps.c.sweep_no)).scalars().all()
            self.sweep_no = max(rows) if rows else 0

    # -- writing -------------------------------------------------------
    def insert_open(self, fp: str, obs: Observation) -> Finding:
        _refuse_pii(obs)
        now = max(self.sweep_no, 1)
        sev = severity(obs.money_at_risk_cents, obs.recipients_affected,
                       obs.legal_exposure)
        try:
            with self.engine.begin() as conn:
                conn.execute(insert(auditor_findings).values(
                    fingerprint=fp, check_id=obs.check_id, status="new",
                    severity=sev, first_seen=now, last_seen=now,
                    absent_sweeps=0, observation_json=_dump(obs)))
        except Exception as exc:                        # noqa: BLE001
            if "uq_auditor_open_finding" in str(exc) or "UNIQUE" in str(exc).upper():
                raise DuplicateFinding(fp) from exc
            raise
        return self.get(fp)

    def insert_raw_duplicate(self, fp: str, obs: Observation) -> None:
        """For the test that drops the index: insert without the guard, so
        the refusal is proven to come from the database."""
        with self.engine.begin() as conn:
            conn.execute(insert(auditor_findings).values(
                fingerprint=fp, check_id=obs.check_id, status="new",
                severity="minor", first_seen=1, last_seen=1, absent_sweeps=0,
                observation_json=_dump(obs)))

    def record_many(self, observations: list[Observation], *, ran: set[str],
                    errored: dict[str, str] | None = None) -> None:
        for obs in observations:
            _refuse_pii(obs)
        errored = dict(errored or {})
        self.sweep_no += 1
        with self.engine.begin() as conn:
            conn.execute(insert(auditor_sweeps).values(sweep_no=self.sweep_no))
            for check in sorted(ran):
                conn.execute(insert(auditor_check_runs).values(
                    sweep_no=self.sweep_no, check_id=check, outcome="ran"))
            for check, reason in sorted(errored.items()):
                conn.execute(insert(auditor_check_runs).values(
                    sweep_no=self.sweep_no, check_id=check, outcome="errored",
                    reason=reason))

        emitted: set[str] = set()
        for obs in observations:
            fp = fingerprint(obs)
            emitted.add(fp)
            row = self._open_row(fp)
            if row is None:
                self.insert_open(fp, obs)
                continue
            sev = severity(obs.money_at_risk_cents, obs.recipients_affected,
                           obs.legal_exposure)
            status = row.status
            ack = row.acknowledged_state
            if status == "acknowledged" and ack != state_hash(obs):
                status, ack = "new", None
            with self.engine.begin() as conn:
                conn.execute(update(auditor_findings)
                             .where(auditor_findings.c.id == row.id)
                             .values(observation_json=_dump(obs), severity=sev,
                                     last_seen=self.sweep_no, absent_sweeps=0,
                                     status=status, acknowledged_state=ack))

        with self.engine.begin() as conn:
            open_rows = conn.execute(
                select(auditor_findings).where(
                    auditor_findings.c.status.in_(OPEN_STATUSES))).all()
        for row in open_rows:
            if row.fingerprint in emitted:
                continue
            # THE guard. A check that errored or did not run closes nothing.
            if row.check_id not in ran or row.check_id in errored:
                continue
            absent = row.absent_sweeps + 1
            values = {"absent_sweeps": absent}
            if absent >= RESOLVE_AFTER_SWEEPS:
                values |= {"status": "resolved", "resolved_by": "absent"}
            with self.engine.begin() as conn:
                conn.execute(update(auditor_findings)
                             .where(auditor_findings.c.id == row.id).values(**values))

    def acknowledge(self, fp: str) -> None:
        row = self._open_row(fp)
        with self.engine.begin() as conn:
            conn.execute(update(auditor_findings)
                         .where(auditor_findings.c.id == row.id)
                         .values(status="acknowledged",
                                 acknowledged_state=state_hash(_load(row.observation_json))))

    # -- reading -------------------------------------------------------
    def _open_row(self, fp: str):
        with self.engine.begin() as conn:
            return conn.execute(
                select(auditor_findings).where(
                    auditor_findings.c.fingerprint == fp,
                    auditor_findings.c.status.in_(OPEN_STATUSES))).first()

    def _latest_row(self, fp: str):
        with self.engine.begin() as conn:
            return conn.execute(
                select(auditor_findings)
                .where(auditor_findings.c.fingerprint == fp)
                .order_by(auditor_findings.c.id.desc())).first()

    @staticmethod
    def _as_finding(row) -> Finding:
        return Finding(
            fingerprint=row.fingerprint, observation=_load(row.observation_json),
            severity=row.severity, status=row.status, first_seen=row.first_seen,
            last_seen=row.last_seen, absent_sweeps=row.absent_sweeps,
            resolved_by=row.resolved_by, acknowledged_state=row.acknowledged_state)

    def get(self, fp: str) -> Finding:
        row = self._open_row(fp) or self._latest_row(fp)
        if row is None:
            raise KeyError(fp)
        return self._as_finding(row)

    def all_open(self) -> list[Finding]:
        with self.engine.begin() as conn:
            rows = conn.execute(select(auditor_findings).where(
                auditor_findings.c.status.in_(OPEN_STATUSES))).all()
        return [self._as_finding(r) for r in rows]

    def degraded_checks(self) -> list[str]:
        with self.engine.begin() as conn:
            rows = conn.execute(
                select(auditor_check_runs.c.check_id).where(
                    auditor_check_runs.c.sweep_no == self.sweep_no,
                    auditor_check_runs.c.outcome == "errored")).scalars().all()
        return sorted(rows)

    def count_rows(self, fp: str) -> int:
        with self.engine.begin() as conn:
            return len(conn.execute(select(auditor_findings.c.id).where(
                auditor_findings.c.fingerprint == fp)).all())

    def check_runs(self, *, sweep_no: int) -> dict[str, str]:
        with self.engine.begin() as conn:
            rows = conn.execute(select(
                auditor_check_runs.c.check_id, auditor_check_runs.c.outcome
            ).where(auditor_check_runs.c.sweep_no == sweep_no)).all()
        return {r.check_id: r.outcome for r in rows}

    def check_run_reason(self, sweep_no: int, check_id: str) -> str:
        with self.engine.begin() as conn:
            return conn.execute(select(auditor_check_runs.c.reason).where(
                auditor_check_runs.c.sweep_no == sweep_no,
                auditor_check_runs.c.check_id == check_id)).scalar() or ""

    def purge(self, fp: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(delete(auditor_findings).where(
                auditor_findings.c.fingerprint == fp))
