"""GAP-LV-05: company news that is not about the company.

THE BUG, VERBATIM. A lead whose company read "GGES" was served
"gges 0.0.12 — Geography and Environmental Science" as that prospect's news:
a PyPI release page. The name matched whole-word, the date was inside the
30-day window, and nothing else was checked. That text feeds the outreach
hook and Timing scoring, so the first line of a cold email congratulated a
contractor on a Python package.

It was never a prompt-injection breach -- prompt_safety.block wraps it
(R-L5) -- so this is precision only, and precision has a direction: a hook
that is wrong is worse than no hook, so every rule here fails CLOSED.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.integrations import newsapi

UTC = timezone.utc


class _Resp:
    def __init__(self, status, data):
        self.status_code, self._data, self.text = status, data, str(data)

    def json(self):
        return self._data


class _Client:
    def __init__(self, articles):
        self.articles, self.calls = articles, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, params=None, headers=None):
        self.calls.append((url, params))
        return _Resp(200, {"status": "ok", "articles": self.articles})


def _article(title, *, url="https://news.example.com/a", description="", days=2,
             now=None):
    now = now or datetime.now(UTC)
    return {"title": title, "description": description, "url": url,
            "publishedAt": (now - timedelta(days=days)).isoformat(),
            "source": {"name": "Example News"}}


def _fetch(monkeypatch, company, articles, now=None):
    client = _Client(articles)
    monkeypatch.setattr(newsapi, "_http", lambda: client)
    items = newsapi.fetch_company_news("key", company, now=now or datetime.now(UTC))
    return items, client


class TestTheOriginalBug:
    def test_a_pypi_release_page_is_not_company_news(self, monkeypatch):
        items, _ = _fetch(monkeypatch, "GGES", [
            _article("gges 0.0.12",
                     url="https://pypi.org/project/gges/0.0.12/",
                     description="Geography and Environmental Science")])
        assert items == []

    def test_the_same_page_is_refused_on_its_title_alone(self, monkeypatch):
        """An aggregator re-publishing it under its own host must not get it
        through: the excludeDomains parameter is advisory, and the local host
        check only sees the host it is given."""
        items, _ = _fetch(monkeypatch, "GGES", [
            _article("gges 0.0.12",
                     url="https://news.example.com/syndicated/gges",
                     description="Geography and Environmental Science")])
        assert items == []

    def test_real_news_about_that_same_company_still_gets_through(self, monkeypatch):
        """The fix must not simply mute the feature."""
        items, _ = _fetch(monkeypatch, "GGES", [
            _article("GGES wins the county inspection contract",
                     description="The firm will cover 40 sites.")])
        assert [i["headline"] for i in items] == [
            "GGES wins the county inspection contract"]


class TestSourceHost:
    @pytest.mark.parametrize("url", [
        "https://pypi.org/project/acme-fire/",
        "https://files.pythonhosted.org/packages/acme-fire.tar.gz",
        "https://www.npmjs.com/package/acme-fire",
        "https://github.com/acme/acme-fire/releases/tag/v1.2.0",
        "https://acme.github.io/acme-fire/",
        "https://crates.io/crates/acme-fire",
        "https://hub.docker.com/r/acme/acme-fire",
        "https://acme-fire.readthedocs.io/en/latest/",
    ])
    def test_registries_and_code_hosts_are_refused(self, monkeypatch, url):
        items, _ = _fetch(monkeypatch, "Acme Fire", [
            _article("Acme Fire ships a big update", url=url)])
        assert items == []

    @pytest.mark.parametrize("url", [
        "https://news.example.com/acme-fire",
        "https://www.localpaper.co.uk/business/acme-fire",
        "http://trade-journal.example.org/2026/acme",
    ])
    def test_ordinary_publishers_are_kept(self, monkeypatch, url):
        items, _ = _fetch(monkeypatch, "Acme Fire", [
            _article("Acme Fire ships a big update", url=url)])
        assert len(items) == 1

    def test_the_query_also_asks_newsapi_to_exclude_them(self, monkeypatch):
        _, client = _fetch(monkeypatch, "Acme Fire", [])
        params = client.calls[0][1]
        assert "pypi.org" in params["excludeDomains"]
        assert "github.com" in params["excludeDomains"]

    def test_the_query_no_longer_matches_on_article_bodies(self, monkeypatch):
        """A body match is how a passing mention looked like news."""
        _, client = _fetch(monkeypatch, "Acme Fire", [])
        assert client.calls[0][1]["searchIn"] == "title,description"

    def test_an_article_with_no_url_is_judged_on_its_title(self, monkeypatch):
        items, _ = _fetch(monkeypatch, "Acme Fire",
                          [_article("Acme Fire ships a big update", url=None)])
        assert len(items) == 1
        assert newsapi.host_of(None) == "" and newsapi.is_non_news_host(None) is False

    def test_a_subdomain_of_a_refused_host_is_also_refused(self):
        assert newsapi.is_non_news_host("https://docs.readthedocs.io/x") is True

    def test_a_host_that_merely_ends_in_the_same_letters_is_not(self):
        assert newsapi.is_non_news_host("https://notgithub.com/x") is False
        assert newsapi.is_non_news_host("https://mygithub.community/x") is False


class TestReleaseShape:
    @pytest.mark.parametrize("title", [
        "gges 0.0.12",
        "acme-fire 1.2",
        "acme-fire v2.1.0-rc1",
        "Acme Fire 10.4.2",
        "acme fire sdk 3.0.1",
    ])
    def test_a_name_then_a_version_is_not_news(self, title):
        assert newsapi.looks_like_a_release(title) is True

    @pytest.mark.parametrize("title", [
        "Acme Fire release notes for the spring season",
        "Acme Fire changelog published",
        "Acme Fire 3.0 release candidate is out",
        "Acme Fire lands on PyPI",
    ])
    def test_release_vocabulary_is_not_news(self, title):
        assert newsapi.looks_like_a_release(title) is True

    @pytest.mark.parametrize("title", [
        "Acme Fire wins the county inspection contract",
        "Acme Fire raises $4m to expand into Texas",
        "Acme Fire opens a second depot in Dallas",
        "Acme Fire names a new operations director",
        "Acme Fire turns 20 this year",
    ])
    def test_ordinary_business_headlines_are_news(self, title):
        assert newsapi.looks_like_a_release(title) is False

    def test_a_year_in_a_headline_is_not_a_version(self):
        assert newsapi.looks_like_a_release("Acme Fire 2026 outlook published") is False

    def test_release_words_in_the_summary_also_disqualify(self):
        assert newsapi.looks_like_a_release(
            "Acme Fire update", "Full changelog below.") is True

    def test_an_empty_title_is_not_a_release_it_is_simply_unusable(self):
        assert newsapi.looks_like_a_release("") is False
        assert newsapi.looks_like_a_release(None) is False


class TestAmbiguousNames:
    @pytest.mark.parametrize("company", ["Arc", "GO", "Co", "Ltd", "A1", "The Co"])
    def test_a_name_too_short_to_mean_anything_is_never_matched(self, company):
        assert newsapi.name_is_matchable(company) is False

    @pytest.mark.parametrize("company", ["Acme", "GGES", "Acme Fire Ltd"])
    def test_a_long_enough_name_is_matchable(self, company):
        assert newsapi.name_is_matchable(company) is True

    def test_no_provider_call_is_made_for_an_unmatchable_name(self, monkeypatch):
        """A short name would return junk, so the credit is not spent at all."""
        items, client = _fetch(monkeypatch, "Arc", [
            _article("Arc de Triomphe reopens to visitors")])
        assert items == [] and client.calls == []

    def test_a_single_word_name_must_be_in_the_title(self, monkeypatch):
        """A one-word name is cheap to say in passing, so a description-only
        mention is not enough -- "...unlike Acme..." is not Acme's news."""
        items, _ = _fetch(monkeypatch, "Acme", [
            _article("Rival opens in Dallas", description="Unlike Acme, it ships same-day.")])
        assert items == []

    def test_a_multi_word_name_may_be_in_the_description(self, monkeypatch):
        items, _ = _fetch(monkeypatch, "Acme Fire", [
            _article("County awards inspection work",
                     description="Acme Fire takes the contract.")])
        assert len(items) == 1

    def test_the_legal_form_does_not_count_towards_the_name_length(self):
        assert newsapi.company_core("Arc, LLC") == "arc"
        assert newsapi.name_is_matchable("Arc, LLC") is False

    def test_it_shares_one_definition_with_the_citation_gate(self):
        """signal_radar decides whether a stored headline may be CITED; this
        decides whether it is stored at all. Two copies would drift and the
        two layers would disagree about whether a headline is about a lead."""
        from app.services.signal_radar import normalise_company

        for name in ("Acme Fire Ltd", "Arc, LLC", "The Acme Company", "GGES"):
            assert newsapi.company_core(name) == normalise_company(name)


class TestWhatDidNotChange:
    def test_the_window_is_still_thirty_days(self, monkeypatch):
        now = datetime.now(UTC)
        items, _ = _fetch(monkeypatch, "Acme Fire", [
            _article("Acme Fire wins a contract", days=2, now=now),
            _article("Acme Fire old news", days=45, now=now)], now=now)
        assert [i["headline"] for i in items] == ["Acme Fire wins a contract"]

    def test_an_unrelated_story_is_still_dropped(self, monkeypatch):
        items, _ = _fetch(monkeypatch, "Acme Fire", [
            _article("Unrelated story", description="about someone else")])
        assert items == []

    def test_a_partial_word_match_is_still_not_a_match(self):
        assert newsapi.mentions("Acme", "Acme Corp raises money") is True
        assert newsapi.mentions("Acme", "Acmetron expands") is False

    def test_an_http_error_still_raises(self, monkeypatch):
        class _Bad(_Client):
            def get(self, url, params=None, headers=None):
                return _Resp(401, {"message": "bad key"})

        monkeypatch.setattr(newsapi, "_http", lambda: _Bad([]))
        with pytest.raises(newsapi.NewsUnavailable):
            newsapi.fetch_company_news("key", "Acme Fire")

    def test_at_most_three_articles_come_back(self, monkeypatch):
        items, _ = _fetch(monkeypatch, "Acme Fire", [
            _article(f"Acme Fire story number {i}", url=f"https://news.example.com/{i}")
            for i in range(9)])
        assert len(items) == 3
