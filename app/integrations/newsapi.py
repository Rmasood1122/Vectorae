"""NewsAPI — recent news about ONE company (Feature Group 2's outreach hook).

The company-name problem, and what is done about it: "Apex", "Summit" and
"Acme" are in thousands of headlines that are not about the lead's company.
An outreach email that congratulates someone on another company's funding
round is worse than no hook. So:

  * the query is the exact phrase, quoted, matched in title/description only;
  * an article is kept only when the company name appears in its TITLE or
    DESCRIPTION, not merely somewhere in a body we never see;
  * only the last 30 days count.

PRECISION (GAP-LV-05). A lead whose company read "GGES" was served
"gges 0.0.12 — Geography and Environmental Science" — a PyPI release page —
as that prospect's news. The name matched, the date was recent, and nothing
else was checked. Three rules now stand between a name match and a hook:

  * SOURCE. Package registries and code hosts publish one page per release,
    titled with a bare project name. They are excluded at the query
    (NewsAPI's excludeDomains) AND again locally: the parameter is advisory,
    and aggregators re-publish those pages under their own host.
  * SHAPE. A title that is a name followed by a version ("gges 0.0.12"), or
    that reads as a changelog / release note, is not news about a company.
  * NAME. A company whose name collapses to fewer than MIN_CORE_CHARS
    characters once legal suffixes are dropped is too ambiguous to match on
    at all — the same threshold app/services/signal_radar.py applies before
    it will cite a headline — and a SINGLE-WORD name must be named in the
    TITLE, not only in the description, where a passing mention is cheap.

It still cannot rule out a same-name company, which is why the prompt tells
the model to reference the news only if it plausibly concerns the lead.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import httpx

NEWSAPI_URL = "https://newsapi.org/v2/everything"
WINDOW_DAYS = 30

#: Shortest a company name may be, once legal suffixes are dropped, before a
#: headline match means anything. Mirrors signal_radar's own refusal: "Arc"
#: is in too many headlines to mean this company.
MIN_CORE_CHARS = 4

#: Hosts that publish a page per software release, per package or per commit.
#: A match there is a project name, not a company in the news. Suffix-matched,
#: so "files.pythonhosted.org" is covered by "pythonhosted.org".
NON_NEWS_HOSTS = frozenset({
    "pypi.org", "pythonhosted.org", "npmjs.com", "npmjs.org", "yarnpkg.com",
    "crates.io", "rubygems.org", "packagist.org", "nuget.org", "pkg.go.dev",
    "anaconda.org", "cran.r-project.org", "metacpan.org", "hex.pm",
    "github.com", "github.io", "gitlab.com", "bitbucket.org", "codeberg.org",
    "sourceforge.net", "launchpad.net", "savannah.gnu.org",
    "readthedocs.io", "readthedocs.org", "rtfd.io",
    "hub.docker.com", "quay.io", "mvnrepository.com", "maven.apache.org",
    "libraries.io", "snyk.io", "openhub.net", "repology.org",
})

#: A title shaped like a release listing: a name (or names) then a version.
#: "gges 0.0.12", "acme-sdk v2.1.0-rc1", "Foo Bar 1.2".
_VERSION_TITLE = re.compile(
    r"^\s*[\w.\-/@]+(?:\s+[\w.\-/@]+){0,3}\s+v?\d+\.\d+(?:\.\d+)*"
    r"(?:[-+.][0-9A-Za-z.\-]+)?\s*$")

#: Release-engineering vocabulary. A headline carrying one of these is about
#: a software artifact's publication, whoever published it.
_RELEASE_WORDS = re.compile(
    r"\b(release notes?|changelog|change log|patch notes?|"
    r"pre-?release|release candidate|nightly build|"
    r"pypi|npm package|crates\.io|rubygems|maven central|nuget|"
    r"version bump|bumps? version|dependency update|merge request|pull request)\b",
    re.I)


class NewsUnavailable(Exception):
    pass


def _http() -> httpx.Client:
    """Factory tests monkeypatch."""
    return httpx.Client(timeout=15.0)


def company_core(company: str | None) -> str:
    """`company` with legal suffixes and punctuation dropped, for matching.

    Delegates to signal_radar so one definition decides what "the same
    company" means for both the ingest filter here and the citation gate
    there; a second copy would drift and the two would disagree about
    whether a headline is about this lead.
    """
    from app.services.signal_radar import normalise_company  # noqa: PLC0415

    return normalise_company(company)


def name_is_matchable(company: str | None) -> bool:
    """False when the name is too short/generic for a match to mean anything."""
    return len(company_core(company).replace(" ", "")) >= MIN_CORE_CHARS


def mentions(company: str, *texts: str | None) -> bool:
    name = re.escape(company.strip())
    pattern = re.compile(rf"(?<![A-Za-z0-9]){name}(?![A-Za-z0-9])", re.I)
    return any(pattern.search(t or "") for t in texts)


def host_of(url: str | None) -> str:
    """The lowercase host of `url`, without credentials, port or a www. prefix."""
    match = re.match(r"^\s*[A-Za-z][A-Za-z0-9+.\-]*://(?:[^/@\s]*@)?([^/:?#\s]+)",
                     str(url or ""))
    if not match:
        return ""
    host = match.group(1).lower().rstrip(".")
    return host.removeprefix("www.")


def is_non_news_host(url: str | None) -> bool:
    """True when `url` is on a package registry or code host (or a subdomain)."""
    host = host_of(url)
    if not host:
        return False
    return any(host == bad or host.endswith("." + bad) for bad in NON_NEWS_HOSTS)


def looks_like_a_release(title: str | None, summary: str | None = None) -> bool:
    """True when the headline is a software release, not company news."""
    text = " ".join((title or "").split())
    if not text:
        return False
    if _VERSION_TITLE.match(text):
        return True
    return bool(_RELEASE_WORDS.search(text) or _RELEASE_WORDS.search(summary or ""))


def is_about_company(company: str, title: str | None, summary: str | None,
                     url: str | None) -> bool:
    """Whether this article may be offered as news about `company`.

    Order matters only for cost: every check is cheap, and all must pass.
    """
    if not title or not name_is_matchable(company):
        return False
    if is_non_news_host(url) or looks_like_a_release(title, summary):
        return False
    # A single-word name is cheap to say in passing. Require the title.
    if " " not in company_core(company).strip():
        return mentions(company, title)
    return mentions(company, title, summary)


def fetch_company_news(api_key: str, company: str,
                       now: datetime | None = None, limit: int = 3) -> list[dict]:
    """Up to `limit` articles from the last 30 days that are about the company.

    Returns [] for a name too short or generic to match on, rather than
    guessing: no hook is better than another company's news.
    """
    now = now or datetime.now(timezone.utc)
    company = (company or "").strip()
    if len(company) < 2 or not name_is_matchable(company):
        return []
    params = {
        "q": f'"{company}"',
        # Body matches are what made "a passing mention" look like news.
        "searchIn": "title,description",
        "excludeDomains": ",".join(sorted(NON_NEWS_HOSTS)),
        "from": (now - timedelta(days=WINDOW_DAYS)).date().isoformat(),
        "sortBy": "publishedAt",
        "language": "en",
        "pageSize": 20,
    }
    with _http() as client:
        resp = client.get(NEWSAPI_URL, params=params, headers={"X-Api-Key": api_key})
    if resp.status_code >= 400:
        raise NewsUnavailable(f"newsapi HTTP {resp.status_code}: {resp.text[:200]}")
    data = resp.json() or {}
    if data.get("status") == "error":
        raise NewsUnavailable(f"newsapi: {data.get('message')}")

    out = []
    cutoff = now - timedelta(days=WINDOW_DAYS)
    for article in data.get("articles") or []:
        title, description = article.get("title"), article.get("description")
        if not is_about_company(company, title, description, article.get("url")):
            continue
        published = article.get("publishedAt")
        try:
            when = datetime.fromisoformat(str(published).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if when < cutoff:
            continue
        out.append({
            "headline": str(title)[:300],
            "summary": str(description or "")[:600],
            "url": article.get("url"),
            "source": (article.get("source") or {}).get("name"),
            "published_at": when.isoformat(),
        })
        if len(out) >= limit:
            break
    return out
