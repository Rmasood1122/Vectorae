#!/usr/bin/env bash
#
# Render entrypoint for the API service: migrate, then serve.
#
# WHY THIS FILE EXISTS INSTEAD OF AN INLINE dockerCommand
#
# render.yaml used to carry the whole thing inline:
#
#     dockerCommand: sh -c "python -m app.db.migrate && uvicorn app.main:app ..."
#
# Render's deploy failed with status 127 and:
#
#     sh: 1: python -m app.db.migrate && uvicorn app.main:app --host 0.0.0.0
#     --port 10000 --proxy-headers --forwarded-allow-ips='*': not found
#
# The entire command — every flag, the `&&`, the lot — was looked up as ONE
# program name. Whatever tokenizer Render applies to `dockerCommand` did not
# preserve the nested double quotes around the `sh -c` argument, so the shell
# never saw `&&` as a separator. Render's Blueprint spec does not document
# whether `dockerCommand` is shell-interpreted or exec'd as argv, and its only
# examples are single commands with no operators or quoting — so there is no
# documented escaping to get right.
#
# A script sidesteps the question completely. `bash scripts/…` is two bare
# tokens with no quotes and no operators, which is the shape Render's own
# examples use and the shape the worker service already uses successfully. All
# the shell logic lives in here, where a real shell is unambiguously in charge.
#
# BEHAVIOUR IS IDENTICAL TO THE INLINE VERSION IT REPLACES
#   * `set -e` gives the `&&` semantics: a failed migration aborts the boot and
#     uvicorn is never started, so a half-migrated schema cannot serve traffic.
#   * `exec` hands PID 1 to uvicorn, so Render's SIGTERM on shutdown/redeploy
#     reaches the server directly rather than a bash wrapper that would ignore
#     it and force a 30-second kill.
#
# CELERY BEAT RUNS HERE NOW, UNDER A SUPERVISOR (GAP-LV-07, 2026-11-17)
# Beat used to live in the worker container. Measured on 2026-11-17 that
# container sat at 508.0 MiB of a 512.0 MiB limit and was OOM-killed 11 times
# in 20 hours, while THIS service sat at 237.9 MiB of the same limit. Beat is a
# whole Python interpreter, so it moved to the container with room.
#
# EXACTLY ONE container may run beat. Two would fire every entry in
# celery_app.py's beat_schedule twice -- outreach sends included -- and
# nothing would log an error. tests/test_worker_topology.py guards that
# invariant from both sides.
#
# This costs the `exec` above: supervising a second process means bash has to
# stay as PID 1. The TERM/INT trap below replaces what `exec` gave us for
# free, forwarding Render's shutdown signal to uvicorn so a redeploy is still
# graceful rather than a 30-second kill.
#
# HOW A BEAT FAILURE IS HANDLED, AND WHY NOT THE OBVIOUS WAY
# The first version of this change had any beat exit bring the whole service
# down, reasoning that a silently unscheduled system is worse than a loud
# crash. That got the trade-off backwards about WHICH surface fails. This
# container serves /unsubscribe/{token} (minted at
# app/services/sequence_engine.py:647) plus the open-tracking and opt-in
# routes, so an API crashloop breaks unsubscribe links in mail that has
# already been delivered. That is a CAN-SPAM exposure, not just downtime, and
# a transient Upstash blip at boot must not cause it.
#
# So beat runs under scripts/beat_supervisor.sh: a dead beat is restarted, and
# only BEAT_MAX_RESTARTS fast failures in a row are fatal. Both halves matter.
# The restart keeps the compliance surface up through a blip; the eventual
# fatal exit keeps a real misconfiguration loud instead of leaving the
# schedule silently dead, which is the failure shape this repo keeps hitting.
#
# --proxy-headers + --forwarded-allow-ips is what makes request.client.host the
# real client IP behind Render's proxy. app/core/rate_limiting.py's client_ip()
# keys the auth rate limiter on it; without these every request on the internet
# would share a single bucket.

set -euo pipefail

# Render injects $PORT. The fallback only matters when running the image by
# hand, and matches the port Render's own default happens to use.
PORT="${PORT:-10000}"

echo "[api-entrypoint] running database migrations"
python -m app.db.migrate

# Help AI v2: bring the help-center search index (help_chunks) up to date
# with docs/help-center in this image. Idempotent -- unchanged chunks are
# neither written nor re-embedded, so a normal deploy costs nothing -- and
# NON-FATAL by design: under `set -e` a failure here would keep the API down,
# while the support assistant's BM25 path needs no index at all. `timeout`
# bounds the boot delay if the embedding vendor is slow; whatever was not
# embedded is picked up by the next deploy (or a manual run, see
# docs/program/plans/help-ai-v2-02-indexing.md).
echo "[api-entrypoint] reindexing the help center"
timeout 180 python -m scripts.help_center.reindex \
  || echo "[api-entrypoint] help-center reindex did not complete (exit $?); serving with the existing index"

# Prefix every child's output with its name so Render's single interleaved log
# stream says who said what. Pure bash, one line at a time, so nothing is held
# in a buffer when a child dies.
prefix_lines() {
  local tag="$1" line
  while IFS= read -r line || [[ -n "${line}" ]]; do
    printf '[%s] %s\n' "${tag}" "${line}"
  done
}

# Beat runs under scripts/beat_supervisor.sh, NOT directly. The supervisor
# absorbs a transient beat failure (an Upstash blip at boot) by restarting it,
# and only exits non-zero after BEAT_MAX_RESTARTS fast failures in a row.
# That matters because this container serves /unsubscribe/{token} and the
# open-tracking and opt-in routes: an API crashloop would break unsubscribe
# links in mail already delivered, which is a CAN-SPAM exposure rather than
# mere downtime. A persistent failure is still fatal, so a bad beat_schedule
# import or a wrong broker URL cannot leave the schedule silently dead. The
# policy and its three behaviours are executed in tests/test_beat_supervisor.py.
echo "[api-entrypoint] starting the Celery beat supervisor (the only beat in the deployment)"
bash "$(dirname "$0")/beat_supervisor.sh" > >(prefix_lines beat) 2>&1 &
BEAT_PID=$!

echo "[api-entrypoint] migrations complete; starting uvicorn on 0.0.0.0:${PORT}"
uvicorn app.main:app \
  --host 0.0.0.0 \
  --port "${PORT}" \
  --proxy-headers \
  --forwarded-allow-ips='*' > >(prefix_lines api) 2>&1 &
API_PID=$!

child_name() {
  case "$1" in
    "${BEAT_PID}") echo "beat-supervisor (beat failed persistently)" ;;
    "${API_PID}")  echo "api" ;;
    *)             echo "unknown (pid $1)" ;;
  esac
}

shutdown() {
  echo "[api-entrypoint] shutting down children"
  kill "${BEAT_PID}" "${API_PID}" 2>/dev/null || true
  wait || true
}

# This is what `exec` used to give us: Render's SIGTERM must reach uvicorn so
# in-flight requests drain, instead of bash swallowing it and the container
# being killed 30 seconds later.
SIGNALLED=""
on_signal() {
  SIGNALLED="$1"
  echo "[api-entrypoint] received SIG${SIGNALLED}"
  shutdown
}
trap 'on_signal TERM' TERM
trap 'on_signal INT' INT

# Return as soon as either child exits. errexit is OFF for this block only:
# `wait` returns the reaped child's status, so under `set -e` a failed child
# would abort on the `wait` line itself and the lines that report which
# process died would never run.
EXITED_PID=""
EXIT_CODE=0
set +e
if (( BASH_VERSINFO[0] > 5 || (BASH_VERSINFO[0] == 5 && BASH_VERSINFO[1] >= 1) )) \
    && [[ -z "${ENTRYPOINT_FORCE_POLL:-}" ]]; then
  wait -n -p EXITED_PID "${BEAT_PID}" "${API_PID}"
  EXIT_CODE=$?
else
  while [[ -z "${EXITED_PID}" && -z "${SIGNALLED}" ]]; do
    for pid in "${BEAT_PID}" "${API_PID}"; do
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
  echo "[api-entrypoint] stopped by SIG${SIGNALLED}"
  exit 143
fi

echo "[api-entrypoint] child '$(child_name "${EXITED_PID}")' exited with code ${EXIT_CODE}; stopping the service so Render restarts it"
shutdown
if [[ "${EXIT_CODE}" -eq 0 ]]; then
  EXIT_CODE=1
fi
exit "${EXIT_CODE}"
