"""Private LinkedIn network: parse an export, segment it, match it to products.

PRIVACY BOUNDARY (do not weaken without a reviewed decision)
  * A connection belongs to the account that uploaded it and is only ever read
    back for that account. Nothing here, or in app/api/linkedin_network.py,
    reads another account's connections. A shared pool of third parties'
    personal data was deliberately not built.
  * Email addresses and phone numbers in the export are discarded at parse
    time. The parsed type has no field for them.
  * Analysis is rule-based and offline. It calls no model, so a weekly refresh
    costs nothing and cannot send anyone's data to a third party.

LinkedIn offers no API for a member's connections, so new people only arrive
when the member uploads a fresh export ("Get a copy of your data"). The weekly
job re-scores what is already stored.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.plans import PLANS
from app.db.models import (
    LeadBatch, LinkedInConnection, LinkedInConnectionMatch, LinkedInImport,
    Product, Strategy, User,
)

__all__ = [
    "MAX_BYTES", "MAX_ROWS", "MATCH_THRESHOLD", "STALE_AFTER_DAYS",
    "NetworkImportError", "ParsedConnection", "ParseResult",
    "parse_connections_csv", "import_connections", "analyze_user",
    "erase_user_network", "refresh_all", "is_eligible", "seniority", "function_of",
    "convert_connections_to_leads", "icp_basis", "MATCHABLE_ICP_KEYS",
]

MAX_BYTES = 5_000_000
# LinkedIn caps a member at 30,000 1st-degree connections, so a full export of
# any account fits. (It was 20,000, which refused large accounts' exports.)
MAX_ROWS = 30_000
MATCH_THRESHOLD = 30
MAX_MATCHES_PER_PRODUCT = 500
STALE_AFTER_DAYS = 7


class NetworkImportError(ValueError):
    """The uploaded file cannot be used. The message is user-facing."""


@dataclass(frozen=True)
class ParsedConnection:
    full_name: str
    company: str | None
    position: str | None
    profile_url: str | None
    connected_on: date | None
    dedupe_key: str
    # PRIVACY: Email field exists but is ALWAYS None. Email addresses are
    # discarded at parse time per published policy (help-center/11-linkedin.md:104).
    email: str | None = None


@dataclass
class ParseResult:
    rows: list[ParsedConnection] = field(default_factory=list)
    skipped: int = 0
    rows_in_file: int = 0


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------


def _clean(value: str | None, limit: int) -> str | None:
    value = (value or "").strip()
    return value[:limit] or None


def _dedupe_key(name: str, company: str | None, url: str | None) -> str:
    if url:
        basis = url.lower().split("?")[0].rstrip("/")
    else:
        basis = f"{name}|{company or ''}".lower()
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]


def _parse_date(raw: str | None) -> date | None:
    raw = (raw or "").strip()
    for fmt in ("%d %b %Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def parse_connections_csv(text: str, include_emails: bool = False) -> ParseResult:
    """Parse LinkedIn's Connections.csv. It starts with a few lines of "Notes:"
    before the real header, which are skipped.

    Args:
        text: CSV file contents
        include_emails: Deprecated. Email addresses are always discarded for privacy.
    """
    lines = text.lstrip("﻿").splitlines()
    start = next((i for i, ln in enumerate(lines)
                  if ln.strip().lower().startswith("first name")), None)
    if start is None:
        raise NetworkImportError(
            "This does not look like LinkedIn's Connections.csv "
            "(no 'First Name' header found).")
    reader = csv.DictReader(io.StringIO("\n".join(lines[start:])))
    header = {(h or "").strip().lower(): h for h in (reader.fieldnames or [])}
    if "first name" not in header or "last name" not in header:
        raise NetworkImportError("The file is missing the First Name / Last Name columns.")

    def col(row: dict, name: str) -> str | None:
        key = header.get(name)
        return row.get(key) if key else None

    result = ParseResult()
    seen: set[str] = set()
    for row in reader:
        result.rows_in_file += 1
        if result.rows_in_file > MAX_ROWS:
            raise NetworkImportError(
                f"The file has more than {MAX_ROWS:,} connections. Split it and upload in parts.")
        name = " ".join(filter(None, [(col(row, "first name") or "").strip(),
                                      (col(row, "last name") or "").strip()]))
        if not name:
            result.skipped += 1
            continue
        company = _clean(col(row, "company"), 300)
        url = _clean(col(row, "url"), 500)
        key = _dedupe_key(name, company, url)
        if key in seen:
            continue
        seen.add(key)
        # Email addresses are always discarded for privacy (not stored or parsed)
        result.rows.append(ParsedConnection(
            full_name=name[:300], company=company,
            position=_clean(col(row, "position"), 300), profile_url=url,
            connected_on=_parse_date(col(row, "connected on")), dedupe_key=key))
    return result


# --------------------------------------------------------------------------
# Segmentation
# --------------------------------------------------------------------------

_FOUNDER = re.compile(r"\b(founder|co-?founder|owner|proprietor|partner|principal)\b")
_CLEVEL = re.compile(r"\b(chief|ceo|cfo|coo|cto|cmo|cio|ciso|president|managing director)\b")
_VP = re.compile(r"\b(vp|vice president|svp|evp|director|head of)\b")
_MANAGER = re.compile(r"\b(manager|supervisor|team lead|lead)\b")

_FUNCTIONS = [
    ("Leadership", re.compile(r"\b(founder|co-?founder|owner|proprietor|ceo|chief executive|"
                              r"president|managing director)\b")),
    ("Sales", re.compile(r"\b(sales|business development|account executive|revenue)\b")),
    ("Marketing", re.compile(r"\b(marketing|growth|brand|seo|content)\b")),
    ("Operations", re.compile(r"\b(operations|ops|supply chain|logistics|facilities)\b")),
    ("Engineering", re.compile(r"\b(engineer|developer|software|technology|cto|data|it)\b")),
    ("Finance", re.compile(r"\b(finance|accounting|cfo|controller)\b")),
    ("People", re.compile(r"\b(hr|human resources|talent|recruit|people)\b")),
    ("Product", re.compile(r"\b(product)\b")),
]

_SENIORITY_WEIGHT = {
    "Founder / owner": 25, "C-level": 25, "VP / Director": 20, "Manager": 10,
    "Individual contributor": 0, "Unknown": 0,
}


def seniority(title: str | None) -> str:
    if not title or not title.strip():
        return "Unknown"
    t = title.lower()
    if _FOUNDER.search(t):
        return "Founder / owner"
    if _CLEVEL.search(t):
        return "C-level"
    if _VP.search(t):
        return "VP / Director"
    if _MANAGER.search(t):
        return "Manager"
    return "Individual contributor"


def function_of(title: str | None) -> str:
    t = (title or "").lower()
    for name, pattern in _FUNCTIONS:
        if pattern.search(t):
            return name
    return "Other"


# --------------------------------------------------------------------------
# Matching
# --------------------------------------------------------------------------

_STOP = frozenset("""a an and the for with that this from your you our their into onto
over under are was were has have had not but can will all any more most than then
to of in on at by as or its it be is we us who whom which what when where how very
local companies company services service solutions system systems""".split())


def _tokens(text: str | None) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (text or "").lower())
            if len(t) >= 3 and t not in _STOP}


@dataclass
class _Profile:
    titles: list[set[str]]
    keywords: set[str]
    from_strategy: bool
    #: ICP keys that fed the score, and keys that are set but cannot apply to a
    #: connection. Defaulted so the two positional constructions above and
    #: `email_network`'s use of `icp_profile` keep working unchanged.
    used_keys: tuple[str, ...] = ()
    ignored_keys: tuple[str, ...] = ()


def _latest_icp(db: Session, product: Product) -> dict | None:
    """The ICP to match this product's connections against, newest strategy first.

    GAP-LI-07: this read `LeadBatch.icp_criteria_json` of the newest batch of any
    strategy on the product, and NOTHING else -- so the ICP a user edits
    (`pattern_inputs_json['icp_override']`, written by `update_icp`) reached the
    matcher only once a new lead search happened to be run, and until then
    editing the ICP changed nobody. Per strategy the order is now the human's
    explicit override first, then `pipeline_run.known_icp` (autopilot's cached
    criteria, then the newest batch carrying any, then the ICP stored on the
    strategy row). Still no model call, so the weekly refresh stays free.

    Matches are keyed on the PRODUCT, not the strategy, so two strategies on one
    product still collapse into one match set -- newest strategy wins rather
    than newest batch. That is reported, not fixed here (R-C1): splitting it
    needs `strategy_id` on `linkedin_connection_matches`, i.e. a migration.
    """
    from app.services import icp_extraction, pipeline_run  # noqa: PLC0415
    from app.workers.lead_tasks import has_search_criteria  # noqa: PLC0415

    strategies = db.execute(
        select(Strategy).where(Strategy.product_id == product.id)
        .order_by(Strategy.created_at.desc(), Strategy.id)
    ).scalars().all()
    for strategy in strategies:
        override = icp_extraction.icp_override(strategy)
        if has_search_criteria(override):
            return dict(override)
        known = pipeline_run.known_icp(db, strategy.id)
        if has_search_criteria(known):
            return dict(known)
    return None


#: The ICP keys `_score` can act on. `locations` and `company_size_ranges` are
#: NOT here and cannot be: a `LinkedInConnection` carries only full_name,
#: company, position and profile_url -- no location, industry or headcount --
#: and LinkedIn's Connections.csv has no such column to read. They are reported
#: as ignored rather than dropped in silence (GAP-LI-11), so a screen cannot
#: imply a location filter applied when none could.
MATCHABLE_ICP_KEYS = ("titles", "industries", "keywords")
IGNORED_ICP_REASON = (
    "A LinkedIn connection carries only a name, company, job title and profile "
    "link, so these cannot be matched against your connections. They still "
    "apply to lead sourcing."
)


def _profile(db: Session, product: Product) -> _Profile:
    icp = _latest_icp(db, product) or {}
    titles = [t for t in (_tokens(x) for x in icp.get("titles") or []) if t]
    words: set[str] = set()
    for key in ("industries", "keywords"):
        for item in icp.get(key) or []:
            words |= _tokens(item)
    used = tuple(k for k in MATCHABLE_ICP_KEYS if icp.get(k))
    ignored = tuple(k for k in icp if k not in MATCHABLE_ICP_KEYS and icp.get(k))
    if titles or words:
        return _Profile(titles, words, True, used, ignored)
    # No usable ICP: fall back to the product's own words. Nothing was used, and
    # `from_strategy=False` is what says so.
    return _Profile([], _tokens(f"{product.name} {product.description}"), False,
                    (), ignored)


def icp_basis(db: Session, product: Product) -> dict:
    """What this product's connection matching is actually keyed on.

    `from_strategy` False means no ICP yielded anything and matching fell back
    to tokens of the product name and description -- which is not ICP-driven at
    all, and nothing used to say so. `ignored` names ICP keys that are set but
    cannot apply to a connection (GAP-LI-11). No model call.
    """
    profile = _profile(db, product)
    return {
        "from_strategy": profile.from_strategy,
        "used": list(profile.used_keys),
        "ignored": list(profile.ignored_keys),
        "ignored_reason": IGNORED_ICP_REASON if profile.ignored_keys else "",
    }


def _score(profile: _Profile, position: str | None, company: str | None):
    pos_tokens = _tokens(position)
    reasons: list[str] = []
    content = 0

    best = 0.0
    best_title = ""
    for title in profile.titles:
        ratio = len(title & pos_tokens) / len(title)
        if ratio > best:
            best, best_title = ratio, " ".join(sorted(title))
    if best > 0:
        pts = round(45 * best)
        content += pts
        reasons.append(f"Role matches a target title ({best_title})")

    haystack = _tokens(position) | _tokens(company)
    hits = sorted(profile.keywords & haystack)
    if hits:
        content += min(40, 12 * len(hits))
        reasons.append("Company or role mentions " + ", ".join(hits[:4]))

    if content == 0:
        return 0, reasons
    level = seniority(position)
    bonus = _SENIORITY_WEIGHT[level]
    if bonus:
        reasons.append(f"Decision-maker level: {level}")
    return min(100, content + bonus), reasons


#: Shared with the email network (app/services/email_network.py), which scores
#: a contact's title / company against the same product ICP. Aliases only: the
#: LinkedIn behaviour is exactly the functions above.
icp_profile = _profile
icp_score = _score


def analyze_user(db: Session, user: User) -> dict:
    """Re-score the user's OWN connections against the user's OWN products."""
    now = datetime.now(timezone.utc)
    products = db.execute(select(Product).where(Product.user_id == user.id)).scalars().all()
    connections = db.execute(
        select(LinkedInConnection).where(LinkedInConnection.user_id == user.id)
    ).scalars().all()
    db.execute(delete(LinkedInConnectionMatch)
               .where(LinkedInConnectionMatch.user_id == user.id))
    created = 0
    for product in products:
        profile = _profile(db, product)
        scored = []
        for c in connections:
            score, reasons = _score(profile, c.position, c.company)
            if score >= MATCH_THRESHOLD:
                scored.append((score, c, reasons))
        scored.sort(key=lambda x: (-x[0], x[1].full_name))
        for score, c, reasons in scored[:MAX_MATCHES_PER_PRODUCT]:
            db.add(LinkedInConnectionMatch(
                user_id=user.id, connection_id=c.id, product_id=product.id,
                score=score, reasons_json=reasons, analyzed_at=now,
                segment=f"{seniority(c.position)} - {function_of(c.position)}"))
            created += 1
    db.commit()
    return {"products": len(products), "connections": len(connections), "matches": created}


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------


def import_connections(db: Session, user: User, parsed: ParseResult) -> dict:
    existing = set(db.execute(
        select(LinkedInConnection.dedupe_key).where(LinkedInConnection.user_id == user.id)
    ).scalars())
    added = duplicates = 0
    # Email addresses are always discarded for privacy (never stored, always NULL)
    for row in parsed.rows:
        if row.dedupe_key in existing:
            duplicates += 1
            continue
        existing.add(row.dedupe_key)
        db.add(LinkedInConnection(
            user_id=user.id, dedupe_key=row.dedupe_key, full_name=row.full_name,
            company=row.company, position=row.position, profile_url=row.profile_url,
            connected_on=row.connected_on, email=None))  # Always NULL (privacy constraint)
        added += 1
    db.add(LinkedInImport(user_id=user.id, rows_in_file=parsed.rows_in_file,
                          added=added, skipped=parsed.skipped))
    db.commit()
    total = db.execute(select(func.count(LinkedInConnection.id))
                       .where(LinkedInConnection.user_id == user.id)).scalar_one()
    return {"added": added, "skipped": parsed.skipped, "duplicates": duplicates,
            "total": total}


def erase_user_network(db: Session, user: User) -> dict:
    from app.db.models import LinkedInNetworkMessage  # noqa: PLC0415

    db.execute(delete(LinkedInNetworkMessage).where(LinkedInNetworkMessage.user_id == user.id))
    matches = db.execute(delete(LinkedInConnectionMatch)
                         .where(LinkedInConnectionMatch.user_id == user.id)).rowcount
    conns = db.execute(delete(LinkedInConnection)
                       .where(LinkedInConnection.user_id == user.id)).rowcount
    db.execute(delete(LinkedInImport).where(LinkedInImport.user_id == user.id))
    db.commit()
    return {"deleted_connections": conns, "deleted_matches": matches}


# --------------------------------------------------------------------------
# Plan + weekly refresh
# --------------------------------------------------------------------------


def is_eligible(user: User) -> bool:
    plan = getattr(user.plan, "value", user.plan) or "free"
    return bool(PLANS.get(plan, PLANS["free"]).get("linkedin_network"))


def needs_new_export(db: Session, user: User) -> bool:
    last = db.execute(select(func.max(LinkedInImport.created_at))
                      .where(LinkedInImport.user_id == user.id)).scalar_one()
    if last is None:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - last > timedelta(days=STALE_AFTER_DAYS)


def refresh_all(db: Session) -> dict:
    """Weekly: re-score stored connections for eligible accounts only."""
    user_ids = db.execute(select(LinkedInConnection.user_id).distinct()).scalars().all()
    done = skipped = 0
    for uid in user_ids:
        user = db.get(User, uid)
        if user is None or user.is_suspended or not is_eligible(user):
            skipped += 1
            continue
        analyze_user(db, user)
        done += 1
    return {"users": done, "skipped_ineligible": skipped}


# --------------------------------------------------------------------------
# Converting connections to leads
# --------------------------------------------------------------------------


def convert_connections_to_leads(
    db: Session, user: User, strategy_id: str, min_score: int = MATCH_THRESHOLD,
    *, max_connections: int | None = None, dry_run: bool = True,
) -> dict:
    """Enrich matched LinkedIn connections and create leads from them.

    The address is never read from the uploaded file -- it is FOUND by Apollo
    and Hunter from the name and company, and the connection row keeps
    `email = None` (app/services/linkedin_connection_enrich.py). Leads land at
    EMAIL_FOUND and go through the ordinary verification stage; nothing is
    sent here.

    `dry_run=True` (the default) spends nothing and reports what would be
    enriched -- both providers bill per lookup.

    Raises ValueError("strategy not found") for a strategy that is not this
    user's, which the route answers as 404 (R-C4: existence is not inferable).
    """
    from uuid import UUID  # noqa: PLC0415

    from app.services import linkedin_connection_enrich as lce  # noqa: PLC0415
    from app.services.email_network_messages import own_strategy  # noqa: PLC0415

    try:
        strategy = own_strategy(db, user, UUID(strategy_id))
    except Exception as exc:
        # Fixed text, not str(exc): ERRORS.md §5 and the AST guard in
        # tests/test_gaps_sweep_2.py forbid building an error out of a
        # caught exception's text in app/services. own_strategy raises
        # MessageError(404) when the strategy is not this caller's; carrying
        # that text into the new error would hand a caught exception's words
        # to the caller, and they are not known to be user-safe (ERRORS.md
        # section 5, guarded by
        # tests/test_gaps_sweep_2.py::TestProviderTextNeverPassesThrough).
        # A fixed string is also the right answer for a tenant miss: it must
        # not reveal whether the id exists on another account (R-C4), and the
        # route turns it into the registered {"error": "not_found"} shape.
        raise ValueError("strategy not found") from exc

    return lce.convert(
        db, user, strategy, min_score=min_score,
        max_connections=max_connections or lce.MAX_CONNECTIONS,
        dry_run=dry_run,
    )
