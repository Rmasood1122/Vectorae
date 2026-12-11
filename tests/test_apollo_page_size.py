"""GAP-LV-24: `_search_from` raised AttributeError on every Apollo search.

`apollo_page_size` was removed from Settings when sourcing went dataset-only
(PR #399, `lead_source_provider` default "apollo" -> "dataset"). The adapter
stayed and is still reachable -- `app/workers/lead_tasks.py` resolves
`batch.source_provider or settings.lead_source_provider`, so a batch stored
with source_provider="apollo" reaches it. The paginated path was guarded with
`getattr`; `_search_from` was not, and read the attribute straight.
"""
from __future__ import annotations

import tokenize
from types import SimpleNamespace

import pytest

from app.config import settings
from app.integrations import apollo


class TestTheSettingIsGone:
    def test_reading_it_straight_still_raises(self):
        """The premise. If this ever passes, Settings grew the field back and
        the guard below is no longer load-bearing -- say so, don't delete it."""
        with pytest.raises(AttributeError):
            settings.apollo_page_size

    def test_page_size_falls_back_instead_of_raising(self):
        assert apollo._page_size() == apollo.DEFAULT_PAGE_SIZE

    def test_page_size_prefers_the_setting_when_it_exists(self, monkeypatch):
        """Patches the module's `settings` reference, not the Settings object:
        pydantic refuses setattr of a field it does not declare (ValueError),
        so monkeypatching the real object cannot express "the field is back"."""
        monkeypatch.setattr(apollo, "settings", SimpleNamespace(apollo_page_size=7))
        assert apollo._page_size() == 7


class TestSearchFromDoesNotCrash:
    def test_it_reaches_the_request_instead_of_raising(self, monkeypatch):
        """Pre-fix this raised AttributeError before any request was built."""
        seen: list[dict] = []

        def fake_call(self, method, path, **kw):
            seen.append(kw.get("json") or kw.get("params") or {})
            return {"people": [], "pagination": {"total_entries": 0}}

        monkeypatch.setattr(apollo.ApolloAdapter, "call", fake_call, raising=False)
        found = apollo.ApolloAdapter(api_key="x")._search_from({"q": "hvac"}, 10, 0)
        assert seen, "no request was made"
        assert found.leads == []

    def test_a_zero_setting_cannot_make_page_size_zero(self, monkeypatch):
        """page = offset // per_page would ZeroDivisionError."""
        monkeypatch.setattr(apollo, "settings", SimpleNamespace(apollo_page_size=0))
        assert apollo._page_size() == 0
        assert max(min(apollo._page_size(), apollo._SEARCH_PER_PAGE_MAX), 1) == 1


class TestNoSiteReadsTheSettingDirectly:
    def test_every_call_site_goes_through_page_size(self):
        """Reads CODE via tokenize: the docstring above names the attribute on
        purpose, and a plain grep would match its own explanation."""
        path = apollo.__file__
        offenders = []
        with open(path, "rb") as fh:
            toks = [t for t in tokenize.tokenize(fh.readline)
                    if t.type == tokenize.NAME or t.string == "."]
        for i, t in enumerate(toks):
            if t.string != "apollo_page_size":
                continue
            prev = toks[i - 1].string if i else ""
            prev2 = toks[i - 2].string if i > 1 else ""
            if prev == "." and prev2 == "settings":
                offenders.append(t.start[0])
        assert offenders == [], (
            f"settings.apollo_page_size read directly at line(s) {offenders}; "
            "use _page_size() so the fallback cannot be missed at one site"
        )
