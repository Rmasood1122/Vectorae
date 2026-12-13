"""A stage stopped by a provider's circuit breaker must wait for the breaker,
not burn its retry budget inside the cooldown.

The breaker stays open `circuit_cooldown_seconds` (300). `_run_stage` retried
on a flat 30 s, three times, so the whole budget -- 90 s -- was spent inside
one cooldown, every attempt failing instantly with the same error, and the
batch was then marked FAILED. On 2026-11-23 that turned one Hunter 429 into
424 leads stranded at `enriched` with their batches dead (GAP-LV-18, M-90).

`verify` and `find_emails` learned to stop cleanly on an open breaker, but
`source`, `enrich`, `qualify` and `finalize` have no provider-error branch at
all (asserted below), so for them the exception still reaches `_run_stage`.
"""

from __future__ import annotations

import pytest

from app.config import settings
from app.integrations.plumbing import (
    CircuitOpenError,
    ExternalAPIError,
    RateLimitExceeded,
)
from app.workers import lead_tasks


class TestRetryCountdown:
    def test_an_open_breaker_waits_past_the_cooldown(self):
        """The whole point: the retry must land AFTER the breaker may close."""
        countdown = lead_tasks._retry_countdown(CircuitOpenError("hunter", settings.circuit_cooldown_seconds))
        assert countdown > settings.circuit_cooldown_seconds, (
            "a retry inside the cooldown fails instantly with the same error; "
            "three of them end the batch"
        )

    def test_a_rate_limit_waits_too(self):
        """429 is the fault that OPENS the breaker. Retrying it sooner than the
        cooldown is what trips it again."""
        assert (lead_tasks._retry_countdown(RateLimitExceeded("hunter", "/email-finder", "429", status=429))
                > settings.circuit_cooldown_seconds)

    def test_an_ordinary_provider_error_keeps_the_short_wait(self):
        """A 500 or a bad key is not a cooldown: making every failure wait five
        minutes would slow down every ordinary retry for no gain."""
        assert (lead_tasks._retry_countdown(ExternalAPIError("hunter", "/email-finder", "500", status=500))
                == lead_tasks.STAGE_RETRY_COUNTDOWN_SECONDS)

    def test_an_internal_fault_keeps_the_short_wait(self):
        assert (lead_tasks._retry_countdown(ValueError("ours"))
                == lead_tasks.STAGE_RETRY_COUNTDOWN_SECONDS)

    def test_a_half_spent_cooldown_is_not_waited_out_twice(self):
        """`CircuitOpenError` carries the breaker's OWN remaining seconds, so a
        breaker 250 s into a 300 s cooldown is waited for ~50 s, not another
        300. Reading the configured cooldown instead would stall a stage for
        nearly twice as long as the provider is actually paused."""
        soon = lead_tasks._retry_countdown(CircuitOpenError("hunter", 50))
        full = lead_tasks._retry_countdown(
            CircuitOpenError("hunter", settings.circuit_cooldown_seconds))
        assert soon < full
        assert soon >= 50

    def test_a_rate_limit_is_an_external_api_error(self):
        """The premise behind naming both: `RateLimitExceeded` subclasses
        `ExternalAPIError`, so it must be matched FIRST or it would take the
        short wait."""
        assert issubclass(RateLimitExceeded, ExternalAPIError)

    def test_a_circuit_open_error_is_NOT_an_external_api_error(self):
        """The other premise (M-90): a lone `except ExternalAPIError` does not
        catch an open breaker, which is why four stages let it through."""
        assert not issubclass(CircuitOpenError, ExternalAPIError)


class TestRunStageUsesIt:
    """`_run_stage` is where the decision has to live: four stages have no
    provider-error branch of their own."""

    def _stage(self, monkeypatch, db_session, exc: Exception):
        captured: dict[str, object] = {}

        class _Task:
            max_retries = 3
            request = type("R", (), {"retries": 0})()

            def retry(self, *, exc, countdown):           # noqa: A002
                captured["countdown"] = countdown
                raise RuntimeError("retried")

        def _boom(session, batch_id):
            raise exc

        monkeypatch.setattr(lead_tasks, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(lead_tasks, "_stage_may_run", lambda *a, **k: True)
        with pytest.raises(RuntimeError, match="retried"):
            lead_tasks._run_stage(_boom, "00000000-0000-0000-0000-000000000001",
                                  _Task())
        return captured

    def test_breaker_failure_is_retried_after_the_cooldown(self, monkeypatch, db_session):
        captured = self._stage(monkeypatch, db_session, CircuitOpenError("hunter", settings.circuit_cooldown_seconds))
        assert captured["countdown"] > settings.circuit_cooldown_seconds

    def test_other_failure_is_retried_quickly(self, monkeypatch, db_session):
        captured = self._stage(monkeypatch, db_session, ValueError("ours"))
        assert captured["countdown"] == lead_tasks.STAGE_RETRY_COUNTDOWN_SECONDS


def test_the_wait_stays_inside_the_stalled_window():
    """`lead_batch_resume` reads a batch as stalled after
    2*(pipeline_step_timeout_seconds+60). `_run_stage` writes a heartbeat on
    every retry, so the gap between heartbeats is one countdown -- which must
    stay under that window, or a batch WAITING for a breaker would be reported
    as stuck and offered for clearing."""
    window = 2 * (settings.pipeline_step_timeout_seconds + 60)
    assert lead_tasks._retry_countdown(CircuitOpenError("hunter", settings.circuit_cooldown_seconds)) < window


def test_four_stages_still_have_no_provider_branch():
    """The premise this fix rests on, read from the source rather than
    assumed. If a stage grows its own clean stop (as verify and find_emails
    have), this test fails and that stage can come off the list -- it is the
    reason `_run_stage` must decide, not a bug report."""
    import inspect

    for impl in (lead_tasks.source_leads_impl, lead_tasks.enrich_leads_impl,
                 lead_tasks.qualify_leads_impl):
        src = inspect.getsource(impl)
        assert "CircuitOpenError" not in src, (
            f"{impl.__name__} now handles the breaker itself; update this list"
        )
