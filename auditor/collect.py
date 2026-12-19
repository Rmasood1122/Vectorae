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


class FixtureCollector(Collector):
    """Offline, for the suite: canned answers, same guard, same failures.

    A fixture may be keyed by the tool alone, or by the tool and its
    arguments -- ``"list_messages:status=sent"``. Without that, one page
    answered every status and a domain's own status filters went untested,
    which is how the first version of the reply-silence check could not be
    exercised at all.

    NOT a dataclass, deliberately. ``Collector`` declares ``calls`` first,
    so a generated ``__init__`` would bind the first positional argument --
    the fixture world -- to the call log, leaving ``data`` empty: every
    read then fails as "no fixture for ...", which reads like a missing
    fixture and not like a mis-built collector. The same shape already bit
    ``SqlStore``; one explicit ``__init__`` ends it for both spellings.
    """

    def __init__(self, data: dict[str, dict] | None = None,
                 *, calls: list[str] | None = None) -> None:
        self.data = dict(data or {})
        self.calls = list(calls or [])

    @staticmethod
    def key(tool: str, **kwargs: Any) -> str:
        if not kwargs:
            return tool
        args = "&".join(f"{k}={v}" for k, v in sorted(kwargs.items()))
        return f"{tool}:{args}"

    def _fetch(self, tool: str, **kwargs: Any) -> dict:
        for candidate in (self.key(tool, **kwargs), tool):
            if candidate in self.data:
                return self.data[candidate]
        raise CollectionFailed(
            f"no fixture for {self.key(tool, **kwargs)} (or bare {tool})")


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
