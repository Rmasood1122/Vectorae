#!/usr/bin/env bash
#
# Render FREE-tier Celery worker: worker + a health HTTP server.
#
# BEAT LIVES IN THE API CONTAINER, NOT HERE (GAP-LV-07, 2026-11-17)
# This service used to run beat too. Measured on 2026-11-17 it sat at 508.0
# MiB of a 512.0 MiB limit and was OOM-killed 11 times in 20 hours, while
# leadpilot-api sat at 237.9 MiB of the same limit. Beat is a whole Python
# interpreter, so it moved to scripts/render_api_entrypoint.sh where there is
# room. EXACTLY ONE container may run beat: two would fire every entry in
# celery_app.py's beat_schedule twice, outreach sends included, with nothing
# logging an error. tests/test_worker_topology.py guards that.
#
# WHY THIS EXISTS
# Historical: Render's FREE plan has no background-worker service type. Only
# Web Services were free, and a Web Service must bind $PORT and answer HTTP or
# Render marks the deploy failed. So the Celery processes ride along inside
# what Render believes is a web service. `type: worker` is available now that
# the plan is starter (GAP-OPS-02) and is deliberately not taken -- changing a
# service's type recreates it, and app/worker_health.py does real work: it
# reports 503 when the Celery children die. app/worker_health.py is that HTTP surface; it
# serves one route and no application traffic.
#
# ============================================================================
# READ THIS BEFORE RELYING ON IT: THIS SERVICE SLEEPS
# ============================================================================
# A free Render Web Service is spun down after ~15 MINUTES with no inbound HTTP
# request. A sleeping service runs NO PROCESSES — the Celery worker is not
# paused, it does not exist. Queued tasks are simply not consumed.
#
# Nothing errors. No alert fires. The queue depth in /admin/celery-stats grows
# and everything else looks fine. This is the same shape as the queue-routing
# outage in CLAUDE_CODE_HANDOFF.md session update 9, and it is just as invisible.
#
# An EXTERNAL PINGER hitting this service's /health every ~10 minutes is
# therefore REQUIRED, not optional — it is load-bearing infrastructure. See
# DEPLOY_RENDER_FREE.md for the cron-job.org setup. If the pinger stops, task
# processing stops silently.
#
# This is an accepted trade-off of running for $0, NOT a bug to fix in code.
#
# CORRECTION 2026-11-17 (GAP-LV-07): this block used to say "the real fix is
# $7/mo for a Render Background Worker. Do that first, before any other paid
# upgrade." That advice was wrong, and STATUS.md and BASELINE.md repeated it.
# Render's Starter plan is 0.5 CPU / 512 MB -- the SAME memory limit this
# service already has. The measured fault today is not spin-down at all: the
# worker is awake and is OOM-killed at 512 MiB, sitting at 508.0 MiB (99.2%)
# while using 0.027 of a 0.15 CPU limit. Starter buys 5x the CPU, which was
# never the constraint, and 0 extra RAM. The lowest plan that raises the limit
# is Standard, 1 CPU / 2 GB, at ~$25/mo.
#
# Before spending anything, shrink the footprint: this script starts FIVE
# Python processes (Celery MainProcess + CONCURRENCY forks + beat + uvicorn).
# Setting CELERY_CONCURRENCY=1 drops one fork; Celery's
# worker_max_memory_per_child recycles a bloated child instead of letting the
# container be OOM-killed; and AUTO_DISCOVERY_LEADS_PER_RUN (1000) sizes the
# batch that triggers the spike. See BASELINE.md section 6 option D.
# ============================================================================
#
# QUEUES
# -Q lists every queue app/workers/celery_app.py routes to:
#   pipeline, outreach, learning, default, notifications
# One worker consumes all five because the free tier gives us exactly one
# service to work with. Omitting a queue here strands every task routed to it
# with no error anywhere — that exact bug (nothing consumed the queue tasks
# were published to) was a total production outage found in session update 9.
# If you add a route in celery_app.py's task_routes, add its queue here.
#
# SUPERVISION
# Both processes run as children and `wait -n` returns as soon as EITHER
# exits. We then kill the rest and exit non-zero so Render restarts the
# whole service. Without this, a crashed Celery worker would leave the HTTP
# server answering 200 forever and Render would see a perfectly healthy service
# consuming nothing. app/worker_health.py independently reports 503 if a child
# died, which covers the window before the restart lands.
#
# BEAT_PID_FILE is deliberately NOT exported any more. app/worker_health.py's
# _check() returns "unmonitored" (not "down") for an unset pid-file variable,
# so /health stays 200 and simply stops claiming to watch a process that is
# no longer in this container.

set -euo pipefail

PORT="${PORT:-10000}"
CONCURRENCY="${CELERY_CONCURRENCY:-2}"
LOGLEVEL="${CELERY_LOGLEVEL:-info}"

export WORKER_PID_FILE="${WORKER_PID_FILE:-/tmp/celery-worker.pid}"

# Every line a child writes (stdout AND stderr) is prefixed with its name, so
# Render's single interleaved log stream says who said what. Pure bash, one
# line at a time, so nothing is held back in a buffer when a child dies.
prefix_lines() {
  local tag="$1" line
  while IFS= read -r line || [[ -n "${line}" ]]; do
    printf '[%s] %s\n' "${tag}" "${line}"
  done
}

# The `> >(prefix_lines …) 2>&1 &` form keeps `$!` as the PID of the child
# itself (not of the prefixer), which the PID files and the supervision below
# both depend on.
echo "[entrypoint] starting Celery worker (queues: pipeline,outreach,learning,default,notifications)"
celery -A app.workers.celery_app worker \
  -Q pipeline,outreach,learning,default,notifications \
  --concurrency "${CONCURRENCY}" \
  --loglevel "${LOGLEVEL}" > >(prefix_lines worker) 2>&1 &
WORKER_PID=$!
echo "${WORKER_PID}" > "${WORKER_PID_FILE}"

echo "[entrypoint] starting health server on 0.0.0.0:${PORT} (Render requires a bound port)"
uvicorn app.worker_health:app --host 0.0.0.0 --port "${PORT}" > >(prefix_lines health) 2>&1 &
HTTP_PID=$!

child_name() {
  case "$1" in
    "${WORKER_PID}") echo "worker" ;;
    "${HTTP_PID}")   echo "health-server" ;;
    *)               echo "unknown (pid $1)" ;;
  esac
}

shutdown() {
  echo "[entrypoint] shutting down children"
  kill "${WORKER_PID}" "${HTTP_PID}" 2>/dev/null || true
  wait || true
}

SIGNALLED=""
on_signal() {
  SIGNALLED="$1"
  echo "[entrypoint] received SIG${SIGNALLED}"
  shutdown
}
trap 'on_signal TERM' TERM
trap 'on_signal INT' INT

# Return as soon as any child exits — see SUPERVISION above.
#
# errexit is OFF for this block and only this block. `wait` returns the exit
# status of the child it reaped, so under `set -e` a child that failed made
# bash abort on the `wait` line itself: the lines that report the failure and
# stop the other children never ran, and the deploy died with no word on which
# process had gone or why.
EXITED_PID=""
EXIT_CODE=0
set +e
if (( BASH_VERSINFO[0] > 5 || (BASH_VERSINFO[0] == 5 && BASH_VERSINFO[1] >= 1) )) \
    && [[ -z "${ENTRYPOINT_FORCE_POLL:-}" ]]; then
  # bash >= 5.1: `-p` stores the PID of the child that `wait -n` reaped.
  wait -n -p EXITED_PID "${WORKER_PID}" "${HTTP_PID}"
  EXIT_CODE=$?
else
  # Older bash has no `wait -n -p`: poll both PIDs once a second, then reap the
  # one that has gone to collect its exit status.
  while [[ -z "${EXITED_PID}" && -z "${SIGNALLED}" ]]; do
    for pid in "${WORKER_PID}" "${HTTP_PID}"; do
      if ! kill -0 "${pid}" 2>/dev/null; then
        EXITED_PID="${pid}"
        wait "${pid}"
        EXIT_CODE=$?
        break
      fi
    done
    [[ -z "${EXITED_PID}" ]] && sleep 1
  done
fi
set -e

if [[ -n "${SIGNALLED}" ]]; then
  # Render stopping the service (a deploy, a restart): not a child failure.
  echo "[entrypoint] stopped by SIG${SIGNALLED}"
  exit 143
fi

echo "[entrypoint] child '$(child_name "${EXITED_PID}")' exited with code ${EXIT_CODE}; stopping the service so Render restarts it"
shutdown
# Always non-zero, so Render restarts the service: a child that exits 0 has
# still gone, and this service is not doing its job without both of them.
if [[ "${EXIT_CODE}" -eq 0 ]]; then
  EXIT_CODE=1
fi
exit "${EXIT_CODE}"
