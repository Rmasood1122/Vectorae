"""Executes scripts/beat_supervisor.sh against a stub beat.

WHY THIS FILE EXISTS (GAP-LV-07, review finding "Major 2")
    Moving beat into the API container made the API's availability depend on
    beat. The API serves /unsubscribe/{token} and the open-tracking and opt-in
    routes, so an API crashloop breaks unsubscribe links in mail already
    delivered -- a CAN-SPAM exposure, not merely downtime. The supervisor's job
    is to absorb a transient beat failure (an Upstash blip at boot) while still
    failing loudly on a persistent one, so the schedule can never be silently
    dead.

    The review's standing objection to the first version was that the shell had
    only ever been checked with `bash -n`. These tests RUN it, with BEAT_CMD
    pointed at a stub, and assert the three behaviours that matter:
      * a fast-failing beat is retried, then fatal at the limit
      * a beat that stays up resets the counter, so a long-lived service does
        not accumulate unrelated blips into a shutdown
      * SIGTERM is a deploy, not a crash: exit 0, and the child is stopped

Offline and deterministic (R-G6): BEAT_BACKOFF_UNIT_S=0 removes every sleep
from the retry path, and each test waits on process exit or on a line of
output rather than for a fixed duration.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SUPERVISOR = REPO_ROOT / "scripts" / "beat_supervisor.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")


def _env(**overrides: str) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "BEAT_BACKOFF_UNIT_S": "0",  # no wall-clock sleeps
            "BEAT_MAX_RESTARTS": "3",
            "BEAT_MIN_UPTIME_S": "60",
        }
    )
    env.update(overrides)
    return env


def _starts(counter: Path) -> int:
    """Start count, tolerating the window before the stub's first write."""
    try:
        return counter.read_text(encoding="utf-8").count("start")
    except FileNotFoundError:
        return 0


def _wait_until(predicate, proc: subprocess.Popen, what: str, limit: int = 3000) -> None:
    """Poll until predicate() or the process dies. Bounded, so a hang fails.

    A 10 ms poll rather than a fixed wait: the outcome does not depend on how
    long anything takes, only on the event happening, which is what R-G6 is
    protecting. The iteration cap turns a hang into a named failure instead of
    an indefinite spin.
    """
    import time

    for _ in range(limit):
        if predicate():
            return
        assert proc.poll() is None, f"supervisor exited early while waiting for {what}"
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


def _stub(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "stub_beat.sh"
    path.write_text("#!/usr/bin/env bash\n" + textwrap.dedent(body), encoding="utf-8")
    path.chmod(0o755)
    return path


def test_the_supervisor_script_exists_and_is_valid_bash() -> None:
    assert SUPERVISOR.is_file(), f"missing {SUPERVISOR}"
    done = subprocess.run(  # noqa: S603 - fixed argv, repo-local path
        ["bash", "-n", str(SUPERVISOR)], capture_output=True, text=True, timeout=30
    )
    assert done.returncode == 0, done.stderr


def test_a_fast_failing_beat_is_retried_then_becomes_fatal(tmp_path: Path) -> None:
    """Three fast failures (the limit) must end in a non-zero exit.

    Non-zero is the point: the API entrypoint waits on this process, so the
    service goes down and Render restarts it. A persistent misconfiguration
    must not leave the schedule quietly dead.
    """
    counter = tmp_path / "starts"
    stub = _stub(
        tmp_path,
        f"""
        echo start >> {counter}
        exit 17
        """,
    )
    done = subprocess.run(  # noqa: S603
        ["bash", str(SUPERVISOR)],
        env=_env(BEAT_CMD=f"bash {stub}"),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 1, f"expected fatal exit 1, got {done.returncode}\n{done.stdout}"
    assert "giving up" in done.stdout, done.stdout
    starts = counter.read_text().count("start")
    assert starts == 3, f"expected exactly BEAT_MAX_RESTARTS=3 starts, got {starts}"
    # Two restarts announced before the third attempt proved fatal.
    assert done.stdout.count("restarting in") == 2, done.stdout
    assert "exited 17" in done.stdout, "the child's exit code should be reported"


def test_a_beat_that_stays_up_resets_the_failure_counter(tmp_path: Path) -> None:
    """Uptime past BEAT_MIN_UPTIME_S must clear the counter.

    Without the reset, a service running for weeks would eventually accumulate
    BEAT_MAX_RESTARTS unrelated blips and kill itself for no reason. Here
    BEAT_MIN_UPTIME_S=0 makes every exit count as "ran long enough", so the
    supervisor must restart well past the limit of 3 without giving up. The
    stub blocks on its 6th start so the loop parks instead of spinning.
    """
    counter = tmp_path / "starts"
    stub = _stub(
        tmp_path,
        f"""
        echo start >> {counter}
        if [[ $(grep -c start {counter}) -ge 6 ]]; then
          exec sleep 300
        fi
        exit 0
        """,
    )
    proc = subprocess.Popen(  # noqa: S603
        ["bash", str(SUPERVISOR)],
        env=_env(BEAT_CMD=f"bash {stub}", BEAT_MIN_UPTIME_S="0"),
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        # Wait for the run that parks, rather than for a fixed duration.
        _wait_until(lambda: _starts(counter) >= 6, proc, "6 beat starts")
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:  # pragma: no cover - only on an assertion above
            proc.kill()
    assert "giving up" not in out, out
    assert proc.returncode == 0, f"SIGTERM should exit 0, got {proc.returncode}"
    assert _starts(counter) >= 6 > 3


def test_sigterm_is_a_deploy_not_a_crash(tmp_path: Path) -> None:
    """Render signals the process group on every deploy.

    The supervisor must exit 0 and stop its child, or the API entrypoint would
    read a deploy as a beat failure and report the service as broken.
    """
    marker = tmp_path / "beat_running"
    stub = _stub(
        tmp_path,
        f"""
        touch {marker}
        trap 'exit 0' TERM
        exec sleep 300
        """,
    )
    proc = subprocess.Popen(  # noqa: S603
        ["bash", str(SUPERVISOR)],
        env=_env(BEAT_CMD=f"bash {stub}"),
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_until(marker.exists, proc, "the stub beat to start")
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:  # pragma: no cover
            proc.kill()
    assert proc.returncode == 0, f"expected exit 0 on SIGTERM, got {proc.returncode}"
    assert "stopped by signal" in out, out
    assert "giving up" not in out, out
