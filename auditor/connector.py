"""Reading Vectorae through its read-only connector.

No credential lives here. ``caller`` is a function the operator supplies
that performs one connector read and returns its JSON; this class only
decides WHICH reads may be attempted, and every one still goes through the
allowlist in ``auditor.readonly``.

A missing caller raises. No caller means no credential means no read, and a
collector that answered ``{}`` instead would be the worst failure in the
package: an empty answer reads as "nothing is wrong".
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from auditor.collect import Collector, CollectionFailed


@dataclass
class ConnectorCollector(Collector):
    """The live read surface. Holds no token."""

    caller: Callable[..., dict] | None = None

    def _fetch(self, tool: str, **kwargs: Any) -> dict:
        if self.caller is None:
            raise CollectionFailed(
                f"{tool} would have been read; no caller is attached, so "
                f"nothing was read -- which is NOT the same as nothing being "
                f"wrong")
        answer = self.caller(tool, **kwargs)
        if answer is None:
            raise CollectionFailed(f"{tool} answered nothing")
        return answer
