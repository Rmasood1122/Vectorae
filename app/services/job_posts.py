"""Job posts for one lead: dated evidence or nothing.

docs/features/run-pipeline-v2-job-posts.md. Phase P4 of
docs/program/run-pipeline-v2/STEPS.yaml. The owner's words: "then it check Job
Posts for every Lead". His decisions: build it, keep it OFF in production, and
call no paid provider while the whole deployment's spend cap is $50 a month.

WHAT THIS MODULE IS FOR. One question per lead: is this company advertising a
vacancy NOW, where "now" means posted under `WINDOW_DAYS` (90) ago. A source
that cannot put a date on a posting cannot answer that, however cheap it is.
"There is a jobs page" is the stale signal the owner is complaining about: a
careers page can sit unchanged for three years. So every `JobPost` carries the
date, the BASIS of that date, the source and whether it is still open -- and a
post with no date can never set a freshness signal (`is_fresh`), and makes no
evidence row (`evidence_fields`).

THREE LAYERS, CHEAPEST FIRST, each only for what the one above missed:

  1. The lead's own careers page. The CALLER fetches it (through
     `app.services.safe_fetch`, R-L7, as `lead_website` does) and hands the
     markup in; this module only parses schema.org `JobPosting` JSON-LD out of
     it. It fetches no lead site itself.
  2. Six free applicant-tracking boards, reached ONLY by a board token found
     in the careers page's own links (`discover_boards`). A token is never
     guessed, derived from a company name or enumerated: one board was
     measured answering 429 and blocking after a handful of wrong names, and
     at any real volume a guess is almost always a miss. A token that IS
     found must also be the LEAD'S (`is_leads_board`): a page can link a
     supplier's or a parent company's board, and those vacancies are not this
     lead's hiring evidence. The name is used only to CHECK a token the page
     gave, never to make one.
  3. A paid, domain-keyed adapter (`PredictLeadsSource`) that is present and
     DISABLED. It refuses unless an explicit setting is on AND a spend check
     handed in by the caller returns True. Under the $50 cap it stays off.

NOTHING HERE DECIDES ANYTHING ABOUT A SEND, writes a row or changes a lead.
It returns observations; the stage that calls it stores them.

UNTRUSTED TEXT (R-L5). A job title comes from a page or a vendor and is as
untrusted as any fetched text. There is NO model call in this module. Whoever
adds one, here or downstream, must pass every title through
`app/services/prompt_safety.py` first; `_title` strips markup and caps the
length, which is tidying, not safety.

EXCLUDED ON PURPOSE (`EXCLUDED`): Indeed and Upwork (their terms), Fiverr (it
lists freelancers selling services, not employers hiring), and any reseller
of job-site content. No LinkedIn job data either (R-L3).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlparse

from celery.exceptions import SoftTimeLimitExceeded

from app.config import settings
from app.core.logging import get_logger
from app.integrations.plumbing import (
    BaseHttpAdapter,
    CircuitOpenError,
    ExternalAPIError,
    RateLimitExceeded,
)

logger = get_logger(__name__)

# --------------------------------------------------------------------------
# Switches. This module registers none of them: see the spec's WIRING section.
# --------------------------------------------------------------------------

#: The stage's own on/off flag, for `system_settings.DEFAULTS`. Off.
FLAG = "job_posts_enabled"
FLAG_DEFAULT = False
#: The paid layer's flag, read from `app.config.settings`. Off, and absent
#: from Settings today, which reads as off.
PAID_FLAG = "job_posts_predictleads_enabled"
PAID_FLAG_DEFAULT = False
#: What the paid layer may spend in a calendar month. Nothing.
PAID_BUDGET_SETTING = "job_posts_paid_monthly_budget_usd"
PAID_BUDGET_DEFAULT_USD = 0.0
#: The owner's cap on ALL spend, every vendor together. A budget for this one
#: layer above it is not a budget (`fits_budget`).
OWNER_MONTHLY_CAP_USD = 50.0

#: "Is this pain real now": posted strictly under this many days ago.
WINDOW_DAYS = 90
#: A date-only `datePosted` is midnight in the EMPLOYER's zone, which can be
#: most of a day ahead of UTC. Further into the future than this is not a date.
_FUTURE_SKEW = timedelta(days=1)

BASIS_EMPLOYER = "employer_posted"      # the employer's own publication date
BASIS_VENDOR = "vendor_first_seen"      # when a vendor's crawler first saw it
BASIS_NONE = "none"                     # no date: never a freshness signal
BASES = (BASIS_EMPLOYER, BASIS_VENDOR, BASIS_NONE)

SOURCE_CAREERS_PAGE = "careers_page_jsonld"
SOURCE_PREDICTLEADS = "predictleads"

STATUS_DATED = "dated_evidence"
STATUS_UNDATED = "no_dated_evidence"
STATUS_SKIPPED = "skipped"

LAYER_CAREERS_PAGE = "careers_page"
LAYER_BOARDS = "ats_boards"
LAYER_PAID = "paid"

TITLE_MAX_CHARS = 160
MAX_POSTS = 60              # kept per source
MAX_BOARDS = 2              # boards asked per lead
_MAX_HTML_CHARS = 600_000   # safe_fetch caps a body at 512,000 bytes
_MAX_LINKS = 2_000
_MAX_DEPTH = 12
_MAX_NODES = 5_000
BOARD_CACHE_SECONDS = 6 * 3600
PAID_CACHE_SECONDS = 7 * 24 * 3600

#: Why each is not read. Named so the next reader does not "add the obvious one".
EXCLUDED: dict[str, str] = {
    "indeed": "its terms require express written permission for any automated access",
    "upwork": "its robots.txt disallows the job search and both job feeds",
    "fiverr": "it lists freelancers selling services; no employer vacancy exists there",
    "resellers": "buying job-site content from a third party does not cure those sites' terms",
}


# --------------------------------------------------------------------------
# The result
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class JobPost:
    title: str
    posted_at: datetime | None       # aware, UTC; None = no date on record
    date_basis: str                  # one of BASES
    source: str                      # one of SOURCES
    still_open: bool | None          # None = nobody says either way
    valid_through: datetime | None = None
    url: str | None = None


@dataclass(frozen=True)
class JobPostResult:
    status: str                      # STATUS_DATED | STATUS_UNDATED | STATUS_SKIPPED
    reason: str
    posts: tuple[JobPost, ...]
    layers: tuple[str, ...]          # the layers that actually did work
    notes: tuple[str, ...]           # "<source>:<coarse reason>", never page text


def _aware(now: datetime) -> datetime:
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError("now must be a timezone-aware datetime")
    return now.astimezone(timezone.utc)


def _dated(post: JobPost) -> bool:
    return post.posted_at is not None and post.date_basis in (BASIS_EMPLOYER, BASIS_VENDOR)


def is_fresh(result: JobPost | JobPostResult, now: datetime, window_days: int = WINDOW_DAYS) -> bool:
    """True only for a DATED post under `window_days` old that nobody has
    reported closed. For a `JobPostResult`: true when any of its posts is.
    `now` is handed in; this module never reads a clock."""
    now = _aware(now)
    if isinstance(result, JobPostResult):
        return any(is_fresh(post, now, window_days) for post in result.posts)
    if not _dated(result) or result.still_open is False:
        return False
    age = now - result.posted_at
    return -_FUTURE_SKEW <= age < timedelta(days=window_days)


# `lead_evidence`'s row identity is (lead, kind, source, observed_at). Two
# vacancies one board published on one date share the first, the second and
# the fourth, so with the bare provider name as `source` the second write
# REPLACED the first row. The posting is therefore carried in `source`, as
# `website_problems` carries its check there: "<provider>:<posting key>".
# `lead_evidence.source` is String(60); the longest provider name (19) + the
# separator (1) + the key (16) is 36. Counted by the tests (M-100).
SOURCE_SEPARATOR = ":"
POSTING_KEY_CHARS = 16


def posting_key(post: JobPost) -> str:
    """A stable name for ONE posting: the same posting read on a later run
    gets the same key, so it refreshes its row instead of adding one.

    Made from the posting's address and title -- a board gives each posting
    its own address; schema.org postings on one careers page share the page's
    and differ by title. NOT from the date (already in the identity) and not
    from `still_open` (a posting that closes is the same posting). A digest,
    so no word of the posting is stored in `source`. Two postings with the
    same address AND the same title on the same date are one row: nothing
    tells them apart."""
    material = f"{post.url or ''}\n{post.title or ''}".encode("utf-8", "replace")
    return hashlib.sha256(material).hexdigest()[:POSTING_KEY_CHARS]


def evidence_source(post: JobPost) -> str:
    """`lead_evidence.source` for this posting: "<provider>:<posting key>"."""
    return f"{post.source}{SOURCE_SEPARATOR}{posting_key(post)}"


def provider_of(source: str | None) -> str:
    """The provider part of a stored `source`. Also right for a row written
    before the posting key existed (the bare provider name) and for any other
    "<who>:<what>" source."""
    return (source or "").split(SOURCE_SEPARATOR, 1)[0]


def evidence_fields(post: JobPost) -> dict | None:
    """Keyword arguments for `lead_evidence.record`, or None for an undated
    post: the store refuses a row with no `observed_at`, and so does this.

    `source` is `evidence_source(post)`, unique per posting. FOR A CONSUMER:
    it is NOT the bare provider name, so never filter `source == "lever"`.
    Use `provider_of(source)`, a prefix match (`LIKE 'lever:%'`), or
    `detail["provider"]`, which carries the bare name."""
    if not _dated(post):
        return None
    return {
        "kind": "hiring_signal",            # lead_evidence.HIRING_SIGNAL
        "source": evidence_source(post),
        "observed_at": post.posted_at,
        "summary": post.title,
        "source_ref": post.url,
        "detail": {
            "provider": post.source,
            "date_basis": post.date_basis,
            "still_open": post.still_open,
            "valid_through": post.valid_through.isoformat() if post.valid_through else None,
        },
    }


# --------------------------------------------------------------------------
# Small readers of untrusted values
# --------------------------------------------------------------------------

_TAG = re.compile(r"<[^>]*>")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _title(value) -> str:
    if not isinstance(value, str):
        return ""
    text = _EMAIL.sub("[email]", _CONTROL.sub(" ", _TAG.sub(" ", value)))
    return " ".join(text.split())[:TITLE_MAX_CHARS].strip()


def _date(value, *, epoch_ms: bool = False) -> datetime | None:
    """An aware UTC datetime, or None for anything that is not plainly a date."""
    parsed: datetime | None = None
    if isinstance(value, bool):
        return None
    if epoch_ms and isinstance(value, (int, float)):
        if not math.isfinite(value) or not 0 < value < 4_200_000_000_000:
            return None
        parsed = datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    elif isinstance(value, str):
        text = value.strip()
        if text.endswith(" UTC"):
            text = text[:-4] + "+00:00"
        if not 8 <= len(text) <= 40:
            return None
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    if not 1990 <= parsed.year <= 2100:
        return None
    return parsed.astimezone(timezone.utc)


def _https(value, hosts: tuple[str, ...] = ()) -> str | None:
    if not isinstance(value, str) or len(value) > 500:
        return None
    parts = urlparse(value.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host:
        return None
    if hosts and not any(host == h or host.endswith("." + h) for h in hosts):
        return None
    return value.strip()


# --------------------------------------------------------------------------
# Layer 1: schema.org JobPosting on the careers page the caller fetched
# --------------------------------------------------------------------------


class _Markup(HTMLParser):
    """Every href/src on the page and every JSON-LD block. Nothing else."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.scripts: list[str] = []
        self._in_ld = False
        self._buffer: list[str] = []

    def handle_starttag(self, tag, attrs):
        found = dict(attrs)
        if tag == "script" and (found.get("type") or "").strip().lower() == "application/ld+json":
            self._in_ld, self._buffer = True, []
        for name in ("href", "src"):
            value = found.get(name)
            if value and len(self.links) < _MAX_LINKS:
                self.links.append(value)

    def handle_endtag(self, tag):
        if tag == "script" and self._in_ld:
            self.scripts.append("".join(self._buffer))
            self._in_ld = False

    def handle_data(self, data):
        if self._in_ld:
            self._buffer.append(data)


def _markup(html) -> _Markup:
    parser = _Markup()
    if isinstance(html, str) and html:
        try:
            parser.feed(html[:_MAX_HTML_CHARS])
            parser.close()
        except Exception:  # noqa: BLE001 - a page that will not parse has no postings
            pass
    return parser


def _postings(data) -> list[dict]:
    """Every JobPosting node, walked with a stack and a hard node budget so a
    hostile document can neither recurse for ever nor run for ever."""
    found: list[dict] = []
    stack = [(data, 0)]
    seen = 0
    while stack and seen < _MAX_NODES and len(found) < MAX_POSTS:
        node, depth = stack.pop()
        seen += 1
        if depth > _MAX_DEPTH:
            continue
        if isinstance(node, list):
            stack.extend((item, depth + 1) for item in reversed(node[:500]))
        elif isinstance(node, dict):
            kinds = node.get("@type")
            kinds = kinds if isinstance(kinds, list) else [kinds]
            if any(isinstance(k, str) and k.lower() == "jobposting" for k in kinds):
                found.append(node)
                continue
            stack.extend((value, depth + 1) for value in reversed(list(node.values()))
                         if isinstance(value, (dict, list)))
    return found


def parse_careers_page(html: str | None, *, now: datetime,
                       page_url: str | None = None) -> list[JobPost]:
    """schema.org JobPosting nodes in `html`, which the CALLER fetched. A node
    with no usable `datePosted` is returned with the basis "none": it says a
    vacancy is listed and nothing about when, so it is never fresh."""
    now = _aware(now)
    posts: list[JobPost] = []
    for text in _markup(html).scripts:
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            continue
        for node in _postings(data):
            posted = _date(node.get("datePosted"))
            through = _date(node.get("validThrough"))
            posts.append(JobPost(
                title=_title(node.get("title")), posted_at=posted,
                date_basis=BASIS_EMPLOYER if posted else BASIS_NONE,
                source=SOURCE_CAREERS_PAGE,
                still_open=None if through is None else through >= now,
                valid_through=through, url=_https(page_url)))
            if len(posts) >= MAX_POSTS:
                return posts
    return posts


# --------------------------------------------------------------------------
# Layer 2: free ATS boards, by a token DISCOVERED on the page
# --------------------------------------------------------------------------

# Matched with `fullmatch`. NOT `^...$` with `match`: `$` also matches just
# before a trailing newline, which let "name\n" through and into a URL.
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
#: First path segments (or subdomains) that are the vendor's own, not a customer.
_RESERVED = frozenset({
    "embed", "api", "j", "jobs", "job", "careers", "search", "login", "signup", "www",
    "app", "docs", "help", "support", "blog", "pricing", "about", "status", "static",
    "assets", "cdn", "developers", "partners", "legal", "privacy", "terms",
})


@dataclass(frozen=True)
class BoardRef:
    provider: str
    token: str


@dataclass(frozen=True)
class _Board:
    hosts: tuple[str, ...]           # exact hosts whose first path segment is the token
    url: str                         # the public, unauthenticated board feed
    rows: Callable                   # the answer -> its list of postings
    title: str
    date: str | None                 # None = the date field is not verified
    epoch_ms: bool = False
    link: str | None = None
    subdomain: str | None = None     # token is a subdomain of this host instead


def _under(key: str) -> Callable:
    return lambda data: data.get(key) if isinstance(data, dict) else None


#: The date read from each board is the one the EMPLOYER published the posting
#: on. Greenhouse's `updated_at` is deliberately not read: an edit moves it,
#: which would make a year-old posting look new.
_BOARDS: dict[str, _Board] = {
    "greenhouse": _Board(
        hosts=("boards.greenhouse.io", "job-boards.greenhouse.io"),
        url="https://boards-api.greenhouse.io/v1/boards/{token}/jobs",
        rows=_under("jobs"), title="title", date="first_published", link="absolute_url"),
    "lever": _Board(
        hosts=("jobs.lever.co",), url="https://api.lever.co/v0/postings/{token}?mode=json",
        rows=lambda data: data, title="text", date="createdAt", epoch_ms=True,
        link="hostedUrl"),
    "ashby": _Board(
        hosts=("jobs.ashbyhq.com",),
        url="https://api.ashbyhq.com/posting-api/job-board/{token}",
        rows=_under("jobs"), title="title", date="publishedAt", link="jobUrl"),
    "smartrecruiters": _Board(
        hosts=("careers.smartrecruiters.com", "jobs.smartrecruiters.com"),
        url="https://api.smartrecruiters.com/v1/companies/{token}/postings",
        rows=_under("content"), title="name", date="releasedDate"),
    # The name of Workable's date field could not be verified (its reference
    # page was gone and probing hit the throttle), so none is read: a Workable
    # posting is listed, undated, and therefore never fresh.
    "workable": _Board(
        hosts=("apply.workable.com",),
        url="https://apply.workable.com/api/v1/widget/accounts/{token}?details=true",
        rows=_under("jobs"), title="title", date=None),
    "recruitee": _Board(
        hosts=(), subdomain="recruitee.com", url="https://{token}.recruitee.com/api/offers/",
        rows=_under("offers"), title="title", date="published_at"),
}
#: Every host a token may be discovered on. No excluded site is among them.
BOARD_HOSTS: tuple[str, ...] = tuple(
    host for board in _BOARDS.values() for host in (*board.hosts, board.subdomain) if host)
SOURCES: tuple[str, ...] = (SOURCE_CAREERS_PAGE, *_BOARDS, SOURCE_PREDICTLEADS)


def _token(value) -> str | None:
    if isinstance(value, str) and _TOKEN.fullmatch(value) and value.lower() not in _RESERVED:
        return value
    return None


def _ref(link) -> BoardRef | None:
    if not isinstance(link, str) or len(link) > 500:
        return None
    try:
        parts = urlparse(link.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme != "https" or not host:
        return None
    for provider, board in _BOARDS.items():
        token = None
        if host in board.hosts:
            segments = [s for s in parts.path.split("/") if s]
            if provider == "greenhouse" and segments[:1] == ["embed"]:
                token = _token((parse_qs(parts.query).get("for") or [""])[0])
            elif segments:
                token = _token(segments[0])
        elif board.subdomain and host.endswith("." + board.subdomain):
            token = _token(host[: -len(board.subdomain) - 1])
        if token:
            return BoardRef(provider, token)
    return None


#: The note for a board link that is not shown to be the lead's own.
NOT_THE_LEADS_BOARD = "not_the_leads_board"


def _label(value) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower()) if isinstance(value, str) else ""


def _domain_label(domain) -> str:
    """The first label of the lead's domain, without a leading `www.`."""
    host = domain.strip().lower() if isinstance(domain, str) else ""
    if host.startswith("www."):
        host = host[4:]
    return _label(host.split(".")[0])


def is_leads_board(ref: BoardRef, *, company_name: str | None = None,
                   company_domain: str | None = None) -> bool:
    """Is this discovered board the LEAD'S own? True only when its token

      * spells the lead's company name, by the repo's existing rule for "does
        this label spell this business" (`domain_lookup.names_match`, called
        with the token where a domain goes -- called, not copied); or
      * equals the first label of the lead's domain once both are folded to
        letters and digits ("northwind-example" and northwindexample.example).

    Exact on purpose, as that rule is: half a name, or a name with a word
    added, is not a match. A missed match costs one lead its board; a wrong
    match files another company's vacancies as this lead's. With neither a
    name nor a domain the answer is False: nothing shows whose board it is."""
    token = getattr(ref, "token", None)
    if not isinstance(token, str) or not token:
        return False
    label = _domain_label(company_domain)
    if label and label == _label(token):
        return True
    if isinstance(company_name, str) and company_name.strip():
        from app.services import domain_lookup  # noqa: PLC0415 -- pulls the ORM in

        return domain_lookup.names_match(company_name, None, token) is True
    return False


def discover_boards(html: str | None, page_url: str | None = None, *,
                    company_name: str | None = None, company_domain: str | None = None,
                    skipped: list[str] | None = None) -> list[BoardRef]:
    """Board tokens the careers page itself links to AND that are the lead's
    own (`is_leads_board`), in page order, at most `MAX_BOARDS`. The ONLY way
    a token is made: the company name and domain are used to check a token the
    page gave, never to make one, and `BoardReader.read` accepts nothing this
    would not have produced.

    A board link that is not shown to be the lead's is left out and, when the
    caller hands in `skipped`, noted there once per provider as
    "<provider>:not_the_leads_board" -- the provider's name only, never the
    token, which is the page's text. With no `company_name` and no
    `company_domain` every board is left out: a page that links a supplier's
    board must not make that supplier's vacancies this lead's."""
    refs: list[BoardRef] = []
    seen: list[BoardRef] = []
    for link in (page_url, *_markup(html).links):
        ref = _ref(link)
        if ref is None or ref in seen:
            continue
        seen.append(ref)
        if not is_leads_board(ref, company_name=company_name, company_domain=company_domain):
            note = f"{ref.provider}:{NOT_THE_LEADS_BOARD}"
            if skipped is not None and note not in skipped:
                skipped.append(note)
            continue
        refs.append(ref)
        if len(refs) >= MAX_BOARDS:
            break
    return refs


class BoardUnavailable(Exception):
    """One board could not be read. `reason` is coarse and holds no page text."""

    def __init__(self, provider: str, reason: str):
        self.provider, self.reason = provider, reason
        super().__init__(f"{provider}: {reason}")


class _BoardHttp(BaseHttpAdapter):
    """The repo's HTTP layer (breaker, cache, one log line per call) for one
    board vendor. ONE attempt, never a retry: a board that answers 429 or 404
    is left alone until the next lead that links to it."""

    def __init__(self, provider: str, base_url: str, **kwargs):
        self.provider = provider
        self.base_url = base_url
        super().__init__(max_retries=1, **kwargs)


def _failure(exc: Exception) -> str:
    if isinstance(exc, CircuitOpenError):      # M-90: not an ExternalAPIError
        return "paused"
    if isinstance(exc, RateLimitExceeded) or getattr(exc, "status", None) == 429:
        return "rate_limited"
    if getattr(exc, "status", None) == 404:
        return "not_found"
    if isinstance(exc, ExternalAPIError):
        return "error"
    if type(exc).__name__ == "InvalidURL":     # the client could not build the address
        return "bad_url"
    return "bad_answer"


class BoardReader:
    """Reads a discovered board. The vendor hosts are fixed in `_BOARDS`; the
    only caller-influenced part of a URL is a token that matched `_TOKEN`."""

    def __init__(self, *, redis=None, http=None, sleep=None):
        self._kwargs = {"redis": redis, "http": http, **({"sleep": sleep} if sleep else {})}
        self._adapters: dict[str, _BoardHttp] = {}

    def _adapter(self, provider: str, url: str) -> _BoardHttp:
        if provider not in self._adapters:
            parts = urlparse(url)
            self._adapters[provider] = _BoardHttp(
                f"{provider}_board", f"{parts.scheme}://{parts.netloc}", **self._kwargs)
        return self._adapters[provider]

    def read(self, ref: BoardRef, *, now: datetime) -> list[JobPost]:
        _aware(now)
        board = _BOARDS.get(getattr(ref, "provider", None))
        token = _token(getattr(ref, "token", None))
        if board is None or token is None:
            raise BoardUnavailable(str(getattr(ref, "provider", ""))[:30], "not_discovered")
        url = board.url.format(token=token)
        try:
            data = self._adapter(ref.provider, url).call(
                "GET", url, cache_ttl=BOARD_CACHE_SECONDS, cost_units=0)
        except SoftTimeLimitExceeded:
            raise                       # the task's own deadline is not a board failure
        except Exception as exc:  # noqa: BLE001 -- ANY failure is a note, never a crash
            # Includes the HTTP client refusing to BUILD the URL, which is
            # none of the plumbing errors. The class name only: an error's
            # text can carry the URL, and the URL carries the page's token.
            reason = _failure(exc)
            logger.warning("job_posts_board_unavailable", provider=ref.provider, reason=reason,
                           error=type(exc).__name__)
            raise BoardUnavailable(ref.provider, reason) from None
        rows = board.rows(data)
        posts: list[JobPost] = []
        for row in rows[:MAX_POSTS] if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            posted = _date(row.get(board.date), epoch_ms=board.epoch_ms) if board.date else None
            listed = row.get("isListed") if ref.provider == "ashby" else True
            posts.append(JobPost(
                title=_title(row.get(board.title)), posted_at=posted,
                date_basis=BASIS_EMPLOYER if posted else BASIS_NONE, source=ref.provider,
                # The feed is the vendor's list of live postings; Ashby alone
                # also returns unlisted ones and says so per row.
                still_open=listed if isinstance(listed, bool) else None,
                url=_https(row.get(board.link), BOARD_HOSTS) if board.link else None))
        return posts


# --------------------------------------------------------------------------
# Layer 3: the paid, domain-keyed adapter. Present, disabled, and refusing.
# --------------------------------------------------------------------------

#: One lookup is one credit. A credit costs $0.04 at the smallest top-up and
#: less at larger ones; the dearest price is the one checked, so the check can
#: only err towards refusing.
PREDICTLEADS_USD_PER_LOOKUP = 0.04
_DOMAIN = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class PaidLookupRefused(Exception):
    """The paid layer declined BEFORE any call. `reason` is one of: disabled,
    bad_domain, no_credentials, no_spend_check, spend_refused."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def fits_budget(*, spent_usd, cost_usd, budget_usd) -> bool:
    """Whether one more paid lookup stays inside this layer's monthly budget.
    Anything that is not a plain finite number refuses, a budget of nothing
    refuses everything, and a budget above the owner's total cap is refused as
    a mistake rather than honoured. The caller supplies `spent_usd`: nothing in
    this module keeps a ledger."""
    spent, cost, budget = _number(spent_usd), _number(cost_usd), _number(budget_usd)
    if spent is None or cost is None or budget is None:
        return False
    if spent < 0 or cost <= 0 or not 0 < budget <= OWNER_MONTHLY_CAP_USD:
        return False
    return spent + cost <= budget + 1e-9


def _credentials() -> tuple[str, str] | None:
    key = getattr(settings, "predictleads_api_key", "") or ""
    token = getattr(settings, "predictleads_api_token", "") or ""
    return (key, token) if key and token else None


class PredictLeadsSource(BaseHttpAdapter):
    """`GET /v3/companies/{domain}/job_openings`. NOT verified against the live
    service: no call has ever been made (R-S6), and the header names and the
    response envelope below are from the vendor's reference, not a recording.

    Two facts about what it returns, both easy to get wrong:
      * `status` is "closed" or null, and null means "no closure keyword was
        found on the page", NOT "open". So `still_open` is False or None here
        and never True.
      * `posted_at` is usually null. The date that is reliable is
        `first_seen_at` -- when the vendor's crawler first saw the posting --
        and a post dated that way says so: `BASIS_VENDOR`.
    """

    provider = SOURCE_PREDICTLEADS
    base_url = "https://predictleads.com/api/v3"

    def __init__(self, *, enabled: bool | None = None, **kwargs):
        chosen = getattr(settings, PAID_FLAG, PAID_FLAG_DEFAULT) if enabled is None else enabled
        self.enabled = chosen is True       # only the boolean, never a truthy value
        # One attempt: the vendor bills per answer, and a retried call may be
        # an answer paid for twice.
        super().__init__(max_retries=1, **kwargs)

    def _auth(self) -> dict:
        key, token = _credentials() or ("", "")
        return {"headers": {"X-Api-Key": key, "X-Api-Token": token}}

    def lookup(self, domain: str | None, *, now: datetime,
               spend_check: Callable[[float], bool] | None,
               window_days: int = WINDOW_DAYS) -> list[JobPost]:
        now = _aware(now)
        if not self.enabled:
            raise PaidLookupRefused("disabled")
        host = domain.strip().lower() if isinstance(domain, str) else ""
        if not _DOMAIN.match(host):
            raise PaidLookupRefused("bad_domain")
        if _credentials() is None:
            raise PaidLookupRefused("no_credentials")
        if spend_check is None:
            raise PaidLookupRefused("no_spend_check")
        try:
            allowed = spend_check(PREDICTLEADS_USD_PER_LOOKUP) is True
        except Exception:  # noqa: BLE001 - a spend check that breaks has not passed
            allowed = False
        if not allowed:
            raise PaidLookupRefused("spend_refused")

        url = f"{self.base_url}/companies/{host}/job_openings"
        since = (now - timedelta(days=window_days)).date().isoformat()
        data = self.call("GET", url, params={"first_seen_at_from": since},
                         cache_ttl=PAID_CACHE_SECONDS, cost_units=1)
        rows = data.get("data") if isinstance(data, dict) else None
        posts: list[JobPost] = []
        for row in rows[:MAX_POSTS] if isinstance(rows, list) else []:
            fields = row.get("attributes") if isinstance(row, dict) else None
            fields = fields if isinstance(fields, dict) else row
            if not isinstance(fields, dict):
                continue
            employer = _date(fields.get("posted_at"))
            seen = _date(fields.get("first_seen_at"))
            posted = employer or seen
            basis = BASIS_EMPLOYER if employer else BASIS_VENDOR if seen else BASIS_NONE
            posts.append(JobPost(
                title=_title(fields.get("title")), posted_at=posted, date_basis=basis,
                source=SOURCE_PREDICTLEADS,
                still_open=False if fields.get("status") == "closed" else None,
                url=_https(fields.get("url"))))
        return posts


# --------------------------------------------------------------------------
# The three layers together
# --------------------------------------------------------------------------


def _result(posts: list[JobPost], layers: list[str], notes: list[str], reason: str) -> JobPostResult:
    dated = any(_dated(post) for post in posts)
    return JobPostResult(status=STATUS_DATED if dated else STATUS_UNDATED,
                         reason="" if dated else reason, posts=tuple(posts),
                         layers=tuple(layers), notes=tuple(notes))


def check(*, company_domain: str | None, careers_html: str | None, now: datetime,
          careers_url: str | None = None, boards: BoardReader | None = None,
          paid: PredictLeadsSource | None = None,
          spend_check: Callable[[float], bool] | None = None,
          company_name: str | None = None) -> JobPostResult:
    """Job posts for one lead. Never raises for a source that failed: a lead
    always gets an answer, and what went wrong is a note.

    `careers_html` is markup the caller already fetched through safe_fetch
    (None = the lead has no careers page we could read). `boards` and `paid`
    are the two network layers; leaving either out leaves that layer unrun.

    `company_name` (the lead's company) and `company_domain` are what a
    discovered board is checked against (`is_leads_board`). A board link that
    matches neither is not asked and is a note; pass the name, or a lead whose
    board token spells its name rather than its domain loses that layer.
    """
    now = _aware(now)
    domain = company_domain.strip() if isinstance(company_domain, str) else ""
    if not domain and not careers_html:
        return JobPostResult(STATUS_SKIPPED, "no_company", (), (), ())

    posts: list[JobPost] = []
    layers: list[str] = []
    notes: list[str] = []
    reason = "no_careers_page"

    if careers_html:
        layers.append(LAYER_CAREERS_PAGE)
        reason = "no_dated_posting"
        posts.extend(parse_careers_page(careers_html, now=now, page_url=careers_url))
        if any(_dated(post) for post in posts):
            return _result(posts, layers, notes, reason)

        refs = (discover_boards(careers_html, careers_url, company_name=company_name,
                                company_domain=domain, skipped=notes)
                if boards is not None else [])
        if refs:
            layers.append(LAYER_BOARDS)
        for ref in refs:
            try:
                posts.extend(boards.read(ref, now=now))
            except BoardUnavailable as exc:
                notes.append(f"{exc.provider}:{exc.reason}")
        if any(_dated(post) for post in posts):
            return _result(posts, layers, notes, reason)

    if paid is not None and domain:
        try:
            found = paid.lookup(domain, now=now, spend_check=spend_check)
        except PaidLookupRefused as exc:
            notes.append(f"{SOURCE_PREDICTLEADS}:{exc.reason}")
        except (ExternalAPIError, CircuitOpenError, ValueError) as exc:
            layers.append(LAYER_PAID)
            notes.append(f"{SOURCE_PREDICTLEADS}:{_failure(exc)}")
        else:
            layers.append(LAYER_PAID)
            posts.extend(found)
    return _result(posts, layers, notes, reason)
