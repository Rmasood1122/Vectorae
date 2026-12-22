# Status page: recorded incidents, and busy is not down

GAP-OPS-05. Founder report 2026-12-22: the page showed "Major outage" and "No incidents
reported" while one long job held the only worker slot.

- **Busy is not down.** The worker's main process writes `celery:worker` every minute
  (`app/workers/beat_heartbeat.py`), so a job that delays the heartbeat task no longer
  reads as a dead worker. No heartbeat but a fresh `celery:worker` is `degraded`; both
  missing is still `major_outage`. `GET /health` stays `degraded` in both cases.
- **Past incidents record themselves.** `app/services/status_history.py` is fed by
  `GET /health` (at most every 30 s) and `GET /status/public`. A problem of 2 minutes or
  more is stored when it ends, the last 50 are kept, and `/status/public` returns them as
  `incidents` (component, status, start, end). The page shows them with the posted ones
  in `frontend/src/lib/statusIncidents.ts`.

Limits: nothing is recorded while Redis is down or the API itself is not answering; AI and
booking problems are seen only while someone has the page open; incidents before this
shipped are not recovered.
