"""Read a lead's OWN public website once and keep plain facts on the lead.

Spec: docs/features/lead-website-reader.md. OFF by default
(`website_reader_enabled`).

WHAT THIS DOES
For a lead whose domain is on record (`enrichment_json["company_domain"]`),
`read()` asks that host for robots.txt, then for its home page and at most
two more of its own pages (about / contact), and stores a small, fixed set of
facts under `enrichment_json["website"]`.

WHAT THIS DOES NOT DO
  * No model call, no score change, no send-path change. `prompt_context()` is
    exported for a later caller and is used by nothing this round.
  * No URL from page content is ever requested as given: the host is always
    the lead's own, only a PATH is taken from the home page's anchors.
  * No social platform is ever fetched (R-L3). Links to them are kept as text,
    and a lead whose OWN domain is one of them (a place that lists its
    Facebook or Yelp page as its website) is refused before any request.
  * No email address is stored on purpose, from any part of a page: the
    written shapes `_EMAIL` knows (plain, spaced, full-width @, "(at)",
    "[at]", "[dot]") are removed. An address spelled out in words, and a
    person's name in running text, are NOT recognised and stay in
    `text_excerpt`. No form contents. No JSON-LD field about a person.
  * A phone found here is NEVER copied to `Lead.phone` and is not cleared for
    any call (GAP-CALL-01): the record says so itself.

Every fetch goes through `safe_fetch.fetch_page`, so the SSRF rules, the byte
cap and the timeout are the ones Quickstart already has -- including the
DNS-rebinding residual that module documents.

Everything stored is UNTRUSTED text written by whoever controls the site.

A failure of any kind becomes a `status` with a fixed `reason`; nothing from
an exception's text is stored or logged (ERRORS.md section 5).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib import robotparser
from urllib.parse import unquote, urljoin, urlparse

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import Lead, LeadStatus, Product, Strategy
from app.services import prompt_safety, safe_fetch

logger = get_logger("services.lead_website")

KEY = "website"
READER_VERSION = 1
ROBOTS_AGENT = "Vectorae"          # the token our User-Agent starts with
MAX_PAGES = 3                      # home + two more; robots.txt is one more fetch
TEXT_EXCERPT_CHARS = 3000
CAMPAIGN_ACTIVE = "active"         # Strategy.campaign_state (sequence_engine.CAMPAIGN_ACTIVE)

# Hosts whose links are KEPT AS TEXT and never requested (R-L3).
SOCIAL_HOSTS = ("facebook.com", "instagram.com", "x.com", "twitter.com", "youtube.com",
                "linkedin.com", "tiktok.com", "yelp.com", "nextdoor.com")

OK = "ok"
# Every value `reason` can take. Fixed codes; never exception text.
REASONS = frozenset({
    "", "no_domain", "unsafe_url", "robots_disallowed", "robots_unreadable",
    "redirected_offsite", "login_page", "not_html", "http_4xx", "http_5xx",
    "network", "unexpected", "social_host",
})
PATH_WITHHELD = "/[path withheld]"

_MAX_LINKS = 10
_MAX_PHONES = 5
_PATH_CHARS = 200
_JSON_LD_CHARS = 100_000
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}")
# An address as people write it on a page: any-script letters, a plain or
# full-width @ or "(at)" / "[at]", spaces round it, "(dot)" for a dot, and a
# host with or without a dot after it. Wider than an RFC address on purpose:
# removing a few words too many is the cheap mistake here.
_AT = r"(?:[@\uFF20\uFE6B]|[(\[{]\s*at\s*[)\]}])"
_DOT = r"(?:\.|[(\[{]\s*dot\s*[)\]}])"
_EMAIL = re.compile(
    rf"[\w.%+-]+\s*{_AT}\s*[\w-]+(?:\s*{_DOT}\s*[\w-]+)*", re.IGNORECASE)
# A run that reads as a phone number: seven or more digits with the usual
# separators. Used only to keep numbers OUT of `prompt_context`.
_PHONE_RUN = re.compile(r"\+?\(?\d[\d\s().\-/]{5,}\d")
# What an anchor says about a tel: link that makes it somebody's own line.
_PERSONAL_LINE = re.compile(r"\b(?:cell|cellular|mobile|personal|private|home|owner'?s?|"
                            r"my|direct|after\s*hours)\b", re.IGNORECASE)
_UTF8_BOM = "\ufeff"
_FOLLOW = ("about", "contact")
_SOCIAL_PREFIXES = ("www.", "m.", "mobile.")
# linkedin.com/in/<person> is a person's name; only organisation pages are kept.
_LINKEDIN_KEPT = ("/company/", "/showcase/", "/school/")
_SHARE_PATHS = ("/share", "/sharer", "/intent", "/login", "/dialog")
# schema.org LocalBusiness and the subtypes a trade site is likely to declare.
_BUSINESS_TYPES = frozenset({
    "localbusiness", "hvacbusiness", "plumber", "electrician", "roofingcontractor",
    "generalcontractor", "homeandconstructionbusiness", "housepainter", "locksmith",
    "movingcompany", "professionalservice", "autorepair", "store", "restaurant",
    "medicalbusiness", "legalservice", "dentist",
})
_ADDRESS_FIELDS = ("streetAddress", "addressLocality", "addressRegion", "postalCode",
                   "addressCountry")


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------


def lead_domain(lead: Lead) -> str:
    """The lead's domain as stored, lower-cased, without a leading `www.`.
    There is no domain column: it lives in `enrichment_json["company_domain"]`."""
    value = (lead.enrichment_json or {}).get("company_domain")
    if not isinstance(value, str):
        return ""
    return _bare(value.strip())


def _bare(host: str) -> str:
    host = (host or "").lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def _same_site(host: str | None, domain: str) -> bool:
    """`host` is the lead's domain or a name under it. No public-suffix list
    (that would be a dependency), so two sibling names under one registrable
    domain count as different sites: the stricter reading."""
    host, domain = _bare(host or ""), _bare(domain)
    return bool(host) and (host == domain or host.endswith("." + domain))


def _is_social_host(host: str) -> bool:
    """`host` is a listed platform or a name under it (m.facebook.com)."""
    host = _bare(host)
    return any(host == social or host.endswith("." + social) for social in SOCIAL_HOSTS)


def _has_dot_segment(path: str) -> bool:
    """A `.` or `..` segment, written plainly or percent-encoded. An HTTP
    client resolves these before it sends, so the path robots.txt was asked
    about would not be the path requested."""
    return any(part in (".", "..") for part in unquote(path or "").replace("\\", "/").split("/"))


def _without_phones(value) -> str:
    return " ".join(_PHONE_RUN.sub(" ", value).split()) if isinstance(value, str) else ""


def _clean(value, cap: int) -> str:
    """A stored string: any email address removed, whitespace folded, capped."""
    if not isinstance(value, str):
        return ""
    return " ".join(_EMAIL.sub("", value).split())[:cap]


def _stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _record(now: datetime, status: str, reason: str = "", *, robots: str = "not_checked",
            **facts) -> dict:
    assert reason in REASONS, reason
    base = {
        "status": status, "reason": reason, "fetched_at": _stamp(now),
        "reader_version": READER_VERSION, "robots": robots,
        "pages": [], "skipped": [], "title": "", "description": "", "text_excerpt": "",
        "social_links": [], "tel_links": [], "local_business": {},
        # GAP-CALL-01: a number published on a site says nothing about whose
        # line it is or whether it may be called.
        "phones_cleared_for_calling": False,
    }
    base.update(facts)
    return base


# --------------------------------------------------------------------------
# HTML -> facts (HTMLParser only)
# --------------------------------------------------------------------------


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []
        # tel: href -> the words of its anchor(s), to tell a business line
        # from "Pat's cell".
        self.tel_labels: dict[str, str] = {}
        self._open_tel: str | None = None
        self.description = ""
        self.has_password_input = False
        self.json_ld: list[str] = []
        self._in_json_ld = False
        self._buffer: list[str] = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        values = {(k or "").lower(): (v or "") for k, v in attrs}
        if tag == "a" and values.get("href"):
            if len(self.hrefs) < 2000:
                href = values["href"].strip()
                self.hrefs.append(href)
                self._open_tel = href if href.lower().startswith("tel:") else None
                if self._open_tel:
                    label = " ".join(values.get(k, "") for k in ("title", "aria-label"))
                    self.tel_labels[href] = (self.tel_labels.get(href, "") + " " + label)[:400]
        elif tag == "meta":
            if values.get("name", "").lower() == "description" and not self.description:
                self.description = values.get("content", "")
        elif tag == "input":
            if values.get("type", "").strip().lower() == "password":
                self.has_password_input = True
        elif tag == "script":
            self._in_json_ld = values.get("type", "").strip().lower() == "application/ld+json"
            self._buffer = []

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag.lower() == "a":
            self._open_tel = None
        if tag.lower() == "script" and self._in_json_ld:
            self._in_json_ld = False
            text = "".join(self._buffer)
            if text.strip() and len(text) <= _JSON_LD_CHARS and len(self.json_ld) < 10:
                self.json_ld.append(text)

    def handle_data(self, data):
        if self._in_json_ld:
            self._buffer.append(data)
        elif self._open_tel:
            self.tel_labels[self._open_tel] = (
                self.tel_labels.get(self._open_tel, "") + " " + data)[:400]


def _parse(html: str) -> _Page:
    parser = _Page()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:  # noqa: BLE001 -- malformed markup degrades to what was parsed
        pass
    return parser


def _social_url(href: str) -> str | None:
    """`href` as a bare https URL on a listed social host, or None. Text only:
    nothing here is ever requested."""
    try:
        parsed = urlparse(href.strip())
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    host = (parsed.hostname or "").lower()
    for prefix in _SOCIAL_PREFIXES:
        if host.startswith(prefix):
            host = host[len(prefix):]
            break
    if host not in SOCIAL_HOSTS:
        return None
    path = (parsed.path or "").rstrip("/")
    if not path or path.lower().startswith(_SHARE_PATHS) or _has_dot_segment(path):
        return None
    if host == "linkedin.com" and not path.lower().startswith(_LINKEDIN_KEPT):
        return None
    url = f"https://{host}{path}"
    if len(url) > _PATH_CHARS or _EMAIL.search(url) or any(c.isspace() for c in url):
        return None
    return url


def _social_links(hrefs: list[str]) -> list[str]:
    found: list[str] = []
    for href in hrefs:
        url = _social_url(href)
        if url and url not in found:
            found.append(url)
        if len(found) >= _MAX_LINKS:
            break
    return found


def _tel_links(hrefs: list[str], labels: dict[str, str] | None = None) -> list[str]:
    """Numbers from tel: links. A link whose own words say it is somebody's
    own line ("Pat's cell", "mobile") is left out."""
    found: list[str] = []
    for href in hrefs:
        if not href.lower().startswith("tel:"):
            continue
        if _PERSONAL_LINE.search((labels or {}).get(href, "")):
            continue
        raw = unquote(href[4:]).split(";")[0]
        digits = re.sub(r"\D", "", raw)
        if not 7 <= len(digits) <= 15:
            continue
        number = ("+" if raw.strip().startswith("+") else "") + digits
        if number not in found:
            found.append(number)
        if len(found) >= _MAX_PHONES:
            break
    return found


def _follow_paths(hrefs: list[str], base_url: str) -> list[str]:
    """Paths on the home page's own host that read as about / contact pages,
    in document order. Only the PATH survives: no query, no fragment, and the
    host is never taken from the page."""
    home = urlparse(base_url)
    paths: list[str] = []
    for href in hrefs:
        if href.lower().startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        try:
            target = urlparse(urljoin(base_url, href))
        except ValueError:
            continue
        if target.scheme not in ("http", "https"):
            continue
        if _bare(target.hostname or "") != _bare(home.hostname or ""):
            continue
        path = target.path or "/"
        if len(path) > _PATH_CHARS or path.rstrip("/") == home.path.rstrip("/"):
            continue
        if _EMAIL.search(path) or not re.fullmatch(r"[A-Za-z0-9/._~%-]+", path):
            continue
        if _has_dot_segment(path) or "//" in path:
            continue
        if not any(word in path.lower() for word in _FOLLOW):
            continue
        if path not in paths:
            paths.append(path)
    return paths


def _business_nodes(node, depth: int = 0):
    if depth > 6:
        return
    if isinstance(node, list):
        for item in node[:50]:
            yield from _business_nodes(item, depth + 1)
    elif isinstance(node, dict):
        kinds = node.get("@type")
        kinds = kinds if isinstance(kinds, list) else [kinds]
        if any(isinstance(k, str) and k.lower() in _BUSINESS_TYPES for k in kinds):
            yield node
        if "@graph" in node:
            yield from _business_nodes(node["@graph"], depth + 1)


def _local_business(scripts: list[str]) -> dict:
    """name, telephone, address, openingHours, sameAs from the first
    LocalBusiness JSON-LD node. Every other field is dropped, the ones that
    describe a person (founder, employee, email) among them."""
    for text in scripts:
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            continue
        for node in _business_nodes(data):
            out: dict = {}
            name = _clean(node.get("name"), 200)
            if name:
                out["name"] = name
            phone = _clean(node.get("telephone"), 40)
            if phone:
                out["telephone"] = phone
            address = node.get("address")
            if isinstance(address, dict):
                kept = {f: _clean(address.get(f), 120) for f in _ADDRESS_FIELDS}
                kept = {k: v for k, v in kept.items() if v}
                if kept:
                    out["address"] = kept
            elif _clean(address, 300):
                out["address"] = _clean(address, 300)
            hours = node.get("openingHours")
            hours = [hours] if isinstance(hours, str) else hours
            if isinstance(hours, list):
                kept_hours = [_clean(h, 80) for h in hours[:10]]
                kept_hours = [h for h in kept_hours if h]
                if kept_hours:
                    out["openingHours"] = kept_hours
            same = node.get("sameAs")
            same = [same] if isinstance(same, str) else same
            if isinstance(same, list):
                links = _social_links([s for s in same[:50] if isinstance(s, str)])
                if links:
                    out["sameAs"] = links
            if out:
                return out
    return {}


# --------------------------------------------------------------------------
# robots.txt
# --------------------------------------------------------------------------


class _Rules:
    def __init__(self, parser: robotparser.RobotFileParser | None, state: str) -> None:
        self.parser, self.state = parser, state

    def allows(self, url: str) -> bool:
        if self.parser is None:
            return self.state == "missing"
        return self.parser.can_fetch(ROBOTS_AGENT, url)


def _robots(domain: str) -> _Rules:  # `domain` is any host whose pages are about to be read
    """The site's rules for us. 404/410 means there are none (allowed). Any
    other failure is treated as a refusal: when the rules cannot be read we
    do not guess that they would have let us in."""
    try:
        result = safe_fetch.fetch_page(f"https://{domain}/robots.txt")
    except safe_fetch.UnsafeURL:
        raise
    except safe_fetch.FetchFailed as exc:
        if getattr(exc, "status_code", None) in (404, 410):
            return _Rules(None, "missing")
        return _Rules(None, "unreadable")
    if not _same_site(urlparse(result.final_url).hostname, domain):
        return _Rules(None, "unreadable")
    if result.truncated:
        # The rule that refuses us may be in the part that was not read.
        return _Rules(None, "unreadable")
    # A byte-order mark in front of the first `User-agent` line makes the
    # standard parser skip that whole group, which reads as "allow all".
    body = (result.raw or result.text or "").lstrip(_UTF8_BOM + "\u00ef\u00bb\u00bf")
    parser = robotparser.RobotFileParser()
    parser.parse(body.splitlines())
    return _Rules(parser, "allowed")


# --------------------------------------------------------------------------
# The read
# --------------------------------------------------------------------------


def _fetch_failure(exc: safe_fetch.FetchFailed) -> tuple[str, str]:
    if getattr(exc, "code", None) == "not_html":
        return "not_html", "not_html"
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return "fetch_failed", "http_5xx" if status >= 500 else "http_4xx"
    return "fetch_failed", "network"


def _read(domain: str, now: datetime) -> dict:
    if not domain:
        return _record(now, "no_domain", "no_domain")
    if not _HOST.fullmatch(domain):
        return _record(now, "unsafe_url", "unsafe_url")
    if _is_social_host(domain):
        # R-L3, and the platforms the team refused as sources: no request.
        return _record(now, "social_host", "social_host")
    home_url = f"https://{domain}/"
    try:
        safe_fetch.validate_url(home_url)
        rules = _robots(domain)
    except safe_fetch.UnsafeURL:
        return _record(now, "unsafe_url", "unsafe_url")
    if rules.state == "unreadable":
        return _record(now, "robots_disallowed", "robots_unreadable", robots="unreadable")
    if not rules.allows(home_url):
        return _record(now, "robots_disallowed", "robots_disallowed", robots="disallowed")
    robots = rules.state

    try:
        home = safe_fetch.fetch_page(home_url)
    except safe_fetch.UnsafeURL:
        return _record(now, "unsafe_url", "unsafe_url", robots=robots)
    except safe_fetch.FetchFailed as exc:
        status, reason = _fetch_failure(exc)
        return _record(now, status, reason, robots=robots)
    final = urlparse(home.final_url)
    if not _same_site(final.hostname, domain):
        return _record(now, "redirected_offsite", "redirected_offsite", robots=robots)
    if _is_social_host(final.hostname or ""):
        return _record(now, "social_host", "social_host", robots=robots)
    if _bare(final.hostname or "") != domain:
        # robots.txt is per HOST: the name the redirect landed on has its own
        # rules, and they are the ones that govern what is read from here on.
        try:
            rules = _robots(_bare(final.hostname or ""))
        except safe_fetch.UnsafeURL:
            return _record(now, "unsafe_url", "unsafe_url", robots=robots)
        if rules.state == "unreadable":
            return _record(now, "robots_disallowed", "robots_unreadable", robots="unreadable")
        robots = rules.state
    if _has_dot_segment(final.path) or not rules.allows(home.final_url):
        return _record(now, "robots_disallowed", "robots_disallowed", robots="disallowed")
    if home.content_type == "text/plain":
        return _record(now, "not_html", "not_html", robots=robots)
    parsed = _parse(home.raw)
    if parsed.has_password_input:
        return _record(now, "login_page", "login_page", robots=robots)

    home_path = (final.path or "/")[:_PATH_CHARS]
    if _EMAIL.search(unquote(home_path)) or not re.fullmatch(r"[A-Za-z0-9/._~%-]+", home_path):
        home_path = PATH_WITHHELD           # a redirect target can carry an address
    pages = [home_path]
    texts = [home.text]
    hrefs = list(parsed.hrefs)
    labels = dict(parsed.tel_labels)
    scripts = list(parsed.json_ld)
    skipped: list[dict] = []
    base = f"https://{final.hostname}"
    for path in _follow_paths(parsed.hrefs, home.final_url)[:MAX_PAGES - 1]:
        url = base + path
        reason = None
        if not rules.allows(url):
            reason = "robots_disallowed"
        else:
            try:
                sub = safe_fetch.fetch_page(url)
            except safe_fetch.UnsafeURL:
                reason = "unsafe_url"
            except safe_fetch.FetchFailed as exc:
                reason = _fetch_failure(exc)[1]
            else:
                sub_parsed = _parse(sub.raw)
                sub_final = urlparse(sub.final_url)
                # Another host, a sibling under the lead's domain included,
                # has rules of its own that were not read: not followed.
                if _bare(sub_final.hostname or "") != _bare(final.hostname or ""):
                    reason = "redirected_offsite"
                elif _has_dot_segment(sub_final.path) or not rules.allows(sub.final_url):
                    reason = "robots_disallowed"
                elif sub.content_type == "text/plain":
                    reason = "not_html"
                elif sub_parsed.has_password_input:
                    reason = "login_page"
                else:
                    pages.append(path)
                    texts.append(sub.text)
                    hrefs += sub_parsed.hrefs
                    for href, label in sub_parsed.tel_labels.items():
                        labels[href] = (labels.get(href, "") + " " + label)[:400]
                    scripts += sub_parsed.json_ld
        if reason:
            skipped.append({"path": path, "reason": reason})

    return _record(
        now, OK, robots=robots, pages=pages, skipped=skipped,
        title=_clean(home.title, 300),
        description=_clean(parsed.description, 500),
        text_excerpt=_clean("\n".join(texts), TEXT_EXCERPT_CHARS),
        social_links=_social_links(hrefs),
        tel_links=_tel_links(hrefs, labels),
        local_business=_local_business(scripts),
    )


def _store(lead: Lead, record: dict) -> None:
    # A NEW dict: SQLAlchemy does not see a mutation inside a JSON column, and
    # every other key (domain_lookup's geography basis among them) is kept.
    stored = dict(lead.enrichment_json or {})
    stored[KEY] = record
    lead.enrichment_json = stored


def read(db: Session, lead: Lead, *, now: datetime | None = None) -> dict:
    """Read `lead`'s own website and store what was found on the lead.

    Returns the stored record. Never raises: any failure is a status. Does not
    commit; the caller settles one lead and commits (M-92)."""
    now = now or _now()
    try:
        record = _read(lead_domain(lead), now)
    except SoftTimeLimitExceeded:
        # The task is out of time. Nothing is stored, so this lead is read on
        # a later run instead of being parked as an error until the refresh.
        raise
    except Exception as exc:  # noqa: BLE001 -- a status, never an exception
        # The class only: the text can quote a URL or a page.
        logger.warning("lead_website_read_error", lead_id=str(lead.id),
                       error=type(exc).__name__)
        record = _record(now, "error", "unexpected")
    _store(lead, record)
    logger.info("lead_website_read", lead_id=str(lead.id), status=record["status"],
                reason=record["reason"], pages=len(record["pages"]))
    return record


# --------------------------------------------------------------------------
# Which leads, and the same-domain copy
# --------------------------------------------------------------------------


def _cutoff(now: datetime, refresh_days: int) -> str | None:
    """Records fetched before this are stale. None = a record never goes
    stale (`website_reader_refresh_days` 0: read once, never again)."""
    if refresh_days <= 0:
        return None
    return _stamp(now - timedelta(days=refresh_days))


def is_due(lead: Lead, *, now: datetime, refresh_days: int) -> bool:
    if lead.status is LeadStatus.DROPPED or not lead_domain(lead):
        return False
    record = (lead.enrichment_json or {}).get(KEY)
    fetched = record.get("fetched_at") if isinstance(record, dict) else None
    if not isinstance(fetched, str) or not fetched:
        return True
    cutoff = _cutoff(now, refresh_days)
    return cutoff is not None and fetched < cutoff


def due_lead_ids(db: Session, *, now: datetime, refresh_days: int, limit: int) -> list:
    """Up to `limit` leads to read, oldest first: a domain on record, no fresh
    record, not dropped, on a strategy whose campaign is active."""
    domain = Lead.enrichment_json["company_domain"].as_string()
    fetched = Lead.enrichment_json[(KEY, "fetched_at")].as_string()
    cutoff = _cutoff(now, refresh_days)
    not_fresh = fetched.is_(None) if cutoff is None else or_(fetched.is_(None),
                                                            fetched < cutoff)
    rows = db.execute(
        select(Lead.id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .where(Strategy.campaign_state == CAMPAIGN_ACTIVE,
               Lead.status != LeadStatus.DROPPED,
               domain.is_not(None), domain != "", not_fresh)
        .order_by(Lead.created_at, Lead.id)
        .limit(limit)
    ).scalars().all()
    return list(rows)


def _fresh_copy(db: Session, lead: Lead, *, now: datetime, refresh_days: int) -> dict | None:
    """A fresh record another lead OF THE SAME OWNER already holds for this
    domain. The owner filter is in the query (R-C4): one account's read is
    never handed to another."""
    domain = lead_domain(lead)
    owner_id = db.execute(
        select(Product.user_id)
        .join(Strategy, Strategy.product_id == Product.id)
        .where(Strategy.id == lead.strategy_id)
    ).scalar_one_or_none()
    if not domain or owner_id is None:
        return None
    stored_domain = Lead.enrichment_json["company_domain"].as_string()
    fetched = Lead.enrichment_json[(KEY, "fetched_at")].as_string()
    candidates = db.execute(
        select(Lead)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == owner_id, Lead.id != lead.id,
               func.lower(stored_domain).in_([domain, "www." + domain]),
               fetched.is_not(None))
        .order_by(fetched.desc())
        .limit(5)
    ).scalars().all()
    cutoff = _cutoff(now, refresh_days)
    for other in candidates:
        record = (other.enrichment_json or {}).get(KEY)
        if not isinstance(record, dict) or lead_domain(other) != domain:
            continue
        fetched_at = record.get("fetched_at")
        if not isinstance(fetched_at, str) or (cutoff is not None and fetched_at < cutoff):
            continue
        copy = json.loads(json.dumps(record))
        copy["copied"] = True
        return copy
    return None


def settle(db: Session, lead: Lead, *, now: datetime, refresh_days: int) -> str:
    """One lead, completely: copy a fresh same-owner record for its domain, or
    read the site. Returns "copied" or the stored status. Does not commit."""
    copy = _fresh_copy(db, lead, now=now, refresh_days=refresh_days)
    if copy is not None:
        _store(lead, copy)
        logger.info("lead_website_copied", lead_id=str(lead.id), status=copy.get("status"))
        return "copied"
    return read(db, lead, now=now)["status"]


def mark_unreadable(lead: Lead, *, now: datetime) -> dict:
    """Store an `error` / `unexpected` record on a lead whose `settle` raised.

    For the stage of the lead run only: a lead that leaves NO record is
    selected again by `batch_due_lead_ids` on every handover, so a lead that
    fails every time would be re-read for ever. With this mark it waits for
    the ordinary refresh, as a site that answered an error does. Fixed codes
    only, never the exception's text. Does not commit."""
    record = _record(now, "error", "unexpected")
    _store(lead, record)
    return record


# --------------------------------------------------------------------------
# For a later caller. Wired into NO prompt and NO score this round.
# --------------------------------------------------------------------------


def prompt_context(lead: Lead) -> str:
    """The stored facts as one delimited block of UNTRUSTED text, or "".

    Whoever controls the site wrote every word of it, so it goes through
    `prompt_safety.block` and a caller must put `prompt_safety.NOTICE` in the
    same prompt. Phones are left out: the phone fields are not read, and any
    run of digits that reads as a phone number is removed from the text that
    is, so nothing here may prompt a call."""
    record = (lead.enrichment_json or {}).get(KEY)
    if not isinstance(record, dict) or record.get("status") != OK:
        return ""
    business = record.get("local_business") or {}
    address = business.get("address")
    if isinstance(address, dict):
        address = ", ".join(str(address[f]) for f in _ADDRESS_FIELDS if address.get(f))
    lines = [
        ("Title", record.get("title")),
        ("Description", record.get("description")),
        ("Business name", business.get("name")),
        ("Address", address),
        ("Opening hours", "; ".join(business.get("openingHours") or [])),
        ("Text", record.get("text_excerpt")),
    ]
    lines = [(label, _without_phones(value)) for label, value in lines]
    body = "\n".join(f"{label}: {value}" for label, value in lines if value)
    return prompt_safety.block(body) if body else ""


# --------------------------------------------------------------------------
# The run's own view of a batch (docs/features/run-pipeline-v2-website-stage.md)
# The sweep above picks leads across every active strategy; the stage in the
# run asks which leads OF THIS BATCH still have no record, and how many of
# them it may open.
# --------------------------------------------------------------------------

#: The per-batch fetch budget an operator sets. 0 = off (M-82: a negative
#: cannot be stored, and 0 is what every numeric setting there means by
#: "off"). Named here, not at each reader, so one grep finds every use.
STAGE_BUDGET_SETTING = "website_stage_fetch_budget"
#: A ceiling the setting cannot exceed, whatever an operator types: five
#: fetches a lead at most, so this bounds one batch's network work.
STAGE_BUDGET_CEILING = 500


def whole_number(value, default: int) -> int:
    """A stored integer setting, read defensively. A hand edit or a migration
    can leave a bool or a negative behind, which `_coerce` would refuse
    (M-82): fall back to the DEFAULT, never to "unlimited"."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return default
    return value


def batch_due_lead_ids(db: Session, batch_id, *, now: datetime, refresh_days: int,
                       limit: int) -> list:
    """Up to `limit` leads OF THIS BATCH to open, oldest first: a domain on
    record, no fresh record, not dropped. Scoped by `batch_id`, a batch of ONE
    strategy of one owner, so no other tenant's lead can be returned (R-C4).
    The sweep's campaign-state filter is deliberately NOT repeated: the run
    was started for this batch, and nothing here sends."""
    domain = Lead.enrichment_json["company_domain"].as_string()
    fetched = Lead.enrichment_json[(KEY, "fetched_at")].as_string()
    cutoff = _cutoff(now, refresh_days)
    not_fresh = fetched.is_(None) if cutoff is None else or_(fetched.is_(None),
                                                             fetched < cutoff)
    rows = db.execute(
        select(Lead.id)
        .where(Lead.batch_id == batch_id,
               Lead.status != LeadStatus.DROPPED,
               domain.is_not(None), domain != "", not_fresh)
        .order_by(Lead.created_at, Lead.id)
        .limit(limit)
    ).scalars().all()
    return list(rows)


def batch_opened_count(db: Session, batch_id) -> int:
    """How many leads of this batch already hold a website record.

    This is what makes the per-batch budget hold ACROSS handovers and runs
    without a counter column: a lead that was opened carries the proof, so
    `budget - opened` is how many more the batch may open. Counting records
    rather than fetches also means a record copied from a same-owner lead for
    the same domain (`settle`) spends budget: the stricter reading."""
    fetched = Lead.enrichment_json[(KEY, "fetched_at")].as_string()
    return int(db.execute(
        select(func.count(Lead.id))
        .where(Lead.batch_id == batch_id, fetched.is_not(None))
    ).scalar_one() or 0)


def batch_not_opened(db: Session, batch_id, *, now: datetime,
                     refresh_days: int) -> dict:
    """How many leads of this batch were NOT opened, and why.

    `not_opened`: a domain on record and no fresh record, so the budget, the
    time share or the chunk stopped short of them. `no_domain`: nothing to
    open at all, which is P6.3's question, not this stage's. The owner asked
    for EVERY website, so a run says what it left."""
    pending = len(batch_due_lead_ids(db, batch_id, now=now, refresh_days=refresh_days,
                                    limit=STAGE_BUDGET_CEILING + 1))
    domain = Lead.enrichment_json["company_domain"].as_string()
    without = db.execute(
        select(func.count(Lead.id))
        .where(Lead.batch_id == batch_id,
               Lead.status != LeadStatus.DROPPED,
               or_(domain.is_(None), domain == ""))
    ).scalar_one()
    return {"not_opened": pending, "no_domain": int(without or 0)}
