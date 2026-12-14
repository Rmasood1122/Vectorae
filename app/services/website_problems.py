"""Problems on a lead's website, read from a page that was ALREADY fetched,
and whether each one is solved yet.

Spec: docs/features/run-pipeline-v2-website-problems.md. Phase P5 of
docs/program/run-pipeline-v2/STEPS.yaml. OFF by default (`ENABLED_SETTING`)
and called by nothing this round.

THE LEGAL LINE. This module makes NO request of any kind. It reads what a
plain home-page GET already returned -- the record `lead_website` stored under
`enrichment_json["website"]`, or markup a caller hands it -- and nothing else.
It tries no path, form, login, port or parameter and runs nothing against a
site: probing a site is unauthorised access (UK Computer Misuse Act 1990 s.1
and its equivalents). `tests/test_website_problems.py` fails if this file
imports an HTTP client, a socket, `safe_fetch` or `plumbing`.

THREE ANSWERS, NOT TWO. Every check answers `found`, `not_found` or
`cannot_tell`, with the observation it rests on. `cannot_tell` is the honest
answer whenever the page data does not carry what the check needs, and it is
INERT: it never records a problem and never marks one fixed. A page that was
not read (blocked by robots.txt, a failed fetch, a login page) makes every
check `cannot_tell`, so a site that went down does not read as "fixed".

WHAT A FINDING MAY BE USED FOR. A row written here is a dated observation, not
a researched fact about the prospect. Copy generation may NOT assert one as
something we researched without the research-claim guard
(`generated_copy_guard.check_research`, MEMORY M-86); no prompt reads these
rows and none is touched here. No word the site wrote is copied into a
finding: an observation is our own fixed wording plus numbers.

NO MODEL CALL. Every check is deterministic. If a model pass is added later
(STEPS.yaml P5.3), page text must reach it only through `prompt_safety`
(R-L5) -- the reader's own `prompt_context` already wraps it.

NOTHING HERE DECIDES A SEND. No freshness threshold, no send rule (R-C1).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import Lead, LeadEvidence, Product, Strategy
from app.services import lead_evidence

logger = get_logger("services.website_problems")

#: The switch. NOT yet in `system_settings.DEFAULTS` (a shared file, WIRING in
#: the spec), so `enabled()` reads it defensively and answers False.
ENABLED_SETTING = "website_problems_enabled"

# The stored record's shape, as the website reader module writes it. Not
# imported: that module imports `safe_fetch`, and this one must have no path
# to the network at all. The test asserts these equal the reader's own.
RECORD_KEY = "website"
RECORD_OK = "ok"
EXCERPT_CAP = 3000

FOUND = "found"
NOT_FOUND = "not_found"
CANNOT_TELL = "cannot_tell"

# Per-lead status.
UNSOLVED = "unsolved"        # at least one problem is live
SOLVED = "solved"            # problems were recorded and every one is fixed
NONE_FOUND = "none_found"    # the site was read and no check found anything
NOT_READ = "not_read"        # no successful reading to judge from

# `lead_evidence.source` is String(60) and the row's identity is
# (lead, kind, source, observed_at). Two problems from ONE reading share the
# other three, so the check is carried in `source`: prefix (16) + a check kind
# (<= 40) = 56 at most. Counted by the test (M-100).
SOURCE_PREFIX = lead_evidence.SOURCE_WEBSITE + ":"
KIND_MAX_CHARS = 40
SOURCE_MAX_CHARS = 60

#: Where a re-sighting is kept on the row. The freshness reader (P7) reads
#: the same key under the same constant name; the cross-module test asserts
#: the two are equal. A literal, so this module imports no reader of its rows.
LAST_SEEN_KEY = "last_seen_at"

STALE_COPYRIGHT_YEARS = 2     # a notice this many years behind `now` is stale
NEARLY_EMPTY_CHARS = 200      # visible text shorter than this is "nearly empty"
PLACEHOLDER_MAX_CHARS = 600   # soft placeholder wording counts only on a short page


@dataclass(frozen=True)
class Page:
    """What a check may read. `read_ok` False means nothing below is evidence.

    The last three are None when read from today's stored record, which keeps
    no final URL, no markup and no form: the checks that need them answer
    `cannot_tell` rather than guess."""
    read_ok: bool
    status: str = ""
    title: str = ""
    description: str = ""
    text: str = ""
    text_truncated: bool = False
    tel_links: tuple[str, ...] = ()
    business_phone: str = ""
    final_scheme: str | None = None
    has_viewport: bool | None = None
    has_form: bool | None = None


@dataclass(frozen=True)
class Finding:
    kind: str
    outcome: str
    observation: str            # our own words and numbers; never page text
    reads: tuple[str, ...]      # the page fields the answer rests on


def _text(value) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def page_from_record(record) -> Page:
    """A `Page` from the stored website record. Anything that is not a
    successful reading yields `read_ok=False`."""
    if not isinstance(record, dict) or record.get("status") != RECORD_OK:
        status = record.get("status") if isinstance(record, dict) else ""
        return Page(read_ok=False, status=status if isinstance(status, str) else "")
    raw = record.get("text_excerpt")
    raw = raw if isinstance(raw, str) else ""
    text = _text(raw)
    business = record.get("local_business")
    business = business if isinstance(business, dict) else {}
    tel = record.get("tel_links")
    scheme = record.get("final_scheme")
    viewport, form = record.get("has_viewport"), record.get("has_form")
    return Page(
        read_ok=True, status=RECORD_OK,
        title=_text(record.get("title")), description=_text(record.get("description")),
        text=text,
        # Judged on the string AS STORED: the reader cuts at the cap, and a cut
        # that lands on a space would read one short once whitespace is folded.
        text_truncated=len(raw) >= EXCERPT_CAP,
        tel_links=tuple(t for t in tel if isinstance(t, str)) if isinstance(tel, list) else (),
        business_phone=_text(business.get("telephone")),
        # Keys a LATER reader version may store (WIRING). Today's reader
        # (READER_VERSION 1) writes none of them, so all three are None.
        final_scheme=scheme.lower() if isinstance(scheme, str) and scheme else None,
        has_viewport=viewport if isinstance(viewport, bool) else None,
        has_form=form if isinstance(form, bool) else None,
    )


class _Markup(HTMLParser):
    _SKIP = frozenset({"script", "style", "noscript", "template", "svg"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.description = ""
        self.viewport = False
        self.form = False
        self.tel: list[str] = []
        self.parts: list[str] = []
        self._in_title = False
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        values = {(k or "").lower(): (v or "") for k, v in attrs}
        if tag in self._SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            name = values.get("name", "").strip().lower()
            if name == "viewport" and values.get("content", "").strip():
                self.viewport = True
            elif name == "description" and not self.description:
                self.description = values.get("content", "")
        elif tag == "form":
            self.form = True
        elif tag == "a" and values.get("href", "").strip().lower().startswith("tel:"):
            self.tel.append(values["href"].strip()[4:])

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag.lower() in self._SKIP:
            self._skip = max(0, self._skip - 1)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def page_from_html(html: str, *, final_url: str | None = None) -> Page:
    """A `Page` from markup a caller ALREADY holds from a plain home-page GET.
    `final_url` is the address that GET ended on; only its scheme is read.
    Nothing is requested here."""
    parser = _Markup()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:  # noqa: BLE001 -- malformed markup degrades to what was parsed
        pass
    scheme = None
    if isinstance(final_url, str) and "://" in final_url:
        scheme = final_url.split("://", 1)[0].strip().lower() or None
    return Page(
        read_ok=True, status=RECORD_OK, title=_text(parser.title),
        description=_text(parser.description), text=_text(" ".join(parser.parts)),
        text_truncated=False, tel_links=tuple(parser.tel), final_scheme=scheme,
        has_viewport=parser.viewport, has_form=parser.form,
    )


# --------------------------------------------------------------------------
# The checks. Each is pure: (page, now) -> (outcome, observation, reads).
# --------------------------------------------------------------------------

_PHONE_RUN = re.compile(r"\+?\(?\d[\d\s().\-/]{5,}\d")
_COPYRIGHT = re.compile(
    r"(?:©|\(c\)|\bcopyright\b)[^0-9]{0,20}((?:19|20)\d{2})"
    r"(?:\s*[-–—]\s*((?:19|20)\d{2}))?", re.IGNORECASE)
# Wording a registrar or a host puts on a domain nobody has built on.
_PARKED = re.compile(
    r"\b(?:domain (?:name )?is for sale|buy this domain|this domain (?:is|has been) parked|"
    r"domain parking|parked free|this domain may be for sale)\b", re.IGNORECASE)
# Wording an ordinary business also uses ("new showroom coming soon"), so it
# counts only on a page too short to be a real one.
_PLACEHOLDER = re.compile(
    r"\b(?:coming soon|under construction|future home of|website launching|"
    r"default web page|site is being built)\b", re.IGNORECASE)
_CTA = re.compile(
    r"\b(?:book (?:now|online|a|an|your)|schedule (?:a|an|your|now|online|service)|"
    r"(?:request|get|free) (?:a |an |your )?(?:free )?(?:quote|estimate|consultation)|"
    r"appointment|call (?:us|now|today)|contact us|get in touch|request service)\b",
    re.IGNORECASE)

_Result = tuple[str, str, tuple[str, ...]]


def _no_https(page: Page, now: datetime) -> _Result:
    reads = ("final_scheme",)
    if page.final_scheme is None:
        return CANNOT_TELL, "the address the page was served from was not kept", reads
    if page.final_scheme == "https":
        return NOT_FOUND, "the page was served over https", reads
    if page.final_scheme == "http":
        return FOUND, "the page was served over plain http", reads
    return CANNOT_TELL, "the page's address is neither http nor https", reads


def _no_mobile_viewport(page: Page, now: datetime) -> _Result:
    reads = ("has_viewport",)
    if page.has_viewport is None:
        return CANNOT_TELL, "the page's markup was not kept", reads
    if page.has_viewport:
        return NOT_FOUND, "the page declares a viewport for small screens", reads
    return FOUND, "the page declares no viewport for small screens", reads


def _no_page_title(page: Page, now: datetime) -> _Result:
    if page.title:
        return NOT_FOUND, f"the home page has a title of {len(page.title)} characters", ("title",)
    return FOUND, "the home page has no title", ("title",)


def _no_meta_description(page: Page, now: datetime) -> _Result:
    reads = ("description",)
    if page.description:
        return NOT_FOUND, (f"the home page has a meta description of "
                           f"{len(page.description)} characters"), reads
    return FOUND, "the home page has no meta description", reads


def _no_phone_shown(page: Page, now: datetime) -> _Result:
    reads = ("tel_links", "local_business.telephone", "text_excerpt")
    if page.tel_links:
        return NOT_FOUND, f"{len(page.tel_links)} phone link(s) on the pages read", reads
    if page.business_phone:
        return NOT_FOUND, "a phone number in the page's business details", reads
    if _PHONE_RUN.search(page.text):
        return NOT_FOUND, "a phone number in the page text", reads
    if page.text_truncated:
        return CANNOT_TELL, (f"no phone number in the first {EXCERPT_CAP} characters kept; "
                             "the rest of the page was not kept"), reads
    return FOUND, "no phone link and no phone number in the pages read", reads


def _stale_copyright_year(page: Page, now: datetime) -> _Result:
    reads = ("text_excerpt",)
    years = [int(y) for match in _COPYRIGHT.finditer(page.text)
             for y in match.groups() if y]
    if not years:
        return CANNOT_TELL, "no copyright notice with a year in the text kept", reads
    year = max(years)
    if year > now.year + 1:
        return CANNOT_TELL, f"the copyright notice names {year}, which is in the future", reads
    behind = now.year - year
    if behind >= STALE_COPYRIGHT_YEARS:
        return FOUND, (f"the copyright notice names {year}, "
                       f"{behind} years before {now.year}"), reads
    return NOT_FOUND, f"the copyright notice names {year}", reads


def _page_nearly_empty(page: Page, now: datetime) -> _Result:
    reads = ("text_excerpt",)
    size = len(page.text)
    if size < NEARLY_EMPTY_CHARS:
        # A site drawn entirely by script reads the same way to a plain GET.
        return FOUND, (f"{size} characters of visible text in a plain read "
                       f"(under {NEARLY_EMPTY_CHARS})"), reads
    return NOT_FOUND, f"at least {min(size, EXCERPT_CAP)} characters of visible text", reads


def _parked_or_placeholder(page: Page, now: datetime) -> _Result:
    reads = ("text_excerpt",)
    if _PARKED.search(page.text):
        return FOUND, "the page carries a registrar's for-sale or parking notice", reads
    if _PLACEHOLDER.search(page.text):
        if len(page.text) < PLACEHOLDER_MAX_CHARS:
            return FOUND, (f"placeholder wording on a page of {len(page.text)} "
                           "characters"), reads
        return NOT_FOUND, "placeholder wording, but on a page with ordinary content", reads
    return NOT_FOUND, "no parking or placeholder wording in the text kept", reads


def _no_booking_or_quote_cta(page: Page, now: datetime) -> _Result:
    reads = ("text_excerpt",)
    if _CTA.search(page.text):
        return NOT_FOUND, "the text asks the visitor to book, call or request a quote", reads
    if page.text_truncated:
        return CANNOT_TELL, (f"no such wording in the first {EXCERPT_CAP} characters kept; "
                             "the rest of the page was not kept"), reads
    return FOUND, "no wording asking the visitor to book, call or request a quote", reads


#: The CLOSED list. A kind is stored in `lead_evidence.source`, so renaming
#: one orphans its rows: add, never rename.
CHECKS: tuple[tuple[str, Callable[[Page, datetime], _Result]], ...] = (
    ("no_https", _no_https),
    ("no_mobile_viewport", _no_mobile_viewport),
    ("no_page_title", _no_page_title),
    ("no_meta_description", _no_meta_description),
    ("no_phone_shown", _no_phone_shown),
    ("stale_copyright_year", _stale_copyright_year),
    ("page_nearly_empty", _page_nearly_empty),
    ("parked_or_placeholder", _parked_or_placeholder),
    ("no_booking_or_quote_cta", _no_booking_or_quote_cta),
)
KINDS: tuple[str, ...] = tuple(kind for kind, _ in CHECKS)


def detect(page: Page, *, now: datetime) -> list[Finding]:
    """One finding per check, in `CHECKS` order. `now` is injected; no clock
    is read. A page that was not read answers `cannot_tell` for every check."""
    if not page.read_ok:
        note = "the website was not read"
        return [Finding(kind, CANNOT_TELL, note, ("status",)) for kind in KINDS]
    findings = []
    for kind, check in CHECKS:
        outcome, observation, reads = check(page, now)
        findings.append(Finding(kind, outcome, observation, reads))
    return findings


# --------------------------------------------------------------------------
# Evidence rows
# --------------------------------------------------------------------------

class NotOwned(LookupError):
    """The lead is not this account's (or does not exist). Nothing was read
    or written; a route turns this into a 404 (R-C4)."""


def source_for(kind: str) -> str:
    return SOURCE_PREFIX + kind


def _utc(moment: datetime) -> datetime:
    # SQLite gives a stored UTC timestamp back naive.
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment


def _owned_lead_id(db: Session, lead_id: uuid.UUID, owner_user_id: uuid.UUID) -> uuid.UUID:
    found = db.execute(
        select(Lead.id).join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Lead.id == lead_id, Product.user_id == owner_user_id)).scalar_one_or_none()
    if found is None:
        raise NotOwned("lead not found")
    return found


def _rows(db: Session, lead_id: uuid.UUID, owner_user_id: uuid.UUID) -> list[LeadEvidence]:
    """This module's rows for one lead, oldest first. The owner filter is IN
    the query, so another account's rows are never read (R-C4)."""
    return list(db.execute(
        select(LeadEvidence).join(Lead, Lead.id == LeadEvidence.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(LeadEvidence.lead_id == lead_id, Product.user_id == owner_user_id,
               LeadEvidence.kind == lead_evidence.WEBSITE_PROBLEM,
               LeadEvidence.source.like(SOURCE_PREFIX + "%"))
        .order_by(LeadEvidence.observed_at)).scalars().all())


def reconcile(db: Session, lead: Lead, findings: list[Finding], *, observed_at: datetime,
              owner_user_id: uuid.UUID, pipeline_run_id: uuid.UUID | None = None,
              commit: bool = True) -> dict:
    """Bring the lead's evidence rows in line with one reading of its site.

    found       -> a new row dated `observed_at`, or, when the problem is
                   already live, that SAME row refreshed: its first-sighting
                   date is kept, and `detail["last_seen_at"]` becomes this
                   reading's date. That key is what the freshness reader
                   (P7) ages an unsolved problem from, so a problem seen again
                   today is a live one however long ago it was first seen
                   (`LAST_SEEN_KEY`; the two modules are tested together in
                   tests/test_run_pipeline_v2_cross_module.py).
    not_found   -> every live row of that kind from an EARLIER reading is
                   marked fixed at `observed_at`.
    cannot_tell -> nothing. It never records and never fixes.

    A problem that comes back after being fixed is a NEW row; the fixed one
    keeps both of its dates. Raises `NotOwned` before any write."""
    _owned_lead_id(db, lead.id, owner_user_id)
    observed_at = _utc(observed_at)
    live: dict[str, list[LeadEvidence]] = {}
    for row in _rows(db, lead.id, owner_user_id):
        if row.fixed_at is None:
            live.setdefault(row.source[len(SOURCE_PREFIX):], []).append(row)

    counts = {"new": 0, "still_open": 0, "fixed": 0, "cannot_tell": 0, "stale_ignored": 0}
    for finding in findings:
        if finding.kind not in KINDS:
            raise ValueError(f"unknown website problem: {finding.kind!r}")
        open_rows = live.get(finding.kind, [])
        if finding.outcome == CANNOT_TELL:
            counts["cannot_tell"] += 1
        elif finding.outcome == FOUND:
            first = open_rows[0] if open_rows else None
            if first is not None and _utc(first.observed_at) > observed_at:
                counts["stale_ignored"] += 1      # a reading older than the row
                continue
            detail = {"problem": finding.kind, "reads": list(finding.reads),
                      LAST_SEEN_KEY: observed_at.isoformat()}
            row = lead_evidence.record(
                db, lead, kind=lead_evidence.WEBSITE_PROBLEM,
                source=source_for(finding.kind),
                observed_at=first.observed_at if first is not None else observed_at,
                summary=finding.observation, detail=detail,
                pipeline_run_id=pipeline_run_id, commit=False)
            if row.fixed_at is not None:
                counts["stale_ignored"] += 1      # a replay of a reading since fixed
            else:
                counts["still_open" if first is not None else "new"] += 1
        elif finding.outcome == NOT_FOUND:
            for row in open_rows:
                # Only a LATER reading can show a problem gone.
                if _utc(row.observed_at) < observed_at:
                    lead_evidence.mark_fixed(db, row, now=observed_at, commit=False)
                    counts["fixed"] += 1
                else:
                    counts["stale_ignored"] += 1
        else:
            raise ValueError(f"unknown outcome: {finding.outcome!r}")
    if commit:
        db.commit()
    else:
        db.flush()
    # Counts only: no lead id, no observation text (R-S5, GAP-SEC-01).
    logger.info("website_problems_reconciled", **counts)
    return counts


def _reading_time(record) -> datetime | None:
    stamp = record.get("fetched_at") if isinstance(record, dict) else None
    if not isinstance(stamp, str):
        return None
    try:
        return _utc(datetime.fromisoformat(stamp))
    except ValueError:
        return None


def check_lead(db: Session, lead: Lead, *, now: datetime, owner_user_id: uuid.UUID,
               pipeline_run_id: uuid.UUID | None = None, commit: bool = True) -> dict:
    """Detect over the lead's STORED website record and reconcile. The
    observation is dated by the record's own `fetched_at` -- when the page was
    read -- not by `now`. A record that is not a successful reading, or has no
    readable date, changes nothing."""
    _owned_lead_id(db, lead.id, owner_user_id)
    record = (lead.enrichment_json or {}).get(RECORD_KEY)
    page = page_from_record(record)
    read_at = _reading_time(record)
    if not page.read_ok or read_at is None:
        return {"new": 0, "still_open": 0, "fixed": 0, "cannot_tell": len(KINDS),
                "stale_ignored": 0, "skipped": NOT_READ}
    return reconcile(db, lead, detect(page, now=now), observed_at=read_at,
                     owner_user_id=owner_user_id, pipeline_run_id=pipeline_run_id,
                     commit=commit)


def status_for_lead(db: Session, lead_id: uuid.UUID, *, owner_user_id: uuid.UUID,
                    now: datetime) -> str:
    """`unsolved`, `solved`, `none_found` or `not_read` for one owned lead.

    Rows decide first. With no row at all the stored record is judged as it
    stands, so a lead never checked (the flag is off) does not read as
    `none_found` while its page shows a problem."""
    _owned_lead_id(db, lead_id, owner_user_id)
    rows = _rows(db, lead_id, owner_user_id)
    if any(row.fixed_at is None for row in rows):
        return UNSOLVED
    if rows:
        return SOLVED
    lead = db.get(Lead, lead_id)
    page = page_from_record((lead.enrichment_json or {}).get(RECORD_KEY))
    if not page.read_ok:
        return NOT_READ
    if any(f.outcome == FOUND for f in detect(page, now=now)):
        return UNSOLVED
    return NONE_FOUND


def enabled(db: Session) -> bool:
    """The flag, read defensively: an unknown key, a wrong type or any failure
    to read is OFF."""
    from app.services import system_settings

    try:
        value = system_settings.get(db, ENABLED_SETTING)
    except Exception:  # noqa: BLE001 -- KeyError until the default is added
        return False
    return value is True
