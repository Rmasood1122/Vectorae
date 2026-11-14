#!/usr/bin/env bash
# TDD: prove the production image runs as a non-root user.
# Run from the repo root: bash tests/test_docker_nonroot.sh
# Requires Docker. Not part of the offline pytest suite (needs a live daemon).
set -euo pipefail

IMAGE="vectorae-verify:nonroot-test"

echo "Building production image..."
docker build --target production -t "${IMAGE}" .

echo "Checking runtime UID..."
uid=$(docker run --rm "${IMAGE}" id -u)
if [ "${uid}" -eq 0 ]; then
  echo "FAIL: image runs as root (uid=0)"
  exit 1
fi
echo "PASS: image runs as uid=${uid} (non-root)"

echo "Checking runtime username..."
uname=$(docker run --rm "${IMAGE}" id -un)
if [ "${uname}" != "appuser" ]; then
  echo "FAIL: expected user 'appuser', got '${uname}'"
  exit 1
fi
echo "PASS: image runs as user '${uname}'"

echo "Checking media/ is writable by the runtime user..."
docker run --rm "${IMAGE}" sh -c "touch /code/media/probe && rm /code/media/probe"
echo "PASS: /code/media is writable"

echo "Checking /var/lib/celery is writable by the runtime user..."
docker run --rm "${IMAGE}" sh -c "touch /var/lib/celery/probe && rm /var/lib/celery/probe"
echo "PASS: /var/lib/celery is writable"

echo "Checking celerybeat-schedule shelve can be created by the runtime user..."
docker run --rm "${IMAGE}" sh -c \
  "python -c \"import shelve; s=shelve.open('/var/lib/celery/celerybeat-schedule'); s.close()\" && \
   rm -f /var/lib/celery/celerybeat-schedule*"
echo "PASS: celerybeat-schedule shelve writable at /var/lib/celery"

echo "Checking existing verify-image imports still work..."
docker run --rm \
  -e APP_ENV=test \
  -e DATABASE_URL="sqlite://" \
  "${IMAGE}" \
  python -c "import app.main, app.workers.celery_app, firebase_admin, vectorae_native_rs, vectorae_native_cpp; print('imports ok')"
echo "PASS: imports ok"

echo "All assertions passed."
