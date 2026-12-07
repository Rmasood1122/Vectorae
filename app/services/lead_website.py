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
  * No social platform is ever fetched (R-L3). Links to them are kept as text.
  * No email address is stored, from any part of a page. No form contents.
    No JSON-LD field about a person.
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
    "network", "unexpected",
})

_MAX_LINKS = 10
_MAX_PHONES = 5
_PATH_CHARS = 200
_JSON_LD_CHARS = 100_000
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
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
                self.hrefs.append(values["href"].strip())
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
        if tag.lower() == "script" and self._in_json_ld:
            self._in_json_ld = False
            text = "".join(self._buffer)
            if text.strip() and len(text) <= _JSON_LD_CHARS and len(self.json_ld) < 10:
                self.json_ld.append(text)

    def handle_data(self, data):
        if self._in_json_ld:
            self._buffer.append(data)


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
    if not path or path.lower().startswith(_SHARE_PATHS):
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


def _tel_links(hrefs: list[str]) -> list[str]:
    found: list[str] = []
    for href in hrefs:
        if not href.lower().startswith("tel:"):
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


def _robots(domain: str) -> _Rules:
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
    parser = robotparser.RobotFileParser()
    parser.parse((result.raw or result.text or "").splitlines())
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
    if not rules.allows(home.final_url):
        return _record(now, "robots_disallowed", "robots_disallowed", robots="disallowed")
    if home.content_type == "text/plain":
        return _record(now, "not_html", "not_html", robots=robots)
    parsed = _parse(home.raw)
    if parsed.has_password_input:
        return _record(now, "login_page", "login_page", robots=robots)

    pages = [(final.path or "/")[:_PATH_CHARS]]
    texts = [home.text]
    hrefs = list(parsed.hrefs)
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
                if not _same_site(urlparse(sub.final_url).hostname, domain):
                    reason = "redirected_offsite"
                elif not rules.allows(sub.final_url):
                    reason = "robots_disallowed"
                elif sub.content_type == "text/plain":
                    reason = "not_html"
                elif sub_parsed.has_password_input:
                    reason = "login_page"
                else:
                    pages.append(path)
                    texts.append(sub.text)
                    hrefs += sub_parsed.hrefs
                    scripts += sub_parsed.json_ld
        if reason:
            skipped.append({"path": path, "reason": reason})

    return _record(
        now, OK, robots=robots, pages=pages, skipped=skipped,
        title=_clean(home.title, 300),
        description=_clean(parsed.description, 500),
        text_excerpt=_clean("\n".join(texts), TEXT_EXCERPT_CHARS),
        social_links=_social_links(hrefs),
        tel_links=_tel_links(hrefs),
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


# --------------------------------------------------------------------------
# For a later caller. Wired into NO prompt and NO score this round.
# --------------------------------------------------------------------------


def prompt_context(lead: Lead) -> str:
    """The stored facts as one delimited block of UNTRUSTED text, or "".

    Whoever controls the site wrote every word of it, so it goes through
    `prompt_safety.block` and a caller must put `prompt_safety.NOTICE` in the
    same prompt. Phones are left out: nothing here may prompt a call."""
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
    body = "\n".join(f"{label}: {value}" for label, value in lines if value)
    return prompt_safety.block(body) if body else ""
