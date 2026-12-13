"""Job posts for one lead: three layers, cheapest first, and a date on everything.

docs/features/run-pipeline-v2-job-posts.md. Every fixture is synthetic (R-S5)
and recorded here; nothing in this file opens a socket (R-S6, R-G6): the ATS
boards and the paid source answer from an in-memory transport.
"""

from __future__ import annotations

import io
import json
import tokenize
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from app.integrations.plumbing import CircuitOpenError
from app.services import job_posts as jp

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
MODULE = Path(jp.__file__)


def _ld(*nodes) -> str:
    return "".join(f'<script type="application/ld+json">{json.dumps(n)}</script>' for n in nodes)


def _page(body: str) -> str:
    return f"<html><head><title>Careers</title></head><body>{body}</body></html>"


def _posting(**over) -> dict:
    node = {"@context": "https://schema.org", "@type": "JobPosting",
            "title": "HVAC Service Technician", "datePosted": "2026-11-20",
            "validThrough": "2027-01-31T00:00:00Z"}
    node.update(over)
    return {k: v for k, v in node.items() if v is not None}


class Wire:
    """An in-memory stand-in for the network: records every URL asked for."""

    def __init__(self, routes: dict[str, object]):
        self.routes, self.seen = routes, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(str(request.url))
        for prefix, answer in self.routes.items():
            if str(request.url).startswith(prefix):
                if isinstance(answer, int):
                    return httpx.Response(answer, json={"error": "synthetic"})
                return httpx.Response(200, json=answer)
        return httpx.Response(404, json={})

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


def _reader(fake_redis, wire: Wire) -> jp.BoardReader:
    return jp.BoardReader(redis=fake_redis, http=wire.client(), sleep=lambda s: None)


# --------------------------------------------------------------------------
# Layer 1: schema.org JobPosting on the lead's own careers page
# --------------------------------------------------------------------------


class TestCareersPage:
    def test_a_dated_posting_is_read_with_its_three_fields(self):
        posts = jp.parse_careers_page(_page(_ld(_posting())), now=NOW)
        assert len(posts) == 1
        post = posts[0]
        assert post.title == "HVAC Service Technician"
        assert post.posted_at == datetime(2026, 11, 20, tzinfo=timezone.utc)
        assert post.valid_through == datetime(2027, 1, 31, tzinfo=timezone.utc)
        assert post.date_basis == jp.BASIS_EMPLOYER == "employer_posted"
        assert post.source == jp.SOURCE_CAREERS_PAGE
        assert post.still_open is True

    def test_a_posting_past_its_valid_through_is_closed(self):
        posts = jp.parse_careers_page(
            _page(_ld(_posting(validThrough="2026-12-01"))), now=NOW)
        assert posts[0].still_open is False

    def test_a_posting_with_no_valid_through_is_neither_open_nor_closed(self):
        posts = jp.parse_careers_page(_page(_ld(_posting(validThrough=None))), now=NOW)
        assert posts[0].still_open is None

    def test_postings_inside_a_graph_a_list_and_a_typed_list_are_found(self):
        html = _page(_ld(
            {"@context": "https://schema.org", "@graph": [
                {"@type": "Organization", "name": "Northwind Heating Example"},
                _posting(title="Installer")]},
            [_posting(title="Dispatcher")],
            _posting(**{"@type": ["Thing", "jobposting"], "title": "Apprentice"})))
        assert sorted(p.title for p in jp.parse_careers_page(html, now=NOW)) == [
            "Apprentice", "Dispatcher", "Installer"]

    def test_an_undated_posting_carries_no_date_and_the_basis_none(self):
        posts = jp.parse_careers_page(_page(_ld(_posting(datePosted=None))), now=NOW)
        assert posts[0].posted_at is None
        assert posts[0].date_basis == jp.BASIS_NONE == "none"

    @pytest.mark.parametrize("bad", ["soon", "", 20261120, True, {"x": 1}, "2026-13-45",
                                     "0001-01-01", "9999-12-31"])
    def test_a_date_that_is_not_a_date_is_no_date(self, bad):
        posts = jp.parse_careers_page(_page(_ld(_posting(datePosted=bad))), now=NOW)
        assert posts[0].posted_at is None
        assert posts[0].date_basis == jp.BASIS_NONE

    def test_broken_json_ld_and_other_types_are_ignored_not_raised(self):
        html = _page('<script type="application/ld+json">{not json</script>'
                     + _ld({"@type": "LocalBusiness", "name": "Northwind Heating Example"},
                           "a string", 7, None))
        assert jp.parse_careers_page(html, now=NOW) == []

    def test_a_title_is_cleaned_and_capped(self):
        dirty = "<b>Lead   Plumber</b>\n\x00" + "x" * 500
        post = jp.parse_careers_page(_page(_ld(_posting(title=dirty))), now=NOW)[0]
        assert post.title.startswith("Lead Plumber")
        assert "<" not in post.title and "\x00" not in post.title
        assert len(post.title) <= jp.TITLE_MAX_CHARS

    def test_deeply_nested_json_ld_does_not_recurse_for_ever(self):
        node: dict = _posting()
        for _ in range(200):
            node = {"@graph": [node]}
        assert jp.parse_careers_page(_page(_ld(node)), now=NOW) == []

    def test_no_more_than_the_cap_of_postings_is_kept(self):
        html = _page(_ld([_posting(title=f"Role {i}") for i in range(jp.MAX_POSTS + 40)]))
        assert len(jp.parse_careers_page(html, now=NOW)) == jp.MAX_POSTS


# --------------------------------------------------------------------------
# "There is a jobs page" is not evidence
# --------------------------------------------------------------------------


class TestNoDatedEvidence:
    def test_a_careers_page_with_no_job_posting_markup_is_no_dated_evidence(self):
        html = _page("<h1>Join our team</h1><ul><li>Technician</li><li>Installer</li></ul>")
        result = jp.check(company_domain="northwind-heating.example.com",
                          careers_html=html, careers_url="https://example.com/careers", now=NOW)
        assert result.status == jp.STATUS_UNDATED == "no_dated_evidence"
        assert result.posts == ()
        assert jp.is_fresh(result, NOW) is False

    def test_an_undated_posting_never_sets_a_freshness_signal(self):
        html = _page(_ld(_posting(datePosted=None)))
        result = jp.check(company_domain="example.com", careers_html=html, now=NOW)
        assert result.status == jp.STATUS_UNDATED
        assert len(result.posts) == 1 and result.posts[0].date_basis == jp.BASIS_NONE
        assert jp.is_fresh(result, NOW) is False
        assert jp.is_fresh(result.posts[0], NOW) is False
        # Not even with an absurd window: no date is no date.
        assert jp.is_fresh(result, NOW, window_days=100_000) is False

    def test_an_undated_posting_makes_no_evidence_row(self):
        post = jp.parse_careers_page(_page(_ld(_posting(datePosted=None))), now=NOW)[0]
        assert jp.evidence_fields(post) is None

    def test_a_lead_with_no_company_is_skipped_not_dropped(self):
        result = jp.check(company_domain=None, careers_html=None, now=NOW)
        assert result.status == jp.STATUS_SKIPPED == "skipped"
        assert result.reason == "no_company"
        assert result.layers == () and result.posts == ()
        assert jp.is_fresh(result, NOW) is False


# --------------------------------------------------------------------------
# Freshness: under 90 days, with the clock handed in
# --------------------------------------------------------------------------


def _post(days_old: float, **over) -> jp.JobPost:
    fields = dict(title="Technician", posted_at=NOW - timedelta(days=days_old),
                  date_basis=jp.BASIS_EMPLOYER, source=jp.SOURCE_CAREERS_PAGE,
                  still_open=None, valid_through=None, url=None)
    fields.update(over)
    return jp.JobPost(**fields)


class TestIsFresh:
    def test_the_default_window_is_ninety_days(self):
        assert jp.WINDOW_DAYS == 90

    @pytest.mark.parametrize("days_old, expected", [
        (0, True), (1, True), (89, True), (89.99, True), (90, False), (91, False), (400, False)])
    def test_fresh_means_strictly_under_the_window(self, days_old, expected):
        assert jp.is_fresh(_post(days_old), NOW) is expected

    def test_the_window_is_a_parameter(self):
        assert jp.is_fresh(_post(20), NOW, window_days=30) is True
        assert jp.is_fresh(_post(40), NOW, window_days=30) is False

    def test_a_closed_posting_is_not_fresh_however_recent(self):
        assert jp.is_fresh(_post(3, still_open=False), NOW) is False

    def test_a_vendor_first_seen_date_counts_and_keeps_its_basis(self):
        post = _post(10, date_basis=jp.BASIS_VENDOR, source=jp.SOURCE_PREDICTLEADS)
        assert jp.is_fresh(post, NOW) is True

    def test_a_date_with_the_basis_none_is_never_fresh(self):
        assert jp.is_fresh(_post(3, date_basis=jp.BASIS_NONE), NOW) is False

    def test_a_date_in_the_future_is_not_fresh_beyond_a_day_of_zone_skew(self):
        assert jp.is_fresh(_post(-0.5), NOW) is True
        assert jp.is_fresh(_post(-3), NOW) is False

    def test_now_is_required_and_must_carry_a_zone(self):
        with pytest.raises(TypeError):
            jp.is_fresh(_post(1))  # type: ignore[call-arg]
        with pytest.raises(ValueError):
            jp.is_fresh(_post(1), datetime(2026, 12, 13))

    def test_a_result_is_fresh_when_any_post_in_it_is(self):
        result = jp.JobPostResult(status=jp.STATUS_DATED, reason="",
                                  posts=(_post(300), _post(5)), layers=(), notes=())
        assert jp.is_fresh(result, NOW) is True
        stale = jp.JobPostResult(status=jp.STATUS_DATED, reason="",
                                 posts=(_post(300),), layers=(), notes=())
        assert jp.is_fresh(stale, NOW) is False

    def test_the_module_never_reads_the_wall_clock(self):
        text = MODULE.read_text()
        for call in ("datetime.now(", "utcnow", ".today(", "time.time(", "monotonic("):
            assert call not in text, call


# --------------------------------------------------------------------------
# Layer 2: free ATS boards, by a DISCOVERED token only
# --------------------------------------------------------------------------

BOARD_LINKS = {
    "greenhouse": "https://boards.greenhouse.io/northwindexample/jobs/123",
    "lever": "https://jobs.lever.co/northwind-example/abc-def",
    "ashby": "https://jobs.ashbyhq.com/NorthwindExample",
    # REQUIREMENT CHANGED (M-62), review fix 5: this token was
    # "NorthwindExample1". A discovered board must now be the lead's own, and a
    # name with a digit added does not spell the company's name.
    "smartrecruiters": "https://careers.smartrecruiters.com/NorthwindExample",
    "workable": "https://apply.workable.com/northwind-example/j/ABC123/",
    "recruitee": "https://northwindexample.recruitee.com/o/installer",
}


def _links(*hrefs: str) -> str:
    return _page("".join(f'<a href="{h}">Apply</a>' for h in hrefs))


#: REQUIREMENT CHANGED (M-62), review fix 5: `discover_boards` used to return
#: ANY vendor-board link on the page. It now returns only a board shown to be
#: the lead's own, so the discovery tests below hand in the lead's company
#: name -- the synthetic company every BOARD_LINKS token spells. What each
#: test asserts about PARSING a link is unchanged.
LEAD = {"company_name": "Northwind Example"}


@pytest.fixture()
def any_owner(monkeypatch):
    """For the tests that pin what is NOT a token at all: the ownership check
    is switched to "yes", so a link that wrongly parsed would be RETURNED and
    the test would fail -- it cannot pass merely because the board was judged
    somebody else's."""
    monkeypatch.setattr(jp, "is_leads_board", lambda ref, **kw: True)


class TestDiscovery:
    @pytest.mark.parametrize("provider, href", sorted(BOARD_LINKS.items()))
    def test_each_board_is_found_from_a_link_on_the_page(self, provider, href):
        refs = jp.discover_boards(_links("https://example.com/about", href), **LEAD)
        assert [(r.provider) for r in refs] == [provider]
        assert refs[0].token.lower().replace("-", "").startswith("northwind")

    def test_greenhouse_embeds_carry_the_token_in_the_query(self):
        html = _page('<script src="https://boards.greenhouse.io/embed/job_board/js'
                     '?for=northwindexample"></script>')
        assert jp.discover_boards(html, **LEAD) == [
            jp.BoardRef("greenhouse", "northwindexample")]

    def test_the_page_url_itself_counts_as_a_link(self):
        refs = jp.discover_boards("<html></html>", "https://jobs.lever.co/northwind-example",
                                  **LEAD)
        assert refs == [jp.BoardRef("lever", "northwind-example")]

    @pytest.mark.parametrize("href", [
        "https://example.com/careers",                       # the lead's own site
        "https://boards.greenhouse.io/",                     # no token
        "https://boards.greenhouse.io/embed/job_board",      # reserved word, no ?for=
        "https://apply.workable.com/j/ABC123",               # a job shortlink, no account
        "https://www.recruitee.com/pricing",                 # the vendor's own site
        "https://jobs.lever.co/..%2f..%2fadmin",             # not a token
        "https://jobs.lever.co/a b",
        "https://jobs.lever.co.evil.example.com/northwind",  # look-alike host
        "https://evil.example.com/?u=jobs.lever.co/northwind",
        "http://jobs.lever.co/northwind-example",            # not https
        "javascript:alert(1)", "mailto:jobs@example.com", "", "#",
    ])
    def test_nothing_else_yields_a_token(self, href, any_owner):
        assert jp.discover_boards(_links(href)) == []

    def test_a_company_name_alone_never_yields_a_token(self, any_owner):
        html = _page("<h1>Northwind Heating Example is hiring</h1><p>We use Greenhouse.</p>")
        assert jp.discover_boards(html, "https://example.com/careers",
                                  company_name="Northwind Heating Example",
                                  company_domain="northwind-heating.example.com") == []

    def test_duplicates_collapse_and_the_number_of_boards_is_capped(self):
        # REQUIREMENT CHANGED (M-62), review fix 5: the ten extra links were
        # ten OTHER tokens on one vendor; those are no longer the lead's
        # boards. The cap is now exercised with the lead's own board on
        # several vendors, which is the only way one lead has many.
        own = [BOARD_LINKS[name] for name in ("lever", "lever", "greenhouse", "ashby",
                                              "workable", "recruitee")]
        refs = jp.discover_boards(_links(*own), **LEAD)
        assert len(refs) == jp.MAX_BOARDS == 2
        assert refs == [jp.BoardRef("lever", "northwind-example"),
                        jp.BoardRef("greenhouse", "northwindexample")]


GREENHOUSE = {"jobs": [{"title": "Service Technician", "first_published": "2026-11-01T09:00:00-05:00",
                        "updated_at": "2026-12-12T09:00:00-05:00",
                        "absolute_url": "https://boards.greenhouse.io/northwindexample/jobs/1"}]}
LEVER = [{"text": "Installer", "createdAt": 1795000000000,
          "hostedUrl": "https://jobs.lever.co/northwind-example/1"}]
ASHBY = {"jobs": [{"title": "Dispatcher", "publishedAt": "2026-10-30T00:00:00.000+00:00",
                   "isListed": True, "jobUrl": "https://jobs.ashbyhq.com/NorthwindExample/1"},
                  {"title": "Hidden", "publishedAt": "2026-12-01T00:00:00.000+00:00",
                   "isListed": False}]}
SMART = {"content": [{"name": "Estimator", "releasedDate": "2026-12-01T10:00:00.000Z"}]}
WORKABLE = {"name": "Northwind Example", "jobs": [{"title": "Apprentice",
                                                   "published_on": "2026-12-01"}]}
RECRUITEE = {"offers": [{"title": "Electrician", "published_at": "2026-11-15 08:00:00 UTC",
                         "status": "published"}]}


class TestBoards:
    def test_greenhouse_uses_first_published_not_updated_at(self, fake_redis):
        wire = Wire({"https://boards-api.greenhouse.io/v1/boards/northwindexample/jobs": GREENHOUSE})
        posts = _reader(fake_redis, wire).read(jp.BoardRef("greenhouse", "northwindexample"), now=NOW)
        assert len(wire.seen) == 1
        assert posts[0].title == "Service Technician"
        assert posts[0].posted_at == datetime(2026, 11, 1, 14, 0, tzinfo=timezone.utc)
        assert posts[0].date_basis == jp.BASIS_EMPLOYER
        assert posts[0].source == "greenhouse" and posts[0].still_open is True

    def test_lever_reads_an_epoch_millisecond_date(self, fake_redis):
        wire = Wire({"https://api.lever.co/v0/postings/northwind-example": LEVER})
        posts = _reader(fake_redis, wire).read(jp.BoardRef("lever", "northwind-example"), now=NOW)
        assert posts[0].posted_at == datetime.fromtimestamp(1795000000, tz=timezone.utc)
        assert posts[0].source == "lever" and posts[0].date_basis == jp.BASIS_EMPLOYER

    def test_ashby_reports_an_unlisted_posting_as_closed(self, fake_redis):
        wire = Wire({"https://api.ashbyhq.com/posting-api/job-board/NorthwindExample": ASHBY})
        posts = _reader(fake_redis, wire).read(jp.BoardRef("ashby", "NorthwindExample"), now=NOW)
        assert [(p.title, p.still_open) for p in posts] == [("Dispatcher", True), ("Hidden", False)]

    def test_smartrecruiters_reads_released_date(self, fake_redis):
        wire = Wire({"https://api.smartrecruiters.com/v1/companies/NorthwindExample1/postings": SMART})
        posts = _reader(fake_redis, wire).read(
            jp.BoardRef("smartrecruiters", "NorthwindExample1"), now=NOW)
        assert posts[0].posted_at == datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)

    def test_workable_is_listed_but_undated_because_its_date_field_is_unverified(self, fake_redis):
        wire = Wire({"https://apply.workable.com/api/v1/widget/accounts/northwind-example": WORKABLE})
        posts = _reader(fake_redis, wire).read(jp.BoardRef("workable", "northwind-example"), now=NOW)
        assert posts[0].title == "Apprentice"
        assert posts[0].posted_at is None and posts[0].date_basis == jp.BASIS_NONE
        assert jp.is_fresh(posts[0], NOW) is False

    def test_recruitee_is_asked_on_the_customers_own_subdomain(self, fake_redis):
        wire = Wire({"https://northwindexample.recruitee.com/api/offers": RECRUITEE})
        posts = _reader(fake_redis, wire).read(jp.BoardRef("recruitee", "northwindexample"), now=NOW)
        assert wire.seen == ["https://northwindexample.recruitee.com/api/offers/"]
        assert posts[0].posted_at == datetime(2026, 11, 15, 8, 0, tzinfo=timezone.utc)

    def test_a_ref_that_discovery_would_not_have_made_is_refused_without_a_call(self, fake_redis):
        wire = Wire({})
        reader = _reader(fake_redis, wire)
        for ref in (jp.BoardRef("lever", "../admin"), jp.BoardRef("recruitee", "a.b"),
                    jp.BoardRef("indeed", "northwind"), jp.BoardRef("lever", "")):
            with pytest.raises(jp.BoardUnavailable):
                reader.read(ref, now=NOW)
        assert wire.seen == []

    @pytest.mark.parametrize("status", [404, 429, 500])
    def test_a_refusing_board_is_asked_exactly_once_and_never_retried(self, fake_redis, status):
        wire = Wire({"https://apply.workable.com/": status})
        with pytest.raises(jp.BoardUnavailable):
            _reader(fake_redis, wire).read(jp.BoardRef("workable", "northwind-example"), now=NOW)
        assert len(wire.seen) == 1

    def test_an_open_breaker_is_a_board_unavailable_not_a_crash(self, fake_redis, monkeypatch):
        # M-90: CircuitOpenError is NOT an ExternalAPIError.
        reader = _reader(fake_redis, Wire({}))

        def boom(*a, **k):
            raise CircuitOpenError("lever_board", 300)

        monkeypatch.setattr(jp._BoardHttp, "call", boom)
        with pytest.raises(jp.BoardUnavailable) as caught:
            reader.read(jp.BoardRef("lever", "northwind-example"), now=NOW)
        assert caught.value.reason == "paused"

    def test_an_answer_of_the_wrong_shape_is_no_posts(self, fake_redis):
        wire = Wire({"https://api.lever.co/": {"unexpected": "object"},
                     "https://boards-api.greenhouse.io/": {"jobs": "nope"}})
        reader = _reader(fake_redis, wire)
        assert reader.read(jp.BoardRef("lever", "northwind-example"), now=NOW) == []
        assert reader.read(jp.BoardRef("greenhouse", "northwindexample"), now=NOW) == []

    def test_the_same_board_is_not_fetched_twice(self, fake_redis):
        wire = Wire({"https://api.lever.co/": LEVER})
        reader = _reader(fake_redis, wire)
        ref = jp.BoardRef("lever", "northwind-example")
        assert reader.read(ref, now=NOW) == reader.read(ref, now=NOW)
        assert len(wire.seen) == 1


# --------------------------------------------------------------------------
# The three layers together
# --------------------------------------------------------------------------


class TestLayers:
    def test_dated_json_ld_stops_before_any_board_is_asked(self, fake_redis):
        wire = Wire({"https://api.lever.co/": LEVER})
        html = _page(_ld(_posting()) + f'<a href="{BOARD_LINKS["lever"]}">Apply</a>')
        result = jp.check(company_domain="example.com", careers_html=html, now=NOW,
                          boards=_reader(fake_redis, wire))
        assert result.status == jp.STATUS_DATED
        assert result.layers == (jp.LAYER_CAREERS_PAGE,)
        assert wire.seen == []
        assert jp.is_fresh(result, NOW) is True

    def test_a_board_is_asked_only_when_the_page_itself_gave_no_date(self, fake_redis):
        wire = Wire({"https://api.lever.co/": LEVER})
        # REQUIREMENT CHANGED (M-62), review fix 5: `company_name` is handed
        # in because a board is asked only when it is the lead's own.
        result = jp.check(company_domain="example.com", careers_html=_links(BOARD_LINKS["lever"]),
                          now=NOW, boards=_reader(fake_redis, wire), **LEAD)
        assert result.status == jp.STATUS_DATED
        assert result.layers == (jp.LAYER_CAREERS_PAGE, jp.LAYER_BOARDS)
        assert [p.source for p in result.posts] == ["lever"]

    def test_with_no_discovered_token_no_board_is_ever_called(self, fake_redis):
        wire = Wire({})
        html = _page("<h1>Northwind Heating Example careers</h1>")
        result = jp.check(company_domain="northwind-heating.example.com", careers_html=html,
                          careers_url="https://example.com/careers", now=NOW,
                          boards=_reader(fake_redis, wire))
        assert wire.seen == []
        assert result.status == jp.STATUS_UNDATED
        assert result.layers == (jp.LAYER_CAREERS_PAGE,)

    def test_a_domain_with_no_page_calls_nothing_at_all(self, fake_redis):
        wire = Wire({})
        result = jp.check(company_domain="example.com", careers_html=None, now=NOW,
                          boards=_reader(fake_redis, wire))
        assert wire.seen == []
        assert result.status == jp.STATUS_UNDATED and result.reason == "no_careers_page"

    def test_a_failing_board_is_a_note_and_the_lead_still_gets_an_answer(self, fake_redis):
        wire = Wire({"https://api.lever.co/": 429})
        # `company_name`: see the note in the test above (review fix 5).
        result = jp.check(company_domain="example.com", careers_html=_links(BOARD_LINKS["lever"]),
                          now=NOW, boards=_reader(fake_redis, wire), **LEAD)
        assert result.status == jp.STATUS_UNDATED
        assert "lever:rate_limited" in result.notes

    def test_the_paid_layer_is_not_reached_by_default(self, fake_redis):
        result = jp.check(company_domain="example.com", careers_html=_page(""), now=NOW)
        assert jp.LAYER_PAID not in result.layers

    def test_a_disabled_paid_source_is_recorded_as_refused_and_sends_nothing(self, fake_redis):
        wire = Wire({})
        paid = jp.PredictLeadsSource(redis=fake_redis, http=wire.client())
        result = jp.check(company_domain="example.com", careers_html=_page(""), now=NOW,
                          paid=paid, spend_check=lambda usd: True)
        assert wire.seen == []
        assert "predictleads:disabled" in result.notes
        assert jp.LAYER_PAID not in result.layers


# --------------------------------------------------------------------------
# Layer 3: the paid adapter is present, disabled, and refuses
# --------------------------------------------------------------------------

PREDICT = {"data": [
    {"id": "a", "type": "job_opening", "attributes": {
        "title": "Field Supervisor", "url": "https://example.com/jobs/1",
        "first_seen_at": "2026-11-28T06:00:00Z", "last_seen_at": "2026-12-12T06:00:00Z",
        "posted_at": None, "status": None}},
    {"id": "b", "type": "job_opening", "attributes": {
        "title": "Office Manager", "first_seen_at": "2026-10-01T06:00:00Z",
        "posted_at": "2026-09-20T00:00:00Z", "status": "closed"}}]}


def _paid(fake_redis, wire, monkeypatch, *, enabled=True, credentials=True):
    if credentials:
        monkeypatch.setattr(jp, "_credentials", lambda: ("synthetic-key", "synthetic-token"))
    return jp.PredictLeadsSource(redis=fake_redis, http=wire.client(), enabled=enabled,
                                 sleep=lambda s: None)


class TestPaidSource:
    def test_the_flags_default_to_off_and_the_budget_to_nothing(self):
        assert jp.FLAG_DEFAULT is False
        assert jp.PAID_FLAG_DEFAULT is False
        assert jp.PAID_BUDGET_DEFAULT_USD == 0.0
        assert jp.OWNER_MONTHLY_CAP_USD == 50.0

    def test_with_no_argument_the_source_reads_the_setting_and_it_is_off(self, fake_redis):
        wire = Wire({"https://predictleads.com/": PREDICT})
        source = jp.PredictLeadsSource(redis=fake_redis, http=wire.client())
        assert source.enabled is False
        with pytest.raises(jp.PaidLookupRefused) as caught:
            source.lookup("example.com", now=NOW, spend_check=lambda usd: True)
        assert caught.value.reason == "disabled"
        assert wire.seen == []

    @pytest.mark.parametrize("truthy", [1, "true", "yes", object()])
    def test_only_the_boolean_true_switches_it_on(self, fake_redis, truthy):
        source = jp.PredictLeadsSource(redis=fake_redis, http=Wire({}).client(), enabled=truthy)
        assert source.enabled is False

    @pytest.mark.parametrize("spend_check, reason", [
        (None, "no_spend_check"),
        (lambda usd: False, "spend_refused"),
        (lambda usd: 1, "spend_refused"),            # truthy is not True
        (lambda usd: 1 / 0, "spend_refused"),        # a check that breaks refuses
    ])
    def test_enabled_is_not_enough_without_a_passing_spend_check(
            self, fake_redis, monkeypatch, spend_check, reason):
        wire = Wire({"https://predictleads.com/": PREDICT})
        source = _paid(fake_redis, wire, monkeypatch)
        with pytest.raises(jp.PaidLookupRefused) as caught:
            source.lookup("example.com", now=NOW, spend_check=spend_check)
        assert caught.value.reason == reason
        assert wire.seen == []

    def test_the_spend_check_is_asked_for_the_dearest_price_of_one_lookup(
            self, fake_redis, monkeypatch):
        asked = []
        source = _paid(fake_redis, Wire({"https://predictleads.com/": PREDICT}), monkeypatch)
        source.lookup("example.com", now=NOW, spend_check=lambda usd: asked.append(usd) or True)
        assert asked == [jp.PREDICTLEADS_USD_PER_LOOKUP] == [0.04]

    def test_no_credentials_refuses_before_any_call(self, fake_redis, monkeypatch):
        wire = Wire({"https://predictleads.com/": PREDICT})
        source = _paid(fake_redis, wire, monkeypatch, credentials=False)
        with pytest.raises(jp.PaidLookupRefused) as caught:
            source.lookup("example.com", now=NOW, spend_check=lambda usd: True)
        assert caught.value.reason == "no_credentials" and wire.seen == []

    @pytest.mark.parametrize("domain", ["", "localhost", "a/b.example.com", "exa mple.com",
                                        "example.com/../x", "https://example.com", None])
    def test_a_value_that_is_not_a_domain_refuses_before_any_call(
            self, fake_redis, monkeypatch, domain):
        wire = Wire({"https://predictleads.com/": PREDICT})
        with pytest.raises(jp.PaidLookupRefused) as caught:
            _paid(fake_redis, wire, monkeypatch).lookup(domain, now=NOW,
                                                        spend_check=lambda usd: True)
        assert caught.value.reason == "bad_domain" and wire.seen == []

    def test_null_status_is_not_open_and_first_seen_is_labelled_as_the_vendors(
            self, fake_redis, monkeypatch):
        wire = Wire({"https://predictleads.com/api/v3/companies/example.com/job_openings": PREDICT})
        posts = _paid(fake_redis, wire, monkeypatch).lookup(
            "Example.com", now=NOW, spend_check=lambda usd: True)
        assert len(wire.seen) == 1
        first, second = posts
        assert first.source == jp.SOURCE_PREDICTLEADS
        assert first.posted_at == datetime(2026, 11, 28, 6, 0, tzinfo=timezone.utc)
        assert first.date_basis == jp.BASIS_VENDOR == "vendor_first_seen"
        assert first.still_open is None, "null means no closure keyword was found, NOT open"
        assert second.date_basis == jp.BASIS_EMPLOYER
        assert second.posted_at == datetime(2026, 9, 20, tzinfo=timezone.utc)
        assert second.still_open is False
        assert not any(p.still_open is True for p in posts)

    def test_all_three_locks_open_reaches_the_paid_layer_last(self, fake_redis, monkeypatch):
        wire = Wire({"https://predictleads.com/": PREDICT})
        result = jp.check(company_domain="example.com", careers_html=_page(""), now=NOW,
                          paid=_paid(fake_redis, wire, monkeypatch),
                          spend_check=lambda usd: True)
        assert result.layers == (jp.LAYER_CAREERS_PAGE, jp.LAYER_PAID)
        assert result.status == jp.STATUS_DATED and jp.is_fresh(result, NOW) is True

    def test_the_paid_layer_is_skipped_when_a_free_layer_already_dated_it(
            self, fake_redis, monkeypatch):
        wire = Wire({"https://predictleads.com/": PREDICT})
        result = jp.check(company_domain="example.com", careers_html=_page(_ld(_posting())),
                          now=NOW, paid=_paid(fake_redis, wire, monkeypatch),
                          spend_check=lambda usd: True)
        assert wire.seen == [] and jp.LAYER_PAID not in result.layers

    @pytest.mark.parametrize("spent, cost, budget, ok", [
        (0.0, 0.04, 0.0, False),          # the default budget: nothing fits
        (0.0, 0.04, 10.0, True),
        (9.97, 0.04, 10.0, False),        # would cross it
        (9.96, 0.04, 10.0, True),         # lands exactly on it
        (0.0, 0.04, 60.0, False),         # a budget above the owner's cap is no budget
        (0.0, 0.04, -1.0, False), (-5.0, 0.04, 10.0, False), (0.0, 0.0, 10.0, False),
        (float("nan"), 0.04, 10.0, False), (0.0, 0.04, float("inf"), False),
        (None, 0.04, 10.0, False), ("0", 0.04, 10.0, False), (True, 0.04, 10.0, False),
    ])
    def test_fits_budget(self, spent, cost, budget, ok):
        assert jp.fits_budget(spent_usd=spent, cost_usd=cost, budget_usd=budget) is ok


# --------------------------------------------------------------------------
# Evidence rows, exclusions, and what the module must never contain
# --------------------------------------------------------------------------


class TestContract:
    def test_a_post_becomes_one_dated_lead_evidence_row(self):
        from app.services import lead_evidence

        post = jp.parse_careers_page(_page(_ld(_posting())), now=NOW,
                                     page_url="https://example.com/careers")[0]
        fields = jp.evidence_fields(post)
        assert fields["kind"] == lead_evidence.HIRING_SIGNAL
        # REQUIREMENT CHANGED (M-62), review fix 4: `source` was the bare
        # provider name, which made two postings from one source on one date
        # ONE row. It now carries a per-posting key, and the bare name moved
        # into the detail (TestOneRowPerPosting).
        assert fields["source"] == jp.evidence_source(post)
        assert jp.provider_of(fields["source"]) == jp.SOURCE_CAREERS_PAGE
        assert fields["observed_at"] == post.posted_at
        assert fields["summary"] == "HVAC Service Technician"
        assert fields["source_ref"] == "https://example.com/careers"
        assert fields["detail"] == {"provider": jp.SOURCE_CAREERS_PAGE,
                                    "date_basis": "employer_posted", "still_open": True,
                                    "valid_through": "2027-01-31T00:00:00+00:00"}
        json.dumps(fields["detail"])

    def test_every_source_name_fits_the_evidence_source_column(self):
        # M-100: SQLite does not enforce String(60); count the characters.
        for name in jp.SOURCES:
            assert 0 < len(name) <= 60

    def test_every_result_carries_date_basis_source_and_still_open(self):
        post = _post(1)
        for field in ("posted_at", "date_basis", "source", "still_open"):
            assert hasattr(post, field)
        assert post.date_basis in jp.BASES == ("employer_posted", "vendor_first_seen", "none")

    def test_excluded_sources_are_named_and_no_host_of_theirs_is_reachable(self, monkeypatch):
        assert set(jp.EXCLUDED) == {"indeed", "upwork", "fiverr", "resellers"}
        for host in ("indeed.com", "upwork.com", "fiverr.com"):
            # Ownership answered "yes": the link must fail to be a board at all.
            monkeypatch.setattr(jp, "is_leads_board", lambda ref, **kw: True)
            assert jp.discover_boards(_links(f"https://www.{host}/cmp/northwind/jobs")) == []
            assert not any(host in pattern for pattern in jp.BOARD_HOSTS)

    def test_post_text_reaches_a_model_only_through_prompt_safety(self):
        """There is NO model call in this module, so the only way post text can
        reach one is through whoever adds it later -- and R-L5 binds them. This
        pins the 'no model here' half; the docstring carries the other."""
        code = MODULE.read_text()
        names = {t.string for t in tokenize.generate_tokens(io.StringIO(code).readline)
                 if t.type == tokenize.NAME}
        assert not names & {"anthropic", "anthropic_client", "openai_client", "claude",
                            "messages", "complete", "generate"}
        assert "R-L5" in jp.__doc__

    def test_the_module_opens_no_connection_of_its_own(self):
        """STEPS.yaml P4.2: every fetch goes through the repo's own layers."""
        text = MODULE.read_text()
        for word in ("httpx", "requests", "urllib.request", "socket", "aiohttp"):
            assert word not in text, word


# --------------------------------------------------------------------------
# Review fix 4: one evidence row per POSTING
# --------------------------------------------------------------------------

COMPANY = "Northwind Example"


class TestOneRowPerPosting:
    def test_two_postings_from_one_source_on_one_day_do_not_share_a_row_identity(self):
        """`lead_evidence`'s identity is (lead, kind, source, observed_at). Two
        vacancies posted the same day on one board shared all four and the
        second overwrote the first."""
        day = NOW - timedelta(days=4)
        one = _post(4, title="Installer", source="greenhouse", posted_at=day,
                    url="https://boards.greenhouse.io/northwindexample/jobs/1")
        two = _post(4, title="Dispatcher", source="greenhouse", posted_at=day,
                    url="https://boards.greenhouse.io/northwindexample/jobs/2")
        a, b = jp.evidence_fields(one), jp.evidence_fields(two)
        assert a["observed_at"] == b["observed_at"] == day
        assert a["source"] != b["source"]
        # Same title, different posting: still two rows.
        third = "https://boards.greenhouse.io/northwindexample/jobs/3"
        twin = jp.evidence_fields(_post(4, title="Installer", source="greenhouse",
                                        posted_at=day, url=third))
        assert twin["source"] != a["source"]
        # Two JSON-LD postings on ONE careers page share the page's URL.
        page = "https://example.com/careers"
        ld_a = jp.evidence_fields(_post(4, title="Installer", url=page))
        ld_b = jp.evidence_fields(_post(4, title="Dispatcher", url=page))
        assert ld_a["source"] != ld_b["source"]

    def test_the_same_posting_read_again_keeps_its_identity(self):
        post = _post(4, title="Installer", source="lever",
                     url="https://jobs.lever.co/northwind-example/1")
        again = _post(4, title="Installer", source="lever",
                      url="https://jobs.lever.co/northwind-example/1", still_open=False)
        assert jp.evidence_fields(post)["source"] == jp.evidence_fields(again)["source"]

    def test_the_provider_is_still_readable_from_the_row(self):
        """THE CONSEQUENCE for a consumer: `source` is no longer the bare
        provider name. Filter with `provider_of(source)`, a `LIKE 'lever:%'`
        prefix, or `detail["provider"]` -- never `source == "lever"`."""
        for name in jp.SOURCES:
            fields = jp.evidence_fields(_post(1, source=name, title="A", url=None))
            assert fields["source"].startswith(name + jp.SOURCE_SEPARATOR)
            assert fields["source"] != name
            assert jp.provider_of(fields["source"]) == name
            assert fields["detail"]["provider"] == name
        assert jp.provider_of("lever") == "lever"            # a row written before the fix
        assert jp.provider_of("company_website:no_https") == "company_website"

    def test_every_per_posting_source_fits_the_column(self):
        # M-100: SQLite does not enforce String(60); count the characters.
        from app.db.models import LeadEvidence

        width = LeadEvidence.source.type.length
        assert width == 60
        longest = max(jp.SOURCES, key=len)
        assert len(longest) + len(jp.SOURCE_SEPARATOR) + jp.POSTING_KEY_CHARS <= width
        for name in jp.SOURCES:
            fields = jp.evidence_fields(_post(1, source=name, title="T" * 500,
                                              url="https://example.com/" + "p" * 400))
            assert len(fields["source"]) <= width

    def test_the_posting_key_holds_no_words_of_the_posting(self):
        fields = jp.evidence_fields(_post(1, title="Installer jane@example.com",
                                          source="lever", url=None))
        key = fields["source"].split(jp.SOURCE_SEPARATOR, 1)[1]
        assert len(key) == jp.POSTING_KEY_CHARS and set(key) <= set("0123456789abcdef")


# --------------------------------------------------------------------------
# Review fix 5: a token is matched WHOLE, a bad URL is a note, and a board
# must be the lead's own
# --------------------------------------------------------------------------


class TestTokenAndUrl:
    @pytest.mark.parametrize("token", ["northwind\n", "northwind-example\n", "a\n",
                                       "northwind\r\n", "\nnorthwind", "north\nwind"])
    def test_a_token_with_a_line_break_is_refused_without_a_call(self, fake_redis, token):
        """`$` matches before a trailing newline, so "northwind\\n" passed the
        token check and the URL built from it raised inside the HTTP client --
        an exception no caller of `read` was told to expect."""
        wire = Wire({"https://api.lever.co/": LEVER})
        with pytest.raises(jp.BoardUnavailable) as caught:
            _reader(fake_redis, wire).read(jp.BoardRef("lever", token), now=NOW)
        assert caught.value.reason == "not_discovered"
        assert wire.seen == []

    def test_a_url_the_client_refuses_to_build_is_a_noted_failure(self, fake_redis,
                                                                  monkeypatch):
        def boom(*a, **k):
            raise httpx.InvalidURL("Invalid non-printable ASCII character in URL")

        monkeypatch.setattr(jp._BoardHttp, "call", boom)
        with pytest.raises(jp.BoardUnavailable) as caught:
            _reader(fake_redis, Wire({})).read(jp.BoardRef("lever", "northwind-example"),
                                               now=NOW)
        assert caught.value.reason == "bad_url"
        # ... and through `check` it is a note; the lead still gets an answer.
        result = jp.check(company_domain="example.com", company_name=COMPANY,
                          careers_html=_links(BOARD_LINKS["lever"]), now=NOW,
                          boards=_reader(fake_redis, Wire({})))
        assert result.status == jp.STATUS_UNDATED
        assert "lever:bad_url" in result.notes

    def test_any_other_failure_inside_a_board_read_is_a_note_too(self, fake_redis, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("synthetic text that must not be kept")

        monkeypatch.setattr(jp._BoardHttp, "call", boom)
        with pytest.raises(jp.BoardUnavailable) as caught:
            _reader(fake_redis, Wire({})).read(jp.BoardRef("lever", "northwind-example"),
                                               now=NOW)
        assert caught.value.reason == "bad_answer"
        assert "synthetic" not in str(caught.value)


OTHER_BOARD = "https://jobs.lever.co/southfield-sample/abc"


class TestTheBoardMustBeTheLeads:
    def test_a_link_to_another_companys_board_is_skipped_with_a_note(self):
        skipped: list[str] = []
        refs = jp.discover_boards(_links(OTHER_BOARD, BOARD_LINKS["greenhouse"]),
                                  company_name=COMPANY, company_domain="example.com",
                                  skipped=skipped)
        assert refs == [jp.BoardRef("greenhouse", "northwindexample")]
        assert skipped == ["lever:not_the_leads_board"]
        assert "southfield" not in "".join(skipped)        # no page text in a note

    def test_another_companys_vacancies_never_become_this_leads_evidence(self, fake_redis):
        """A supplier's, a parent's or a "we're also hiring at" link: before the
        fix its postings came back as THIS lead's hiring signal."""
        wire = Wire({"https://api.lever.co/": LEVER})
        result = jp.check(company_domain="example.com", company_name=COMPANY,
                          careers_html=_links(OTHER_BOARD), now=NOW,
                          boards=_reader(fake_redis, wire))
        assert wire.seen == []                              # the other board is not even asked
        assert result.posts == ()
        assert result.status == jp.STATUS_UNDATED
        assert result.notes == ("lever:not_the_leads_board",)
        assert jp.is_fresh(result, NOW) is False

    @pytest.mark.parametrize(("name", "domain", "token", "own"), [
        ("Northwind Example LLC", None, "northwind-example", True),     # the name, spelled out
        ("Northwind Example", None, "NorthwindExample", True),
        (None, "northwindexample.example", "northwindexample", True),   # the domain's label
        (None, "www.northwind-example.example", "northwindexample", True),
        ("Northwind Example", "example.com", "northwind", False),       # half a name is not it
        ("Northwind Example", "example.com", "northwindexamplegroup", False),
        ("Southfield Sample", "southfield.example", "northwind-example", False),
        (None, None, "northwind-example", False),                       # nothing to go on
        ("", "", "northwind-example", False),
    ])
    def test_own_means_the_token_spells_the_name_or_the_domain_label(self, name, domain,
                                                                    token, own):
        assert jp.is_leads_board(jp.BoardRef("lever", token), company_name=name,
                                 company_domain=domain) is own

    def test_the_name_rule_is_the_repos_own_not_a_new_matcher(self, monkeypatch):
        from app.services import domain_lookup

        seen = []

        def spy(business, organization, domain):
            seen.append((business, organization, domain))
            return True

        monkeypatch.setattr(domain_lookup, "names_match", spy)
        assert jp.is_leads_board(jp.BoardRef("lever", "anything"), company_name="Some Name",
                                 company_domain=None) is True
        assert seen == [("Some Name", None, "anything")]

    def test_with_no_identity_handed_in_no_board_is_trusted(self, fake_redis):
        skipped: list[str] = []
        assert jp.discover_boards(_links(BOARD_LINKS["lever"]), skipped=skipped) == []
        assert skipped == ["lever:not_the_leads_board"]
        wire = Wire({"https://api.lever.co/": LEVER})
        result = jp.check(company_domain=None, careers_html=_links(BOARD_LINKS["lever"]),
                          now=NOW, boards=_reader(fake_redis, wire))
        assert wire.seen == [] and result.posts == ()

    def test_a_skipped_link_does_not_use_up_the_board_cap(self):
        others = [f"https://jobs.lever.co/southfield-{i}" for i in range(6)]
        refs = jp.discover_boards(_links(*others, BOARD_LINKS["lever"]), company_name=COMPANY)
        assert refs == [jp.BoardRef("lever", "northwind-example")]
