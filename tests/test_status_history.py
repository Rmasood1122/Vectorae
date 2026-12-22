"""Past incidents record themselves, and a busy worker is not a dead one.
Spec: docs/features/status-history.md."""

from __future__ import annotations

import asyncio

import fakeredis
import pytest

from app.api import status_public
from app.services import health_checks, status_history
from app.workers import beat_heartbeat

BG = "background-processing"
T0 = 1_797_970_000.0


@pytest.fixture()
def redis():
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


def _observe(redis, *steps):
    async def run():
        for at, status in steps:
            await status_history.observe(redis, {BG: status}, now=T0 + at)
        return await status_history.past(redis)
    return asyncio.new_event_loop().run_until_complete(run())


class TestHistory:
    def test_an_outage_is_kept_once_with_its_worst_status_and_times(self, redis):
        past = _observe(redis, (0, "degraded"), (60, "major_outage"), (300, "degraded"),
                        (600, "operational"), (630, "operational"))
        assert past == [{"component": BG, "status": "major_outage",
                         "started_at": status_history._iso(T0),
                         "resolved_at": status_history._iso(T0 + 600)}]

    def test_a_blip_and_an_ongoing_problem_are_not_past_incidents(self, redis):
        assert _observe(redis, (0, "major_outage"), (60, "operational"),
                        (100, "major_outage"), (900, "major_outage")) == []

    def test_only_the_newest_are_kept(self, redis, monkeypatch):
        monkeypatch.setattr(status_history, "KEEP", 2)
        past = _observe(redis, *[(i * 1000 + d, s) for i in range(3)
                                 for d, s in ((0, "degraded"), (500, "operational"))])
        assert [p["started_at"] for p in past] == [
            status_history._iso(T0 + 2000), status_history._iso(T0 + 1000)]

    def test_a_broken_redis_never_raises(self):
        assert _observe(object(), (0, "major_outage")) == []

    def test_health_checks_are_not_recorded_on_every_probe(self):
        status_history.reset()
        assert [status_history.due(), status_history.due()] == [True, False]


class TestBusyIsNotDown:
    def _status(self, redis):
        async def run():
            return await health_checks.check_celery_heartbeat(redis)
        celery = asyncio.new_event_loop().run_until_complete(run())
        return celery["status"], status_public.background_status({"status": "ok"}, celery)

    def test_a_running_worker_with_a_late_heartbeat_is_degraded(self, redis):
        asyncio.new_event_loop().run_until_complete(redis.set(health_checks.CELERY_WORKER_KEY, "1"))
        assert self._status(redis) == ("degraded", "degraded")

    def test_no_sign_of_a_worker_is_still_a_major_outage(self, redis):
        assert self._status(redis) == ("degraded", "major_outage")

    def test_the_worker_writes_the_key_the_check_reads(self, monkeypatch):
        fake = fakeredis.FakeRedis(decode_responses=True)
        monkeypatch.setattr("app.core.redis_client.get_sync_redis", lambda: fake)
        beat_heartbeat.mark_worker_alive()
        assert fake.get(health_checks.CELERY_WORKER_KEY) and 0 < fake.ttl(
            health_checks.CELERY_WORKER_KEY) <= beat_heartbeat.WORKER_KEY_TTL
