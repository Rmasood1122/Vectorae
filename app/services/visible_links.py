"""Which links of an HTML email a reader can actually see and press.

For the unsubscribe check (unsubscribe_gate): the law asks for a link the
recipient can find, so one that is styled away, cut off, or written in the colour
of its background is not one. Only what is written on the elements themselves is
read -- inline styles and the old attributes, which is what mail apps produce.
Rules in a <style> block are not evaluated.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace
from html.parser import HTMLParser

_VOID = frozenset("area base br col embed hr img input link meta source track wbr".split())
_NEVER_SHOWN = frozenset({"style", "script", "template", "title"})
#: End tags people leave out: opening one of the values closes the open key.
_CLOSED_BY = {
    "p": frozenset("p div ul ol table blockquote h1 h2 h3 h4 h5 h6 hr pre section".split()),
    "li": frozenset({"li"}), "td": frozenset({"td", "th", "tr"}),
    "th": frozenset({"td", "th", "tr"}), "tr": frozenset({"tr"}), "a": frozenset({"a"}),
}
#: Characters that take no room, or only leave a gap.
_BLANK = re.compile(r"[\s\u00a0\u00ad\u034f\u061c\u115f\u180e\u200b-\u200f\u2028-\u202f"
                    r"\u2060-\u2064\u3164\ufeff]+")
_NUMBER = re.compile(r"\s*(-?\d*\.?\d+)\s*(px|pt|em|rem|%|in|cm|mm|vh|vw)?")
_HEX = re.compile(r"#([0-9a-f]{3,8})\b")
_RGB = re.compile(r"rgba?\(([^)]*)\)")
#: At or beyond these, in about pixels, text cannot be read.
_TINY_FONT = 2.0
_FAR_AWAY = -100.0


def _length(value: str | None) -> float | None:
    """The number, in about pixels. None when it is not a plain length."""
    found = _NUMBER.match(value or "")
    if not found:
        return None
    return float(found.group(1)) * {"em": 16, "rem": 16, "in": 96, "cm": 38, "mm": 4,
                                    "%": 0.16, "vh": 8, "vw": 8}.get(found.group(2) or "", 1)


def _colour(value: str) -> str | None:
    """One spelling per colour, "none" for see-through, None when unknown."""
    value = value.strip().lower()
    named = {"white": "ffffff", "black": "000000", "transparent": "none"}
    for name, code in named.items():
        if re.search(rf"\b{name}\b", value):
            return code
    if (rgb := _RGB.search(value)):
        numbers = [_length(n) for n in re.split(r"[\s,/]+", rgb.group(1).strip()) if n]
        if len(numbers) < 3 or None in numbers:
            return None
        if len(numbers) > 3 and numbers[3] == 0:
            return "none"
        return "".join(f"{min(max(int(n), 0), 255):02x}" for n in numbers[:3])
    if (found := _HEX.search(value)):
        digits = found.group(1)
        if len(digits) in (3, 4):
            digits = "".join(d * 2 for d in digits)
        if len(digits) == 8 and digits.endswith("00"):
            return "none"
        return digits[:6] if len(digits) in (6, 8) else None
    return None


def _style(attrs: dict[str, str | None]) -> dict[str, str]:
    found = {}
    for part in (attrs.get("style") or "").split(";"):
        name, colon, value = part.partition(":")
        if colon:
            found[name.strip().lower()] = value.lower().replace("!important", "").strip()
    return found


@dataclass(frozen=True)
class _Box:
    """What an element passes on to everything inside it."""

    tag: str = ""
    href: str | None = None
    gone: bool = False              # nothing inside can undo it
    invisible: bool = False         # visibility, which a child may set again
    tiny: bool = False              # font size, which a child may set again
    colour: str | None = None
    background: str | None = "ffffff"

    @property
    def shown(self) -> bool:
        return not (self.gone or self.invisible or self.tiny or self.colour == "none"
                    or (self.colour is not None and self.colour == self.background))


def _inside(outer: _Box, tag: str, attrs: dict[str, str | None]) -> _Box:
    style = _style(attrs)
    clipped = style.get("overflow", "").startswith(("hidden", "clip"))
    away = style.get("position") in ("absolute", "fixed")
    opacity = _length(style.get("opacity"))
    gone = (
        outer.gone or tag in _NEVER_SHOWN or "hidden" in attrs
        or style.get("display") == "none" or style.get("mso-hide") == "all"
        or (opacity is not None and opacity < 0.1)
        or any(clipped and _length(style.get(side)) == 0
               for side in ("max-height", "height", "max-width", "width"))
        or (_length(style.get("text-indent")) or 0) <= _FAR_AWAY
        or any(away and (_length(style.get(side)) or 0) <= _FAR_AWAY
               for side in ("left", "top", "right", "bottom"))
        or (away and "clip" in style and "rect" in style["clip"]))
    invisible = (style["visibility"] in ("hidden", "collapse") if "visibility" in style
                 else outer.invisible)
    size = _length(style.get("font-size"))
    if size is not None and style["font-size"].rstrip().endswith(("em", "%")) and outer.tiny \
            and not style["font-size"].rstrip().endswith("rem"):
        size = 0.0                  # a share of a size that is nothing
    colour = style.get("color") or (attrs.get("color") if tag == "font" else None)
    background = (style.get("background-color") or style.get("background")
                  or attrs.get("bgcolor"))
    if background is None:
        behind = outer.background
    else:
        behind = _colour(background)
        behind = outer.background if behind == "none" else behind
    return replace(
        outer, tag=tag, gone=gone, invisible=invisible,
        tiny=outer.tiny if size is None else size < _TINY_FONT,
        colour=_colour(colour) if colour else outer.colour, background=behind,
        href=((attrs.get("href") or "").strip() or None) if tag == "a" else outer.href)


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: set[str] = set()
        self._open: list[_Box] = [_Box()]
        self._count: Counter[str] = Counter()   # open tags, so a stray end tag costs nothing

    def handle_starttag(self, tag, attrs):
        while tag in _CLOSED_BY.get(self._open[-1].tag, ()):
            self.handle_endtag(self._open[-1].tag)
        if tag == "a" and self._open[-1].href:
            self.handle_endtag("a")             # links do not nest
        box = _inside(self._open[-1], tag, dict(attrs))
        if tag == "body":
            # What it says is about the whole page, wherever the tag stands.
            self._open, self._count = [replace(box, tag="")], Counter()
        elif tag not in _VOID:
            self._open.append(box)
            self._count[tag] += 1

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)        # "<div/>" opens a div in HTML

    def handle_endtag(self, tag):
        if not self._count[tag]:
            return
        while True:
            closed = self._open.pop().tag
            self._count[closed] -= 1
            if closed == tag:
                return

    def handle_data(self, data):
        box = self._open[-1]
        if box.href and box.shown and _BLANK.sub("", data):
            self.links.add(box.href)


def visible_links(markup: str) -> set[str]:
    """href of every link with text a reader can see."""
    reader = _Reader()
    reader.feed(markup)
    reader.close()
    return reader.links
