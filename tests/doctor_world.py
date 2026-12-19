"""Worlds for the Doctor's and the Fixer's tests.

Not a test module. Shared because `tests/test_fixer.py` and
`tests/test_fixer_loop.py` both need it, and a second copy would drift.

CHANGED REQUIREMENT (was: a plan is built from the `context` the caller
passes): a plan is now built from a FRESH read. The old tests handed the
BROKEN state to the plan through `context` and the FIXED state to the
verifier through the collector -- two states that cannot both be true of
one account at one moment, and which only worked while the plan read the
stale copy. These worlds model what really happens instead: the write is
what moves the world, or the read fails after it.
"""
from __future__ import annotations

from typing import Any

from auditor import collect as c
from fixer import hands as hd


class Healing(c.FixtureCollector):
    """Answers `before` until a write lands, then answers `after`.

    This is what makes a verifier's pass mean something: the change is what
    caused it. A collector fixed at `after` would pass the verification
    without the write ever mattering.
    """

    def __init__(self, before: dict, after: dict) -> None:
        super().__init__(before)
        self._after = dict(after)
        self.healed = False

    def heal(self) -> None:
        self.healed = True

    def _fetch(self, tool: str, **kwargs: Any) -> dict:
        if self.healed:
            for candidate in (self.key(tool, **kwargs), tool):
                if candidate in self._after:
                    return self._after[candidate]
        return super()._fetch(tool, **kwargs)


class Breaking(c.FixtureCollector):
    """Answers normally until a write lands, then every read fails.

    The honest model of "the change went through and then we could not look":
    the plan's read succeeded, the write succeeded, and the verification
    cannot be run. Reversing there can undo something that did work, so the
    outcome must be UNVERIFIABLE and the change must stand.
    """

    def __init__(self, before: dict) -> None:
        super().__init__(before)
        self.broken = False

    def heal(self) -> None:            # same hook the hands call
        self.broken = True

    def _fetch(self, tool: str, **kwargs: Any) -> dict:
        if self.broken:
            raise c.CollectionFailed(f"{tool} could not be read")
        return super()._fetch(tool, **kwargs)


class MovingHands(hd.RecordingHands):
    """Records the write AND moves the world, so the re-read sees it."""

    world: Any = None

    def _do(self, tool: str, **kwargs: Any) -> dict:
        out = super()._do(tool, **kwargs)
        if self.world is not None:
            self.world.heal()
        return out


def healing(before: dict, after: dict) -> tuple[Healing, MovingHands]:
    world = Healing(before, after)
    hands = MovingHands()
    hands.world = world
    return world, hands


def breaking(before: dict) -> tuple[Breaking, MovingHands]:
    world = Breaking(before)
    hands = MovingHands()
    hands.world = world
    return world, hands
