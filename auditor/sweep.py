"""Identity across sweeps, self-resolution, and the publish cap.

A check is a pure function of observable state, and a finding exists only
while its predicate holds. Nothing stores "this is broken": each sweep
recomputes the set of fingerprints the predicate currently yields, and a
fingerprint that stops being yielded closes itself.

The safety property that matters more than any check: a check that CRASHED
closes NOTHING. Without the per-check ran/errored record, a crashed check
silently resolves every finding it owns and the auditor reports a clean bill
of health for a broken product.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from auditor.record import ALL_FUTURE, RANK, Observation, severity

#: Two, so one flaky read does not close a real defect.
RESOLVE_AFTER_SWEEPS = 2

#: Discretionary findings published per sweep. Everything is RECORDED; this
#: governs only what costs a person attention.
REPORT_CAP = 7

OPEN_STATUSES = ("new", "verified", "acknowledged")


class DuplicateFinding(Exception):
    """A second OPEN finding with the same fingerprint.

    In production this is the database refusing it -- a partial unique index
    over (fingerprint) where the status is open, the shape
    ``uq_messages_live_first_touch`` uses (GAP-OUT-21): the database
    arbitrates the claim, because application-side checks lose races.
    """


def fingerprint(obs: Observation) -> str:
    """Identity is the SUBJECT, not the description and not a typed id.

    Deliberately excluded: the measured values. A mailbox that had no
    display name yesterday and still has none today is the same finding with
    a new ``last_seen``, not a second row.
    """
    parts = (obs.check_id, obs.subject.scope, obs.subject.scope_id,
             obs.subject.subject_key)
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def state_hash(obs: Observation) -> str:
    """The measured values at a moment, so an acknowledgement cannot cover a
    bigger version of the same problem."""
    parts = (str(obs.money_at_risk_cents), str(obs.recipients_affected),
             obs.legal_exposure, obs.statement)
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


@dataclass
class Finding:
    fingerprint: str
    observation: Observation
    severity: str
    status: str
    first_seen: int
    last_seen: int
    absent_sweeps: int = 0
    resolved_by: str | None = None
    acknowledged_state: str | None = None
    published_sweep: int | None = None

    @property
    def legal_exposure(self) -> str:
        return self.observation.legal_exposure


@dataclass
class Store:
    """The sweep's own store. Holds findings; writes nothing to Vectorae."""

    findings: dict[str, Finding] = field(default_factory=dict)
    sweep_no: int = 0
    _degraded: dict[str, str] = field(default_factory=dict)

    # -- writing -------------------------------------------------------
    def insert_open(self, fp: str, obs: Observation) -> Finding:
        existing = self.findings.get(fp)
        if existing is not None and existing.status in OPEN_STATUSES:
            raise DuplicateFinding(fp)
        now = max(self.sweep_no, 1)
        found = Finding(
            fingerprint=fp, observation=obs,
            severity=severity(obs.money_at_risk_cents, obs.recipients_affected,
                              obs.legal_exposure),
            status="new", first_seen=now, last_seen=now)
        self.findings[fp] = found
        return found

    def record(self, obs: Observation | None, *, ran: set[str],
               errored: dict[str, str] | None = None) -> None:
        self.record_many([] if obs is None else [obs], ran=ran, errored=errored)

    def record_many(self, observations: list[Observation], *, ran: set[str],
                    errored: dict[str, str] | None = None) -> None:
        self.sweep_no += 1
        self._degraded = dict(errored or {})
        emitted: set[str] = set()

        for obs in observations:
            fp = fingerprint(obs)
            emitted.add(fp)
            found = self.findings.get(fp)
            if found is None or found.status not in OPEN_STATUSES:
                # A resolved defect that returns gets a FRESH row: "it came
                # back" is information, so the old one is not reopened.
                self.findings.pop(fp, None)
                self.insert_open(fp, obs)
                continue
            found.observation = obs
            found.severity = severity(obs.money_at_risk_cents,
                                      obs.recipients_affected, obs.legal_exposure)
            found.last_seen = self.sweep_no
            found.absent_sweeps = 0
            if (found.status == "acknowledged"
                    and found.acknowledged_state != state_hash(obs)):
                found.status = "new"          # the numbers moved
                found.acknowledged_state = None

        for fp, found in self.findings.items():
            if fp in emitted or found.status not in OPEN_STATUSES:
                continue
            check = found.observation.check_id
            # THE guard. A check that errored or did not run closes nothing.
            if check not in ran or check in self._degraded:
                continue
            found.absent_sweeps += 1
            if found.absent_sweeps >= RESOLVE_AFTER_SWEEPS:
                found.status = "resolved"
                found.resolved_by = "absent"

    def acknowledge(self, fp: str) -> None:
        found = self.findings[fp]
        found.status = "acknowledged"
        found.acknowledged_state = state_hash(found.observation)

    # -- reading -------------------------------------------------------
    def get(self, fp: str) -> Finding:
        return self.findings[fp]

    def all_open(self) -> list[Finding]:
        return [f for f in self.findings.values() if f.status in OPEN_STATUSES]

    def degraded_checks(self) -> list[str]:
        return sorted(self._degraded)

    def publish(self) -> list[Finding]:
        """Rank deterministically, then cap the discretionary bucket.

        Anything with declared legal exposure, and anything critical, is
        published regardless of the cap. A sweep that says "4 legal findings
        and nothing else today" is a better report than "7 of 130".
        """
        ranked = sorted(self.all_open(), key=self._rank_key)
        bypass = [f for f in ranked
                  if f.legal_exposure != "none" or f.severity == "critical"]
        rest = [f for f in ranked if f not in bypass]
        return bypass + ([] if bypass else rest[:REPORT_CAP])

    @staticmethod
    def _rank_key(f: Finding):
        rec = f.observation.recipients_affected
        return (
            0 if f.legal_exposure != "none" else 1,
            -RANK[f.severity],
            0 if rec == ALL_FUTURE else 1,
            -(rec if isinstance(rec, int) else 0),
            -(f.observation.money_at_risk_cents or 0),
            f.first_seen,          # a defect capped out for weeks climbs
            f.fingerprint,         # total order: two sweeps agree
        )
