# Stage is NAMED because docker-compose.prod.yml builds every backend service
# with `target: production`. Without the name, `docker compose -f
# docker-compose.prod.yml build` failed outright with
#   failed to solve: target stage "production" could not be found
# — so the production compose file could not build at all. `docker compose
# config` does not catch this: it validates and renders, it never resolves
# build targets.
#
# PYTHON_IMAGE defaults to the base Render and docker-compose.prod.yml have
# always used. The dev docker-compose.yml overrides it with the Debian 12
# (bookworm) variant: on a Docker Desktop whose cached Debian trixie layer is
# corrupt, every trixie-based image -- python:3.11-slim included -- dies on its
# first RUN with "exec format error", and re-pulling does not help.
ARG PYTHON_IMAGE=python:3.11-slim

# --- Vectorae agents: native cores (docs/features/vectorae-agents.md) --------
# Builds the Rust (PyO3) and C++ (pybind11) wheels in a throwaway stage so the
# production image carries neither a compiler nor a Rust toolchain. The Rust
# wheel is abi3 (any CPython >= 3.11); both are built against PYTHON_IMAGE.
FROM ${PYTHON_IMAGE} AS native-builder
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        cmake \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*
ENV RUSTUP_HOME=/opt/rustup \
    CARGO_HOME=/opt/cargo \
    PATH=/opt/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
        | sh -s -- -y --profile minimal --default-toolchain 1.88.0
COPY native/ /native/
RUN pip install --upgrade pip \
    && pip wheel --no-deps -w /wheels /native/rust /native/cpp

FROM ${PYTHON_IMAGE} AS production

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /code

# System deps kept minimal; psycopg2-binary needs no build toolchain.
#
# The Pango packages are WeasyPrint's, for Feature 5's ROI proof card.
# WeasyPrint is a pure-Python wheel but binds Pango at IMPORT time and raises
# when it is missing, so without these the card silently renders through the
# Pillow fallback instead (see app/services/roi_card.py). fonts-dejavu-core is
# what the card's system font stack resolves to in a slim image -- with no font
# installed at all, every tile renders blank. Cairo is deliberately NOT here:
# WeasyPrint dropped it in v53.
#
# ca-certificates matters here specifically because app/services/smtp_channel.py
# (every custom SMTP send and the "Test" button's health_check) calls raw
# smtplib + ssl.create_default_context() with no cafile/capath of its own, which
# falls back to OpenSSL's OS default trust store at /etc/ssl/certs. Without this
# package that directory is empty, so every STARTTLS/TLS handshake to every real
# mail server fails cert verification -- universally, for any provider, not just
# a misconfigured one -- while the rest of the app's outbound HTTPS (httpx /
# requests, used for Anthropic, Hunter, Apollo, Gmail, Graph) keeps working
# because those bundle their own certifi CA bundle instead of using the OS
# store. health_check()'s broad except turns that into the same generic "SMTP
# connection failed -- check host, port, credentials and TLS setting", which
# reads like a user configuration mistake and is not one.
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl \
        ca-certificates \
        libpango-1.0-0 \
        libpangoft2-1.0-0 \
        libharfbuzz0b \
        fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# Install dependencies first for better layer caching.
COPY pyproject.toml ./
RUN pip install --upgrade pip && pip install .

# The agents' native cores. VECTORAE_REQUIRE_NATIVE=1 makes app/agents/native.py
# refuse to import without them, so the image can never quietly run the Python
# reference fallback.
COPY --from=native-builder /wheels /wheels
RUN pip install --no-deps /wheels/*.whl && rm -rf /wheels
ENV VECTORAE_REQUIRE_NATIVE=1

# Then copy the application code (source changes don't bust the deps layer).
COPY . .
RUN pip install --no-deps .

# --- Non-root user (security hardening) -----------------------------------
# All build steps that require root (apt-get, pip installs, COPY) run above.
# This block:
#   1. Creates a locked system user (no password, no shell, no login).
#   2. Pre-creates every directory the application writes to at runtime and
#      grants ownership to appuser. /tmp is world-writable already (covers
#      PID files, beat-schedule on Render, site-export task).
#   3. Declares HOME explicitly so fontconfig (used by WeasyPrint) writes its
#      cache to /home/appuser/.cache instead of /root/.cache (unreadable by
#      appuser). Docker derives HOME from /etc/passwd on USER; ENV HOME makes
#      it visible to build-time RUN steps and prevents confusion if the base
#      image ever changes that behaviour.
#   4. Switches the runtime user to appuser.
#
# media/ — theme background images, voicemail audio, workspace logos
#   (app/api/auth.py, app/api/workspaces.py, app/services/phone_calls.py)
#   settings.media_dir defaults to "media" (relative to WORKDIR /code).
# /var/lib/celery — PersistentScheduler beat-schedule in docker-compose.prod.yml
#   (Render free-tier worker uses /tmp/celerybeat-schedule instead, which needs
#   no pre-creation). Pre-creating here means the named volume celerybeat_data
#   inherits appuser ownership when Docker initialises it on first run.
RUN groupadd --system --gid 1001 appuser \
    && useradd --system --uid 1001 --gid appuser \
        --home /home/appuser --create-home --shell /bin/false appuser \
    && mkdir -p /code/media /var/lib/celery \
    && chown -R appuser:appuser /code/media /var/lib/celery /home/appuser

USER appuser
ENV HOME=/home/appuser

# The support assistant's knowledge base (Phase 2). .dockerignore excludes
# docs/ except docs/help-center/, which COPY . . brings to /code. Pointing at
# it explicitly matters because `pip install .` also puts the `app` package in
# site-packages: a process that imports it from there would resolve the
# directory relative to site-packages and find nothing.
ENV HELP_CENTER_DIR=/code/docs/help-center

EXPOSE 8000

# Default command = API; worker/beat override it (docker-compose `command`,
# Render `dockerCommand`).
#
# ${PORT:-8000} is load-bearing, not decoration. This CMD used to hardcode
# 8000. On 2026-08-20 the Render worker service came up without its
# dockerCommand set, fell back to this line, and bound 8000 while Render was
# routing to $PORT — producing a bare 502 with nothing useful in the logs, and
# silently running the API instead of Celery so no task was ever consumed.
#
# Honouring $PORT means a service that loses its command still answers on the
# right port instead of failing invisibly. The 8000 fallback keeps
# docker-compose (which sets no PORT) working exactly as before.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
