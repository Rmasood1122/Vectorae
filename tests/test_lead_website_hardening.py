"""Defects found by review of the lead website reader, each pinned here
(docs/features/lead-website-reader.md, "Hardening after review").

Offline: the canned web of tests/test_lead_website.py, a pinned clock, and
synthetic hosts and names only (R-S5).
"""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from celery.exceptions import SoftTimeLimitExceeded

from app.services import lead_website as lw
from app.services import safe_fetch, sequence_engine
from app.workers import website_tasks
from tests.test_lead_website import (  # noqa: F401 -- fixtures
    ABOUT, NOW, make_lead, page, record, robots, run, site, strategy, switch_on, web,
)


def _activate(db, strategy):
    strategy.campaign_state = sequence_engine.CAMPAIGN_ACTIVE
    db.commit()


def _home(body: str, **kwargs):
    return page("https://example.com/", body, **kwargs)


# --- robots.txt ------------------------------------------------------------


@pytest.mark.parametrize("mark", ["﻿", "ï»¿"])
def test_a_byte_order_mark_does_not_turn_disallow_into_allow(db_session, strategy, web, mark):
    lead = make_lead(db_session, strategy)
    fake = web(site(**{"https://example.com/robots.txt":
                       robots("example.com", mark + "User-agent: *\nDisallow: /\n")}))
    rec = lw.read(db_session, lead, now=NOW)
    assert rec["status"] == "robots_disallowed"
    assert fake.calls == ["https://example.com/robots.txt"]


def test_a_truncated_robots_file_is_not_trusted(db_session, strategy, web):
    lead = make_lead(db_session, strategy)
    cut = robots("example.com", "User-agent: Otherbot\nDisallow: /x\n")
    cut.truncated = True
    fake = web(site(**{"https://example.com/robots.txt": cut}))
    rec = lw.read(db_session, lead, now=NOW)
    assert (rec["status"], rec["reason"]) == ("robots_disallowed", "robots_unreadable")
    assert fake.calls == ["https://example.com/robots.txt"]


def test_a_redirect_to_another_host_obeys_that_hosts_robots(db_session, strategy, web):
    lead = make_lead(db_session, strategy)
    pages = site()
    pages["https://example.com/robots.txt"] = robots("example.com", "User-agent: *\nAllow: /\n")
    pages["https://example.com/"] = _home("<html><body><p>Shop text</p></body></html>",
                                          final="https://shop.example.com/")
    pages["https://shop.example.com/robots.txt"] = robots(
        "shop.example.com", "User-agent: *\nDisallow: /\n")
    fake = web(pages)
    rec = lw.read(db_session, lead, now=NOW)
    assert rec["status"] == "robots_disallowed"
    assert "https://shop.example.com/robots.txt" in fake.calls
    assert rec["text_excerpt"] == ""


def test_a_redirect_to_another_host_is_read_when_its_robots_allow(db_session, strategy, web):
    lead = make_lead(db_session, strategy)
    pages = site()
    pages["https://example.com/"] = _home("<html><body><p>Shop text</p></body></html>",
                                          final="https://shop.example.com/")
    fake = web(pages)          # shop.example.com/robots.txt answers 404: no rules
    rec = lw.read(db_session, lead, now=NOW)
    assert rec["status"] == "ok" and rec["text_excerpt"] == "Shop text"
    assert "https://shop.example.com/robots.txt" in fake.calls


@pytest.mark.parametrize("href", [
    "https://example.com/about/../private/owner-notes",
    "https://example.com/about/%2e%2e/private/owner-notes",
    "/about/./../private/contact",
    "/about//private/contact",
])
def test_a_dot_segment_path_is_never_requested(db_session, strategy, web, href):
    lead = make_lead(db_session, strategy)
    pages = site()
    pages["https://example.com/robots.txt"] = robots(
        "example.com", "User-agent: *\nDisallow: /private/\n")
    pages["https://example.com/"] = _home(f'<html><body><a href="{href}">x</a></body></html>')
    fake = web(pages)
    lw.read(db_session, lead, now=NOW)
    assert not any("private" in httpx.URL(call).path for call in fake.calls), fake.calls


# --- platforms are never requested (R-L3) ------------------------------------


@pytest.mark.parametrize("domain", ["facebook.com", "www.facebook.com", "m.facebook.com",
                                    "linkedin.com", "yelp.com", "instagram.com"])
def test_a_lead_whose_domain_is_a_platform_is_refused_before_any_request(
        db_session, strategy, web, domain):
    lead = make_lead(db_session, strategy, domain=domain)
    fake = web(site(domain))
    rec = lw.read(db_session, lead, now=NOW)
    assert (rec["status"], rec["reason"]) == ("social_host", "social_host")
    assert fake.calls == []


def test_a_person_profile_behind_a_dot_segment_is_not_kept():
    assert lw._social_url("https://www.linkedin.com/company/../in/pat-sample-12345") is None
    assert lw._social_url("https://www.linkedin.com/company/%2e%2e/in/pat-sample") is None
    assert lw._social_url("https://www.linkedin.com/company/example-heating") \
        == "https://linkedin.com/company/example-heating"


# --- no address is stored ----------------------------------------------------


@pytest.mark.parametrize("addr", [
    "pat.sample@example.com", "josé.garcía@example.com",
    "pat.sample@müller-example.de", "pat.sample＠example.com", "pat.sample@example",
    "pat.sample @ example.com", "pat.sample(at)example.com", "pat.sample [at] example.com",
    "pat.sample [at] example [dot] com",
])
def test_written_address_shapes_are_removed(db_session, strategy, web, addr):
    lead = make_lead(db_session, strategy)
    pages = site()
    pages["https://example.com/"] = _home(
        f"<html><head><title>T {addr}</title></head><body><p>Owner {addr} here</p></body></html>")
    web(pages)
    blob = repr(lw.read(db_session, lead, now=NOW))
    assert addr not in blob and "pat.sample" not in blob and "example.de" not in blob, blob


def test_ordinary_copy_is_kept_by_the_address_scrub():
    kept = "Open at 9, look at our work. Furnaces at example prices (at cost)."
    assert lw._clean(kept, 500) == kept


def test_an_address_in_a_redirected_home_path_is_not_stored(db_session, strategy, web):
    lead = make_lead(db_session, strategy)
    pages = site()
    pages["https://example.com/"] = _home(
        ABOUT, final="https://example.com/u/pat.sample@example.com/home")
    web(pages)
    rec = lw.read(db_session, lead, now=NOW)
    assert "pat.sample" not in repr(rec)
    assert rec["pages"] == [lw.PATH_WITHHELD]


# --- phones --------------------------------------------------------------------


def test_prompt_context_carries_no_phone_number(db_session, strategy, web):
    lead = make_lead(db_session, strategy)
    pages = site()
    pages["https://example.com/"] = _home(
        "<html><head><title>Call 512-555-0100 now</title></head><body>"
        "<p>Ring +1 (512) 555 0100 or 512.555.0100. Serving since 1999, zip 62701.</p>"
        "</body></html>")
    web(pages)
    lw.read(db_session, lead, now=NOW)
    db_session.commit()
    context = lw.prompt_context(lead)
    assert "555" not in context and "0100" not in context, context
    assert "1999" in context and "62701" in context


@pytest.mark.parametrize("anchor", [
    '<a href="tel:+15550100177">Pat\'s personal cell</a>',
    '<a href="tel:+15550100177" title="Owner mobile">Call</a>',
    '<a href="tel:+15550100177" aria-label="after hours">Ring</a>',
])
def test_a_tel_link_that_says_it_is_somebodys_own_line_is_left_out(
        db_session, strategy, web, anchor):
    lead = make_lead(db_session, strategy)
    pages = site()
    pages["https://example.com/"] = _home(
        f'<html><body>{anchor}<a href="tel:+15550100100">Office</a></body></html>')
    web(pages)
    rec = lw.read(db_session, lead, now=NOW)
    assert rec["tel_links"] == ["+15550100100"]


# --- the run -------------------------------------------------------------------


@pytest.mark.parametrize("value", [12345, "   ", "www.", ["example.com"]])
def test_an_unreadable_domain_value_does_not_starve_the_queue(db_session, strategy, web, value):
    _activate(db_session, strategy)
    switch_on(db_session, website_reader_leads_per_run=2)
    bad = [make_lead(db_session, strategy, domain=None, extra={"company_domain": value},
                     minutes=i) for i in range(2)]
    good = make_lead(db_session, strategy, minutes=100)
    web(site())
    run(db_session)
    run(db_session)
    assert record(db_session, good)["status"] == "ok"
    for lead in bad:
        assert record(db_session, lead)["status"] in ("no_domain", "unsafe_url")


def test_a_soft_time_limit_is_not_stored_as_an_error(db_session, strategy, monkeypatch):
    _activate(db_session, strategy)
    switch_on(db_session)
    first = make_lead(db_session, strategy, minutes=0)
    second = make_lead(db_session, strategy, domain="example.org", minutes=1)

    def out_of_time(url, **_kwargs):
        raise SoftTimeLimitExceeded()

    monkeypatch.setattr(safe_fetch, "fetch_page", out_of_time)
    with pytest.raises(SoftTimeLimitExceeded):
        lw.read(db_session, first, now=NOW)
    db_session.rollback()
    out = website_tasks.read_websites_impl(db_session, now=NOW + timedelta(minutes=1))
    assert out["stopped_early"] is True and out["errors"] == 0
    assert record(db_session, first) is None and record(db_session, second) is None
