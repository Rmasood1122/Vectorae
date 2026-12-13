"""The website reader as a stage of the lead run (P6.1, P6.2).

Spec: docs/features/run-pipeline-v2-website-stage.md. One lead settled before
the next and a handover rather than one pass over the batch (M-92), the
heartbeat and cleared-batch refusal every stage owes (M-107), a per-batch
budget where 0 is off (M-82), and a result saying what it did NOT open.
Offline: canned pages, pinned clocks (M-69), synthetic hosts (R-S5).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.db.models import LeadStatus
from app.services import lead_search_recovery, lead_website, safe_fetch, system_settings
from app.workers import lead_tasks

NOW = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
BUDGET = lead_website.STAGE_BUDGET_SETTING

HOME = ('<html><head><title>Example Heating and Air</title><meta name="description" '
        'content="Family heating repair in Springfield."></head><body><h1>Heating repair'
        '</h1><p>We fix furnaces.</p><a href="/about-us">About</a></body></html>')
ABOUT = "<html><head><title>About</title></head><body><p>Since 1999.</p></body></html>"


def _page(url: str, html: str, *, kind: str = "text/html") -> safe_fetch.FetchResult:
    title, text = ("", html) if kind == "text/plain" else safe_fetch.html_to_text(html)
    return safe_fetch.FetchResult(url=url, final_url=url, status_code=200, content_type=kind,
                                  bytes_read=len(html), truncated=False, title=title,
                                  text=text, raw=html)


def _missing() -> safe_fetch.FetchFailed:
    return safe_fetch.FetchFailed("the website answered HTTP 404", status_code=404)


class Web:
    """A canned web. Every fetch is recorded; an unknown URL answers 404."""

    def __init__(self, pages: dict) -> None:
        self.pages, self.calls = dict(pages), []

    def __call__(self, url, **_kwargs):
        self.calls.append(url)
        answer = self.pages.get(url, _missing())
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def hosts(self) -> set:
        return {safe_fetch.urlparse(url).hostname for url in self.calls}


@pytest.fixture()
def web(monkeypatch):
    def _install(*domains, robots: str | None = None) -> Web:
        pages: dict = {}
        for d in domains:
            pages[f"https://{d}/robots.txt"] = (
                _missing() if robots is None
                else _page(f"https://{d}/robots.txt", robots, kind="text/plain"))
            pages[f"https://{d}/"] = _page(f"https://{d}/", HOME)
            pages[f"https://{d}/about-us"] = _page(f"https://{d}/about-us", ABOUT)
        fake = Web(pages)
        monkeypatch.setattr(safe_fetch, "fetch_page", fake)
        return fake
    return _install


@pytest.fixture()
def pinned(monkeypatch):
    """No wall clock anywhere: a test pinning a clock pins every timestamp it
    compares against (M-69)."""
    monkeypatch.setattr(lead_tasks, "_heartbeat_now", lambda: NOW)
    monkeypatch.setattr(lead_tasks, "_clock", lambda: 0.0)
    monkeypatch.setattr(lead_website, "_now", lambda: NOW)


@pytest.fixture()
def stage_session(db_session, monkeypatch):
    """`_run_stage` opens a session of its own; offline that is a different
    in-memory database unless pointed at this one."""
    monkeypatch.setattr(lead_tasks, "SessionLocal", lambda: db_session)
    return db_session


class _Task:
    """The slice of a Celery task that `_run_stage` reads."""

    max_retries = 3

    class request:          # mirrors Celery's attribute name
        retries = 0

    def retry(self, exc=None, countdown=None):      # pragma: no cover
        raise AssertionError(f"the website stage must not retry: {exc!r}")


def _batch(db, strategy, stage=m.BatchStage.VERIFYING) -> m.LeadBatch:
    batch = m.LeadBatch(strategy_id=strategy.id, source_provider="fakesource",
                        verifier_provider="fakeverifier", requested_leads=5, stage=stage)
    db.add(batch)
    db.commit()
    return batch


def _leads(db, strategy, batch, domains, *, status=LeadStatus.VERIFIED) -> list[m.Lead]:
    leads = [m.Lead(strategy_id=strategy.id, batch_id=batch.id, source="fakesource",
                    external_id=f"W{uuid.uuid4().hex[:8]}", full_name=f"Pat Doe {i}",
                    company=f"Contractor {i} LLC", status=status,
                    enrichment_json={"company_domain": d} if d else {},
                    created_at=NOW - timedelta(days=1) + timedelta(minutes=i))
             for i, d in enumerate(domains)]
    db.add_all(leads)
    db.commit()
    return leads


def _records(db, leads) -> list:
    db.expire_all()
    return [(db.get(m.Lead, lead.id).enrichment_json or {}).get(lead_website.KEY)
            for lead in leads]


def _switch_on(db, **values):
    for key, value in {"website_reader_enabled": True, **values}.items():
        system_settings.set(db, key, value)


def _run(db, batch):
    return lead_tasks.read_lead_websites_impl(db, batch.id)


def _run_to_the_end(db, batch, limit=20) -> int:
    for runs in range(1, limit + 1):
        try:
            _run(db, batch)
        except lead_tasks.StageIncomplete:
            continue
        return runs
    raise AssertionError("the stage never finished")


class TestOffByDefault:
    def test_the_reader_flag_still_defaults_off_and_gates_the_stage(
            self, db_session, verified_strategy, web, pinned):
        """The default is NOT changed by this phase: moving a paid,
        network-touching path into the click is an operator's call (M-81)."""
        assert system_settings.DEFAULTS["website_reader_enabled"][0] is False
        fake = web("example.com")
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch, ["example.com"])

        assert _run(db_session, batch) == {"skipped": "disabled"}
        assert fake.calls == []
        assert _records(db_session, leads) == [None]


class TestOneLeadAtATime:
    def test_one_lead_is_settled_before_the_next_so_a_retry_pays_nothing_twice(
            self, db_session, verified_strategy, web, pinned, monkeypatch):
        domains = ["one.example.com", "two.example.com", "three.example.com"]
        fake = web(*domains)
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch, domains)
        _switch_on(db_session)
        monkeypatch.setattr(lead_tasks, "_clock", iter([0.0, 10_000.0]).__next__)

        with pytest.raises(lead_tasks.StageIncomplete):
            _run(db_session, batch)

        stored = _records(db_session, leads)
        assert stored[0] and stored[0]["status"] == lead_website.OK
        assert stored[1:] == [None, None]
        assert fake.hosts() == {"one.example.com"}

        # The handover pays for nothing it already has.
        monkeypatch.setattr(lead_tasks, "_clock", lambda: 0.0)
        fake.calls.clear()
        _run(db_session, batch)
        assert "one.example.com" not in fake.hosts()

    def test_the_stage_hands_over_instead_of_one_pass_over_the_batch(
            self, db_session, verified_strategy, web, pinned, monkeypatch):
        domains = [f"d{n}.example.com" for n in range(5)]
        fake = web(*domains)
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch, domains)
        _switch_on(db_session)
        ticks = iter(float(n) * 10_000 for n in range(1_000))
        monkeypatch.setattr(lead_tasks, "_clock", lambda: next(ticks))

        assert _run_to_the_end(db_session, batch) == 5
        assert all(r and r["status"] == lead_website.OK
                   for r in _records(db_session, leads))
        homes = [url for url in fake.calls if url.endswith(".example.com/")]
        assert sorted(homes) == sorted(f"https://{d}/" for d in domains)

    def test_a_five_hundred_lead_batch_finishes_across_handovers(
            self, db_session, verified_strategy, web, pinned, monkeypatch):
        """P6.1's own criterion. The shape M-92 forbids -- one pass over the
        whole batch -- could not finish this at all."""
        domains = [f"h{n}.example.com" for n in range(500)]
        web(*domains)
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch, domains)
        _switch_on(db_session, **{BUDGET: 500})
        monkeypatch.setattr(lead_tasks, "WEBSITE_CHUNK", 100)

        assert _run_to_the_end(db_session, batch, limit=10) == 5
        assert all(_records(db_session, leads))
        assert _run(db_session, batch)["not_opened"] == 0


class TestStageMayRun:
    def test_the_stage_starts_through_stage_may_run_and_writes_its_heartbeat(
            self, db_session, verified_strategy, web, pinned, stage_session):
        web("example.com")
        batch = _batch(db_session, verified_strategy)
        _leads(db_session, verified_strategy, batch, ["example.com"])
        _switch_on(db_session)
        batch.updated_at = NOW - timedelta(hours=5)
        db_session.commit()
        batch_id = batch.id

        result = lead_tasks._run_stage(lead_tasks.read_lead_websites_impl,
                                      str(batch_id), _Task())

        assert result["read"] == 1
        db_session.expire_all()
        after = db_session.get(m.LeadBatch, batch_id)
        assert after.updated_at.replace(tzinfo=timezone.utc) == NOW
        # No BatchStage of its own: this change adds no migration.
        assert after.stage is m.BatchStage.VERIFYING

    def test_a_cleared_batch_is_refused_and_fetches_nothing(
            self, db_session, verified_strategy, web, pinned, stage_session):
        fake = web("example.com")
        batch = _batch(db_session, verified_strategy, stage=m.BatchStage.FAILED)
        ids = [lead.id for lead in
               _leads(db_session, verified_strategy, batch, ["example.com"])]
        batch.error = lead_search_recovery.CLEARED_PREFIX + " by the owner"
        db_session.commit()
        _switch_on(db_session)

        result = lead_tasks._run_stage(lead_tasks.read_lead_websites_impl,
                                      str(batch.id), _Task())

        assert result == {"skipped": lead_tasks.SKIPPED_CLEARED}
        assert fake.calls == []
        db_session.expire_all()
        assert [(db_session.get(m.Lead, i).enrichment_json or {}).get(lead_website.KEY)
                for i in ids] == [None]


class TestReaderUnchanged:
    def test_robots_and_safe_fetch_behaviour_is_unchanged(
            self, db_session, verified_strategy, web, pinned):
        """The stage calls the SAME reader: robots.txt first, a Disallow stops
        before any page, every fetch through safe_fetch (R-L7)."""
        fake = web("blocked.example.com", robots="User-agent: *\nDisallow: /\n")
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch, ["blocked.example.com"])
        _switch_on(db_session)

        result = _run(db_session, batch)

        assert fake.calls == ["https://blocked.example.com/robots.txt"]
        record = _records(db_session, leads)[0]
        assert record["status"] == "robots_disallowed" and record["robots"] == "disallowed"
        assert result["read"] == 1 and result["ok"] == 0


class TestBudget:
    def test_the_per_batch_fetch_budget_is_a_setting_and_zero_means_off(
            self, db_session, verified_strategy, web, pinned):
        default, _description = system_settings.DEFAULTS[BUDGET]
        assert isinstance(default, int) and default > 0
        fake = web("one.example.com", "two.example.com")
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch,
                       ["one.example.com", "two.example.com"])
        _switch_on(db_session, **{BUDGET: 0})

        # 0 is off: a negative is not storable, and 0 is what every numeric
        # setting in that file already means by "off" (M-82).
        assert _run(db_session, batch) == {"skipped": "zero_budget",
                                          "not_opened": 2, "no_domain": 0}
        assert fake.calls == []
        assert _records(db_session, leads) == [None, None]
        assert [lead.status for lead in leads] == [LeadStatus.VERIFIED] * 2

    def test_the_budget_bounds_the_batch_not_one_run(
            self, db_session, verified_strategy, web, pinned, monkeypatch):
        """A handover must not be able to spend the budget again: the leads
        that hold a record are the proof of what was spent."""
        domains = [f"b{n}.example.com" for n in range(4)]
        fake = web(*domains)
        batch = _batch(db_session, verified_strategy)
        _leads(db_session, verified_strategy, batch, domains)
        _switch_on(db_session, **{BUDGET: 2})
        monkeypatch.setattr(lead_tasks, "WEBSITE_CHUNK", 1)

        assert _run_to_the_end(db_session, batch) == 2
        assert len(fake.hosts()) == 2
        assert _run(db_session, batch)["read"] == 0

    def test_leads_not_opened_are_reported_not_dropped(
            self, db_session, verified_strategy, web, pinned):
        """The owner asked for EVERY website. A run that opened some of them
        must say so rather than imply it opened all."""
        domains = [f"n{n}.example.com" for n in range(3)]
        fake = web(*domains, "gone.example.com")
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch, domains + [None, None])
        # A DROPPED lead is never opened and is in neither figure.
        dropped = _leads(db_session, verified_strategy, batch, ["gone.example.com"],
                         status=LeadStatus.DROPPED)
        _switch_on(db_session, **{BUDGET: 1})

        result = _run(db_session, batch)

        # Two sites with a domain were not opened; two leads have no domain to
        # open at all (P6.3's input, not this stage's).
        assert (result["read"], result["not_opened"], result["no_domain"]) == (1, 2, 2)
        assert "gone.example.com" not in fake.hosts()
        assert _records(db_session, dropped) == [None]
        db_session.expire_all()
        assert all(db_session.get(m.Lead, lead.id).status is LeadStatus.VERIFIED
                   for lead in leads)
        assert len([r for r in _records(db_session, leads) if r]) == 1

    def test_a_hand_edited_budget_row_falls_back_to_the_default(
            self, db_session, verified_strategy, web, pinned):
        """`_coerce` refuses a bool for an int key, so such a row can only
        come from a hand edit or a migration: read it defensively (M-82)."""
        web("example.com")
        batch = _batch(db_session, verified_strategy)
        _leads(db_session, verified_strategy, batch, ["example.com"])
        _switch_on(db_session)
        db_session.execute(m.SystemSetting.__table__.update()
                           .where(m.SystemSetting.key == BUDGET)
                           .values(value_json={"v": True}))
        db_session.commit()

        assert _run(db_session, batch)["read"] == 1


class TestInTheChain:
    def test_the_stage_runs_between_verify_and_finalize(self, monkeypatch):
        names = []

        class FakeChain:
            def __init__(self, *sigs):
                names.extend(sig.task for sig in sigs)

            def apply_async(self):
                return None

        monkeypatch.setattr(lead_tasks, "chain", FakeChain)
        lead_tasks.start_lead_chain(str(uuid.uuid4()))

        assert names.index(lead_tasks.WEBSITE_TASK_NAME) == (
            names.index("leadpilot.leads.verify") + 1)
        assert names.index("leadpilot.leads.finalize") == (
            names.index(lead_tasks.WEBSITE_TASK_NAME) + 1)

    def test_the_task_replaces_itself_and_keeps_the_chain(
            self, db_session, verified_strategy, pinned, stage_session, monkeypatch):
        batch_id = str(_batch(db_session, verified_strategy).id)
        replaced = {}

        class Replaced(Exception):
            pass

        def replace(sig):
            replaced.update(task=sig.task, kwargs=dict(sig.kwargs))
            return Replaced()

        def boom(*_args, **_kwargs):
            raise lead_tasks.StageIncomplete(uuid.uuid4(), {})

        monkeypatch.setattr(lead_tasks, "read_lead_websites_impl", boom)
        monkeypatch.setattr(lead_tasks.read_lead_websites, "replace", replace)
        with pytest.raises(Replaced):
            lead_tasks.read_lead_websites(batch_id=batch_id)

        assert replaced == {"task": lead_tasks.WEBSITE_TASK_NAME,
                            "kwargs": {"batch_id": batch_id}}
