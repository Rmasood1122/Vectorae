#!/usr/bin/env bash
#
# Keeps exactly one `celery beat` alive, restarting it across transient
# failures and giving up loudly on a persistent one.
#
# WHY THIS EXISTS (GAP-LV-07, review finding "Major 2")
# Beat moved into the API container because the worker container was
# OOM-killed at 512 MiB while the API had 274 MiB spare. The first version of
# that move supervised beat directly from the API entrypoint: any beat exit
# took uvicorn down with it, on the reasoning that a silently unscheduled
# system is worse than a loud crash.
#
# That reasoning was wrong about WHICH surface fails. The API serves
# /unsubscribe/{token} (minted at app/services/sequence_engine.py:647) and the
# open-tracking and opt-in routes. If the API crashloops, unsubscribe links in
# mail already delivered stop working, which is a CAN-SPAM exposure, not just
# an availability one. A transient Upstash blip at boot must not do that.
#
# So: a beat that dies is restarted. A beat that cannot stay up is fatal, which
# keeps a real misconfiguration (a bad beat_schedule import, a wrong broker
# URL) loud instead of leaving the schedule silently dead -- the failure shape
# this repo keeps hitting.
#
# POLICY
#   * beat exits after >= BEAT_MIN_UPTIME_S  -> treated as transient, the
#     failure counter RESETS, restart immediately-ish.
#   * beat exits sooner                      -> counter increments, restart
#     after a linear backoff (2s, 4s, 6s, ... capped at 10s).
#   * counter reaches BEAT_MAX_RESTARTS      -> exit non-zero. The API
#     entrypoint is waiting on this process and will bring the service down so
#     Render restarts it.
#   * SIGTERM / SIGINT                       -> stop the current beat and exit
#     0. Render signals the whole process group on a deploy; this must not be
#     mistaken for a crash.
#
# BEAT_CMD exists so the policy above can be tested against a stub instead of
# a real broker (tests/test_beat_supervisor.sh). Production never sets it.

set -uo pipefail

BEAT_SCHEDULE="${CELERY_BEAT_SCHEDULE:-/tmp/celerybeat-schedule}"
LOGLEVEL="${CELERY_LOGLEVEL:-info}"
BEAT_MAX_RESTARTS="${BEAT_MAX_RESTARTS:-5}"
BEAT_MIN_UPTIME_S="${BEAT_MIN_UPTIME_S:-60}"
# Backoff is failures * this, capped at 10s. Tests set it to 0 so the policy
# can be exercised without wall-clock sleeps (R-G6).
BEAT_BACKOFF_UNIT_S="${BEAT_BACKOFF_UNIT_S:-2}"
BEAT_CMD="${BEAT_CMD:-celery -A app.workers.celery_app beat --schedule ${BEAT_SCHEDULE} --loglevel ${LOGLEVEL}}"

BEAT_PID=""
STOPPING=""

on_signal() {
  STOPPING="yes"
  if [[ -n "${BEAT_PID}" ]]; then
    kill "${BEAT_PID}" 2>/dev/null || true
    wait "${BEAT_PID}" 2>/dev/null || true
  fi
  echo "[beat-supervisor] stopped by signal"
  exit 0
}
trap on_signal TERM INT

failures=0
while :; do
  started=${SECONDS}
  # Deliberately unquoted: BEAT_CMD is a command line, not a single argv[0].
  # shellcheck disable=SC2086
  ${BEAT_CMD} &
  BEAT_PID=$!
  wait "${BEAT_PID}"
  code=$?
  BEAT_PID=""
  [[ -n "${STOPPING}" ]] && exit 0
  elapsed=$(( SECONDS - started ))

  if (( elapsed >= BEAT_MIN_UPTIME_S )); then
    # It ran long enough to have been working; this is a fresh incident, not a
    # crashloop. Without this reset a service up for weeks would eventually
    # accumulate BEAT_MAX_RESTARTS unrelated blips and die for no reason.
    failures=0
  else
    failures=$(( failures + 1 ))
  fi

  if (( failures >= BEAT_MAX_RESTARTS )); then
    echo "[beat-supervisor] beat exited ${code} after ${elapsed}s; ${failures} fast failures in a row (limit ${BEAT_MAX_RESTARTS}) — giving up so the service restarts"
    exit 1
  fi

  backoff=$(( failures * BEAT_BACKOFF_UNIT_S ))
  (( backoff > 10 )) && backoff=10
  echo "[beat-supervisor] beat exited ${code} after ${elapsed}s; restarting in ${backoff}s (${failures}/${BEAT_MAX_RESTARTS})"
  (( backoff > 0 )) && sleep "${backoff}"
done
