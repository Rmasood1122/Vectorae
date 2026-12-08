"""Process topology of the two Render containers, and the memory limits that
keep them inside the free tier's 512 MiB.

WHY THIS FILE EXISTS (GAP-LV-07)
    `leadpilot-worker` was OOM-killed in a crashloop: five Python processes
    (Celery MainProcess + CELERY_CONCURRENCY forks + beat + uvicorn) sharing a
    512 MiB limit, measured at 508.0 MiB. Moving `celery beat` into the API
    container, which measured 237.9 MiB of the same 512 MiB limit, takes a
    whole interpreter off the worker.

    The dangerous part of that move is NOT the move. It is ending up with beat
    running in BOTH containers, because then every entry in celery_app.py's
    beat_schedule fires twice -- including the outreach sends. Nothing would
    error; the schedule would simply run double. `test_beat_runs_in_exactly_
    one_container` is the guard against that, and it is the reason this file
    is not just an assertion about a config value.

    These are ordinary regression tests, not sealed compliance guards: they
    assert deployment topology, not a legal rule, so they are deliberately NOT
    added to evals/compliance_testset.yaml (R-G5 applies to legal/safety
    guards). If a reviewer judges the double-send consequence to make this a
    safety guard, sealing it is a gate PR (R-G1).

Offline and deterministic (R-G6): reads two files from the repo and two
module-level constants. No network, no broker, no clock.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKER_ENTRYPOINT = REPO_ROOT / "scripts" / "render_worker_entrypoint.sh"
API_ENTRYPOINT = REPO_ROOT / "scripts" / "render_api_entrypoint.sh"

# `celery -A <app> beat`, as the entrypoints actually spell it. Anchored at the
# start of the line so a mention inside a comment cannot match -- comments are
# stripped first anyway, but the anchor keeps the intent obvious.
BEAT_INVOCATION = re.compile(r"celery\s+-A\s+\S+\s+beat\b")
# Beat is launched indirectly: the API entrypoint runs the supervisor, which
# runs celery beat. A container counts as running beat either way, or the
# "exactly one beat" check could be defeated by adding the indirection.
SUPERVISOR_INVOCATION = re.compile(r"beat_supervisor\.sh")
WORKER_INVOCATION = re.compile(r"^celery\s+-A\s+\S+\s+worker\b")
UVICORN_INVOCATION = re.compile(r"\buvicorn\s+app\.main:app\b")
SUPERVISOR = REPO_ROOT / "scripts" / "beat_supervisor.sh"


def _command_lines(script: Path) -> list[str]:
    """Script lines with comments and blanks removed.

    Both entrypoints carry long comment blocks that discuss beat, the $7 plan
    and the sleeping-service trade-off. Matching those would make every
    assertion here meaningless, so they are dropped before matching.
    """
    lines = []
    for raw in script.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lines.append(stripped)
    return lines


def _starts_beat(script: Path) -> bool:
    """True if this script causes a beat to run, directly or via the supervisor."""
    return any(
        BEAT_INVOCATION.search(line) or SUPERVISOR_INVOCATION.search(line)
        for line in _command_lines(script)
    )


def test_entrypoints_exist() -> None:
    assert WORKER_ENTRYPOINT.is_file(), f"missing {WORKER_ENTRYPOINT}"
    assert API_ENTRYPOINT.is_file(), f"missing {API_ENTRYPOINT}"


def test_beat_runs_in_exactly_one_container() -> None:
    """Two beats double every scheduled job, sends included. Exactly one."""
    starters = [s.name for s in (WORKER_ENTRYPOINT, API_ENTRYPOINT) if _starts_beat(s)]
    assert len(starters) == 1, (
        "celery beat must be started by exactly one entrypoint; "
        f"found {len(starters)}: {starters or 'none'}. Two beats fire every "
        "beat_schedule entry twice (including outreach sends); zero means no "
        "scheduled job runs at all."
    )


def test_beat_runs_in_the_api_container_not_the_worker() -> None:
    """GAP-LV-07: beat moved to the container with memory to spare."""
    assert _starts_beat(API_ENTRYPOINT), (
        "the API entrypoint must start celery beat (GAP-LV-07: the worker "
        "container had 4 MiB spare of 512 MiB, the API had 274 MiB)"
    )
    assert not _starts_beat(WORKER_ENTRYPOINT), (
        "the worker entrypoint must NOT start celery beat any more; leaving it "
        "here is what OOM-killed the container"
    )


def test_the_supervisor_actually_runs_beat() -> None:
    """The indirection must terminate in a real beat.

    _starts_beat() accepts a reference to beat_supervisor.sh as "this container
    runs beat". That is only sound while the supervisor really does invoke
    celery beat -- otherwise the exactly-one-beat check above could pass with
    no beat running anywhere, which is the silent-dead-schedule failure.
    """
    assert SUPERVISOR.is_file(), f"missing {SUPERVISOR}"
    body = SUPERVISOR.read_text(encoding="utf-8")
    assert BEAT_INVOCATION.search(body), (
        "beat_supervisor.sh no longer invokes celery beat, so nothing in the "
        "deployment schedules anything"
    )


def test_worker_entrypoint_still_starts_the_worker() -> None:
    """Moving beat must not take the worker with it."""
    assert any(WORKER_INVOCATION.match(line) for line in _command_lines(WORKER_ENTRYPOINT)), (
        "the worker entrypoint no longer starts a Celery worker: nothing would "
        "consume any queue"
    )


def test_api_entrypoint_still_serves_the_api() -> None:
    assert any(UVICORN_INVOCATION.search(line) for line in _command_lines(API_ENTRYPOINT)), (
        "the API entrypoint no longer starts uvicorn app.main:app"
    )


def test_api_entrypoint_forwards_termination_to_its_children() -> None:
    """Beat is a background child now, so bash must pass SIGTERM on.

    The pre-GAP-LV-07 entrypoint `exec`'d uvicorn, which handed PID 1 straight
    to the server. Supervising a second process gives that up, so the signal
    handling has to be explicit or Render's SIGTERM on every deploy would be
    ignored and the container killed 30 seconds later.
    """
    body = API_ENTRYPOINT.read_text(encoding="utf-8")
    assert "trap " in body and "TERM" in body, (
        "the API entrypoint supervises background children but installs no "
        "TERM trap, so Render's shutdown signal would not reach them"
    )


def test_worker_max_memory_per_child_is_set_and_bounded() -> None:
    """A bloated fork must be recycled rather than taking the container down.

    Without this a leaking or batch-heavy child grows until the cgroup OOM
    killer kills the WHOLE container (GAP-LV-07). With it, Celery retires that
    child after the current task and forks a fresh one.
    """
    from app.workers.celery_app import celery_app

    limit_kb = celery_app.conf.get("worker_max_memory_per_child")
    assert limit_kb, (
        "worker_max_memory_per_child is unset, so a single bloated child can "
        "OOM-kill the entire container (GAP-LV-07)"
    )
    # Two forks plus MainProcess must still fit a 512 MiB container with the
    # health server alongside; 200 MB per child would not.
    assert limit_kb <= 200_000, (
        f"worker_max_memory_per_child={limit_kb} KB is too high to protect a "
        "512 MiB container"
    )


def test_auto_discovery_batch_fits_the_free_tier() -> None:
    """1,000 leads per run was the batch size that spiked the OOM on old worker.

    M-37/M-38 optimized worker memory: moved beat to API, set CELERY_CONCURRENCY=1,
    capped worker_max_memory_per_child=120_000. Baseline now 227-235 MiB (44-46%
    of 512 MiB), leaving headroom. 500 leads/batch is conservative and safe.

    Deliberately a bound and not an equality: pinning the exact number is the
    M-64 anti-pattern, and the requirement is 'small enough to survive 512
    MiB', not 'exactly fifty'.
    """
    from app.workers.lead_tasks import AUTO_DISCOVERY_LEADS_PER_RUN

    assert AUTO_DISCOVERY_LEADS_PER_RUN <= 500, (
        f"AUTO_DISCOVERY_LEADS_PER_RUN={AUTO_DISCOVERY_LEADS_PER_RUN} is too "
        "large for a 512 MiB worker (GAP-LV-07, GAP-RT-09)"
    )
    assert AUTO_DISCOVERY_LEADS_PER_RUN > 0, "a zero batch sources nothing"


@pytest.mark.parametrize("script", [WORKER_ENTRYPOINT, API_ENTRYPOINT])
def test_entrypoints_are_valid_bash(script: Path) -> None:
    """`bash -n` the scripts: a syntax error here is a failed deploy."""
    import shutil
    import subprocess

    bash = shutil.which("bash")
    if bash is None:  # pragma: no cover - bash is present in CI and the image
        pytest.skip("bash not available")
    result = subprocess.run(  # noqa: S603 - fixed argv, repo-local path
        [bash, "-n", str(script)], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, f"{script.name} is not valid bash:\n{result.stderr}"
