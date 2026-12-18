"""Reading Vectorae, and the blind boundary between the domain agents.

Each domain declares the reads it needs and gets a view that refuses
everything else. That is enforcement, not documentation: a domain that can
read everything is one domain wearing seven hats, and the first defect it
reports from outside its boundary is the one nobody can trace back to a
check.

Two properties that are easy to get wrong and expensive to miss:

* an absent answer must never read as "nothing is wrong" -- a failed read
  raises, so the sweep records the check as errored and closes nothing;
* a paginated list with an unstated limit is not safe to sum, count or
  treat as a total (M-97).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from auditor.readonly import guard


class OutOfBoundary(Exception):
    """A domain agent reached for data another domain owns."""


class CollectionFailed(Exception):
    """A read did not answer. NOT the same as "it answered nothing"."""


class PartialPage(Exception):
    """A page that is not the whole list, handed somewhere a total was meant."""


def whole(page: dict) -> list[dict]:
    """The items of a page, only if the page IS the list.

    M-97: the Pipeline page called its list endpoint with no params, got the
    default 50, and treated it as the whole thing -- so three screens
    reported the same account's counts differently and nothing signalled
    that any of them was incomplete.
    """
    items = page.get("items")
    if items is None:
        raise PartialPage("no items in page")
    if page.get("has_more"):
        raise PartialPage(
            f"page reports has_more with {len(items)} of {page.get('total')} "
            f"items; follow the pages before counting")
    total = page.get("total")
    if total is not None and total != len(items) + int(page.get("offset") or 0):
        raise PartialPage(
            f"page carries {len(items)} items at offset {page.get('offset')} "
            f"but reports total {total}")
    return list(items)


@dataclass
class Collector:
    """Base: every call goes through the read-only guard."""

    calls: list[str] = field(default_factory=list)

    def call(self, tool: str, **kwargs: Any) -> dict:
        guard(tool)
        self.calls.append(tool)
        return self._fetch(tool, **kwargs)

    def _fetch(self, tool: str, **kwargs: Any) -> dict:   # pragma: no cover
        raise NotImplementedError


@dataclass
class FixtureCollector(Collector):
    """Offline, for the suite: canned answers, same guard, same failures."""

    data: dict[str, dict] = field(default_factory=dict)

    def _fetch(self, tool: str, **kwargs: Any) -> dict:
        if tool not in self.data:
            raise CollectionFailed(f"no fixture for {tool}")
        return self.data[tool]


@dataclass
class View:
    """One domain's slice. Keeps its own call log, so one agent cannot see
    what another asked."""

    source: Collector
    reads: frozenset[str]
    calls: list[str] = field(default_factory=list)

    def call(self, tool: str, **kwargs: Any) -> dict:
        if tool not in self.reads:
            raise OutOfBoundary(
                f"{tool} is outside this domain's boundary; it reads "
                f"{', '.join(sorted(self.reads))}")
        self.calls.append(tool)
        return self.source.call(tool, **kwargs)


def view_for(source: Collector, *, reads: frozenset[str]) -> View:
    """A domain's view. Declaring a tool does not widen the read-only
    boundary -- every declared name is guarded here, at build time, as well
    as on each call."""
    for tool in reads:
        guard(tool)
    return View(source=source, reads=reads)
