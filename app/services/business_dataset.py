"""Shared business dataset: an admin imports it ONCE, every strategy filters it.

Spec: docs/features/business-dataset.md.

THE IDEA
An admin gives Vectorae one large business dataset (a public registry such as
Texas TDLR "All Licenses", a CSV export, any JSON API). The rows are
normalised into business_records. From then on, any strategy can source leads
with source="dataset": app/services/dataset_lead_source.py filters the
records by that strategy's ICP criteria (industries / keywords / locations) and
hands them to the normal lead chain -- suppression, guardrails, plan limits,
dedupe, enrichment and email verification all still apply, unchanged.

WHAT THIS MODULE DOES
  * map_columns()  -- works out which source column holds which field, from a
                      list of known aliases (TDLR's own names included). An
                      admin can override any of it.
  * normalise()    -- one source row -> the business_records columns.
  * import_rows()  -- streams any iterable of dict rows in, in chunks, idempotent
                      on (dataset_id, external_key): re-running an import
                      updates rows, never duplicates them.
  * iter_csv / iter_json / iter_socrata -- the three row sources. Socrata
                      pages with $limit/$offset (its default page is 1,000
                      rows, which is the "Default API limit exceeded" warning
                      on data.texas.gov); every page URL passes the SSRF guard.
  * search()       -- the ICP filter the lead source runs.
  * facets()       -- top industries / states / cities, so a person can see
                      what the data actually contains before targeting it.

BUSINESSES ONLY by default (require_business=True): Vectorae is B2B, and a
licence registry also lists individuals (a barber's own licence). A record
without a business name is not matched unless the caller turns that off.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.db.models import BusinessDataset, BusinessRecord, Lead

logger = logging.getLogger(__name__)

SOURCE = "dataset"           # Lead.source / lead source registry key
#: business_records.title and Lead.title are both String(200).
TITLE_LIMIT = 200
CHUNK_SIZE = 1000            # rows per commit during an import
# 2,000 rows a page. Socrata allows 50,000, but parsed in Python a 50,000-row
# page is several hundred MB, and the worker has 512 MB: the first TDLR import
# was OOM-killed on page one (2026-11-09). 2,000 rows is a few MB.
SOCRATA_PAGE_SIZE = 2_000
MAX_PAGES = 10_000           # 20M rows: a runaway guard, not a real limit

# --------------------------------------------------------------------------
# Column mapping
# --------------------------------------------------------------------------

#: field -> source column names, most specific first. Compared after
#: lower-casing and turning spaces/dashes into underscores.
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "external_key": ("license_number", "licence_number", "license_no", "registration_number",
                     "company_number", "ein", "duns", "id", "record_id"),
    "business_name": ("business_name", "company_name", "company", "organization",
                      "organization_name", "dba", "dba_name", "legal_name", "business"),
    "contact_name": ("owner_name", "contact_name", "name", "full_name", "licensee_name",
                     "principal", "owner"),
    # The contact's role. Registry exports rarely carry one; the converters
    # (scripts/tdlr_to_vectorae.py, scripts/cslb_to_vectorae.py) pass on the
    # file's own role text and no longer write "Owner" themselves. A
    # hand-built CSV usually has a column for it. Never guessed when absent.
    "title": ("title", "job_title", "contact_title", "owner_title", "position"),
    "industry": ("license_type", "licence_type", "industry", "category", "naics_description",
                 "sic_description", "business_type", "sector", "license_subtype"),
    "city_state_zip": ("business_address_city_state_zip", "business_city_state_zip",
                       "mailing_address_city_state_zip", "city_state_zip"),
    "city": ("business_city", "city", "town", "locality"),
    "state": ("business_state", "state", "region", "province", "state_code"),
    "county": ("business_county", "county"),
    "postal_code": ("business_zip", "zip", "zip_code", "postal_code", "postcode", "zipcode"),
    "country": ("country", "country_code"),
    # Business phones only (founder decision 2026-12-06). `phone` is the
    # column the licence converters write, after they chose a business line.
    # `contact_phone` was taken until 2026-12-07; it does not say whose phone
    # it is, so it is read only when a column mapping names it.
    "phone": ("business_phone_number", "business_phone", "phone_number", "phone",
              "telephone"),
    "email": ("business_email", "email", "email_address", "contact_email"),
    "domain": ("website", "domain", "url", "web_site", "homepage"),
}
FIELDS = tuple(COLUMN_ALIASES)

_US_STATES: dict[str, str] = {
    "alabama": "al", "alaska": "ak", "arizona": "az", "arkansas": "ar", "california": "ca",
    "colorado": "co", "connecticut": "ct", "delaware": "de", "district of columbia": "dc",
    "florida": "fl", "georgia": "ga", "hawaii": "hi", "idaho": "id", "illinois": "il",
    "indiana": "in", "iowa": "ia", "kansas": "ks", "kentucky": "ky", "louisiana": "la",
    "maine": "me", "maryland": "md", "massachusetts": "ma", "michigan": "mi",
    "minnesota": "mn", "mississippi": "ms", "missouri": "mo", "montana": "mt",
    "nebraska": "ne", "nevada": "nv", "new hampshire": "nh", "new jersey": "nj",
    "new mexico": "nm", "new york": "ny", "north carolina": "nc", "north dakota": "nd",
    "ohio": "oh", "oklahoma": "ok", "oregon": "or", "pennsylvania": "pa",
    "rhode island": "ri", "south carolina": "sc", "south dakota": "sd", "tennessee": "tn",
    "texas": "tx", "utah": "ut", "vermont": "vt", "virginia": "va", "washington": "wa",
    "west virginia": "wv", "wisconsin": "wi", "wyoming": "wy", "puerto rico": "pr",
}
_STATE_CODES = frozenset(_US_STATES.values())
_COUNTRY_WORDS = frozenset({"united states", "usa", "us", "united states of america"})


#: A header is a phone column when it holds one of these as a word, or
#: "phone" anywhere ("HomePhone").
_PHONE_WORDS = frozenset({"phone", "telephone", "tel", "mobile", "cell", "cellular", "ph"})
#: ... and somebody's OWN phone when it also holds one of these anywhere, or
#: one of the short ones as a word. The same lists as
#: scripts/tdlr_to_vectorae.py, which cannot be imported from here (it is a
#: stdlib-only script); tests/test_dataset_importer_phone_columns.py fails
#: when the two disagree.
_PERSONAL_WORDS = ("owner", "personal", "home", "mobile", "cell", "cellular", "residence",
                   "residential", "private", "wireless", "proprietor", "qualifier",
                   "individual", "emergency", "spouse", "husband", "licensee", "principal",
                   "partner", "officer", "member", "applicant", "guardian", "relative",
                   "family", "handy", "responsible")
_PERSONAL_TOKENS = frozenset({"mob", "cel", "hm", "res", "direct", "after", "afterhours",
                              "mbl", "rmo", "rme", "wife", "kin"})
_NOT_A_NUMBER = frozenset({"type", "ext", "extension", "fax", "code"})


def is_personal_phone_column(column: str) -> bool:
    """Does this source header name an owner's or a personal phone?

    Such a column is never read as the lead's phone and, since 2026-12-07,
    its value is not kept in `raw_json` either. A header with no phone word
    is not one ("Owner Name", "Home Improvement Class"), nor is one that is
    not a number to call ("Owner Phone Type")."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(column or ""))
    tokens = re.sub(r"[^a-z0-9]+", " ", spaced.lower()).split()
    squashed = re.sub(r"[^a-z0-9]+", "", str(column or "").lower())
    if (any(t in _NOT_A_NUMBER for t in tokens) or "fax" in squashed
            or squashed.endswith(("phoneext", "phoneextension", "telext"))):
        return False
    if not (any(t in _PHONE_WORDS for t in tokens) or "phone" in squashed):
        return False
    return (any(word in squashed for word in _PERSONAL_WORDS)
            or any(t in _PERSONAL_TOKENS for t in tokens))


class DatasetError(ValueError):
    """The dataset or its mapping cannot be used; the message says why."""


def _key(column: str) -> str:
    return re.sub(r"[\s\-/]+", "_", str(column).strip().lower())


def map_columns(columns: Iterable[str], override: dict[str, str] | None = None) -> dict[str, str]:
    """field -> the source column it is read from. `override` wins; a field no
    column matches is left out. Refuses a mapping with neither a business name
    nor a contact name -- there would be nothing to call a lead."""
    by_key: dict[str, str] = {}
    for column in columns:
        by_key.setdefault(_key(column), column)
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for field, column in (override or {}).items():
        if field not in COLUMN_ALIASES:
            raise DatasetError(f"unknown field '{field}' -- fields are {', '.join(FIELDS)}")
        if column:
            if field == "phone" and is_personal_phone_column(column):
                raise DatasetError(
                    f"'{column}' is an owner or personal phone column and is never read as "
                    "the phone -- only a business phone may be imported")
            mapping[field] = column
            used.add(column)
    for field, aliases in COLUMN_ALIASES.items():
        if field in mapping:
            continue
        for alias in aliases:
            column = by_key.get(alias)
            if column is not None and column not in used:
                mapping[field] = column
                used.add(column)
                break
    if "business_name" not in mapping and "contact_name" not in mapping:
        raise DatasetError("no business or contact name column found -- pass column_mapping "
                           "with business_name (or contact_name) set to the right column")
    return mapping


# --------------------------------------------------------------------------
# Normalisation
# --------------------------------------------------------------------------


def _clean(value, limit: int) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text[:limit] or None


def title_from_raw(raw_json: dict | None) -> str | None:
    """The contact's title from a record's stored source row, or None.

    `normalise` keeps every non-empty source column in `raw_json`, so a title
    imported BEFORE business_records had a title column is still recoverable
    without re-importing. Used by
    scripts/backfill_business_record_title.py. Matching is by the same
    aliases and the same cleaning as a live import, so a backfilled value is
    identical to a re-imported one.
    """
    if not isinstance(raw_json, dict):
        return None
    by_key = {}
    for column, value in raw_json.items():
        by_key.setdefault(_key(column), value)
    for alias in COLUMN_ALIASES["title"]:
        if alias in by_key:
            cleaned = _clean(by_key[alias], TITLE_LIMIT)
            if cleaned:
                return cleaned
    return None


def backfill_titles(session: Session, *, dry_run: bool = True,
                    batch_size: int = 500, progress=None) -> int:
    """Fill `business_records.title` from each row's stored source payload.

    For rows imported before the title column existed. Only ever fills a
    title that is currently empty, and only from a title the source really
    gave (`title_from_raw`); it never guesses one and never overwrites one.
    Returns how many rows were changed, or would be changed on a dry run.

    Batched and committed per batch so a large dataset neither holds every
    row in memory nor loses the work done if it is interrupted.
    """
    changed = 0
    last_id = None
    while True:
        query = select(BusinessRecord).where(BusinessRecord.title.is_(None))
        if last_id is not None:
            query = query.where(BusinessRecord.id > last_id)
        rows = session.execute(
            query.order_by(BusinessRecord.id).limit(batch_size)).scalars().all()
        if not rows:
            break
        last_id = rows[-1].id
        for record in rows:
            title = title_from_raw(record.raw_json)
            if not title:
                continue
            changed += 1
            if not dry_run:
                record.title = title
        if dry_run:
            session.rollback()
        else:
            session.commit()
        if progress is not None:
            progress(f"  ... {changed} so far")
    return changed


def normalise_state(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip().lower().rstrip(".")
    if text in _STATE_CODES:
        return text
    return _US_STATES.get(text, text[:60] or None)


_CSZ = re.compile(r"^(?P<city>.*?)[,\s]+(?P<state>[A-Za-z]{2})\s+(?P<zip>\d{5})(?:-\d{4})?$")


def split_city_state_zip(value: str | None) -> tuple[str | None, str | None, str | None]:
    """'AUSTIN TX 78701-1234' / 'Austin, TX 78701' -> (city, state, zip)."""
    text = _clean(value, 200)
    if not text:
        return None, None, None
    match = _CSZ.match(text)
    if not match:
        return None, None, None
    return match["city"].strip(" ,") or None, match["state"].lower(), match["zip"]


#: Hosts that are a platform's, never a business's own domain. The same list
#: the website reader refuses to fetch (its SOCIAL_HOSTS); a test in
#: tests/test_open_places_hardening.py holds the two together.
PLATFORM_HOSTS = ("facebook.com", "instagram.com", "x.com", "twitter.com", "youtube.com",
                  "linkedin.com", "tiktok.com", "yelp.com", "nextdoor.com")


def _domain(value: str | None) -> str | None:
    text = _clean(value, 255)
    if not text:
        return None
    host = urlparse(text if "//" in text else f"//{text}").hostname or ""
    host = host.lower().removeprefix("www.")
    if "." not in host:
        return None
    # A place that lists its Facebook or Yelp page as its website has no
    # domain of its own on record. Taking the platform's host would point the
    # website reader at the platform (R-L3) and ask the email search for the
    # platform's own staff.
    if any(host == platform or host.endswith("." + platform) for platform in PLATFORM_HOSTS):
        return None
    return host


def _email(value: str | None) -> str | None:
    text = _clean(value, 320)
    if not text or "@" not in text:
        return None
    return text.lower()


def normalise_phone(value: str | None, country: str | None) -> str | None:
    """A US number in E.164 ('+15125550101'), so the suppression list -- which
    stores numbers as '+<digits>' -- matches it. Registries print US numbers
    without the country code ('(512) 555-0101'); compared as-is, a STOP stored
    as +15125550101 would not block them. Anything else is kept as given."""
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    if (country or "").upper() == "US" and not value.strip().startswith("+"):
        if len(digits) == 10:
            return f"+1{digits}"
        if len(digits) == 11 and digits.startswith("1"):
            return f"+{digits}"
    return value


def normalise(row: dict, mapping: dict[str, str]) -> dict | None:
    """One source row -> business_records columns, or None when the row has no
    name to call it by."""
    def get(field: str, limit: int = 300) -> str | None:
        column = mapping.get(field)
        return _clean(row.get(column), limit) if column else None

    business = get("business_name", 300)
    contact = get("contact_name", 200)
    title = get("title", TITLE_LIMIT)
    if not business and not contact:
        return None
    city, state, postal = get("city", 120), normalise_state(get("state", 60)), get("postal_code", 20)
    if "city_state_zip" in mapping:
        c2, s2, z2 = split_city_state_zip(get("city_state_zip", 200))
        city, state, postal = city or c2, state or s2, postal or z2
    if postal:
        postal = postal[:10]
    country = get("country", 60)
    if not country and state in _STATE_CODES:
        country = "US"
    industry = get("industry", 200)
    key = get("external_key", 200)
    if not key:
        key = hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()
    return {
        "external_key": key,
        "business_name": business,
        "contact_name": contact,
        "title": title,
        "industry": industry.lower() if industry else None,
        "city": city.lower() if city else None,
        "state": state,
        "county": (get("county", 120) or "").lower() or None,
        "postal_code": postal,
        "country": country,
        "phone": normalise_phone(get("phone", 50), country),
        "email": _email(get("email", 320)),
        "domain": _domain(get("domain", 255)),
        # every non-empty source column, except an owner's or a personal
        # phone: that value is never used, so it is not stored
        "raw_json": {k: v for k, v in row.items()
                     if v not in (None, "") and not is_personal_phone_column(k)},
    }


# --------------------------------------------------------------------------
# Row sources
# --------------------------------------------------------------------------


def iter_csv(stream: io.TextIOBase) -> Iterator[dict]:
    reader = csv.DictReader(stream)
    if not reader.fieldnames:
        raise DatasetError("the CSV has no header row")
    yield from reader


def iter_json(content: bytes) -> Iterator[dict]:
    """A JSON array of objects, or JSON Lines (one object per line)."""
    text = content.decode("utf-8-sig").strip()
    if not text:
        return
    if text.startswith("["):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise DatasetError("the file is not valid JSON") from None
        for item in data:
            if isinstance(item, dict):
                yield item
        return
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            raise DatasetError(f"line {lineno} is not a JSON object") from None
        if isinstance(item, dict):
            yield item


def iter_json_lines(stream: io.TextIOBase) -> Iterator[dict]:
    """JSON Lines (one object per line), read line by line from a stream."""
    for lineno, line in enumerate(stream, 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            raise DatasetError(f"line {lineno} is not a JSON object") from None
        if isinstance(item, dict):
            yield item


def socrata_page_url(url: str, limit: int, offset: int) -> str:
    """The same URL with $limit/$offset (and a stable $order) set."""
    parts = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k not in ("$limit", "$offset")]
    if not any(k == "$order" for k, _ in query):
        query.append(("$order", ":id"))
    query += [("$limit", str(limit)), ("$offset", str(offset))]
    return urlunparse(parts._replace(query=urlencode(query)))


def _fetch_json(url: str) -> list[dict]:
    """GET one page. The URL is SSRF-checked first (https/443, public host),
    redirects are NOT followed."""
    import httpx  # noqa: PLC0415

    from app.services import safe_fetch  # noqa: PLC0415

    safe_fetch.check_destination(safe_fetch.validate_url(url))
    response = httpx.get(url, timeout=120.0, follow_redirects=False,
                         headers={"Accept": "application/json",
                                  "User-Agent": "Vectorae/1.0 dataset-import"})
    if response.status_code != 200:
        raise DatasetError(f"the API answered HTTP {response.status_code}")
    data = response.json()
    if not isinstance(data, list):
        raise DatasetError("the API did not return a JSON array of rows")
    return [row for row in data if isinstance(row, dict)]


def iter_socrata(url: str, *, page_size: int = SOCRATA_PAGE_SIZE,
                 fetch: Callable[[str], list[dict]] | None = None,
                 start_offset: int = 0, max_pages: int | None = None,
                 deadline: float | None = None,
                 state: dict | None = None) -> Iterator[dict]:
    """The rows behind a Socrata (SODA2) endpoint, page by page, until a short
    page. `fetch` is injectable so tests never touch the network.

    One background task reads a SLICE of the dataset: at most `max_pages`
    pages, and no new page once time.monotonic() passes `deadline`. `state`
    (when given) gets "exhausted": True once the source has no more rows, and
    "next_offset": where the next slice starts."""
    fetch = fetch or _fetch_json
    state = state if state is not None else {}
    state["exhausted"] = False
    offset = start_offset
    pages = max_pages if max_pages is not None else MAX_PAGES
    for page in range(pages):
        if page and deadline is not None and time.monotonic() >= deadline:
            break
        rows = fetch(socrata_page_url(url, page_size, offset))
        offset += page_size
        state["next_offset"] = offset
        yield from rows
        if len(rows) < page_size:
            state["exhausted"] = True
            return
    else:
        if max_pages is None:
            raise DatasetError(f"stopped after {MAX_PAGES} pages -- is the endpoint paging?")


def validate_source_url(url: str) -> str:
    """Shape check only (no network): https, public-looking host, no
    credentials. The page fetch re-checks the resolved address."""
    from app.services import safe_fetch  # noqa: PLC0415

    try:
        return safe_fetch.validate_url(url)
    except safe_fetch.UnsafeURL:
        raise DatasetError("that URL cannot be imported: it must be https, on a public "
                           "host, with no credentials") from None


# --------------------------------------------------------------------------
# Import
# --------------------------------------------------------------------------


def _upsert_chunk(db: Session, dataset_id, chunk: list[dict]) -> None:
    keys = [r["external_key"] for r in chunk]
    existing = {rec.external_key: rec for rec in db.execute(
        select(BusinessRecord).where(BusinessRecord.dataset_id == dataset_id,
                                     BusinessRecord.external_key.in_(keys))).scalars()}
    for values in chunk:
        rec = existing.get(values["external_key"])
        if rec is None:
            rec = BusinessRecord(dataset_id=dataset_id, **values)
            db.add(rec)
            existing[values["external_key"]] = rec
        else:
            for name, value in values.items():
                setattr(rec, name, value)


def resume_offset(dataset: BusinessDataset, page_size: int = SOCRATA_PAGE_SIZE) -> int:
    """Where an interrupted URL import picks up: the start of the page it was
    on. Rows of that page already written are upserted again, harmlessly."""
    return (max(dataset.rows_seen or 0, 0) // page_size) * page_size


def import_rows(db: Session, dataset: BusinessDataset, rows: Iterable[dict],
                override: dict[str, str] | None = None, *,
                chunk_size: int = CHUNK_SIZE, start_seen: int = 0,
                finalize: bool = True) -> BusinessDataset:
    """Stream rows into the dataset. The column mapping is worked out from the
    first row. Commits every chunk, so a 1M-row import never holds 1M objects,
    and a crash keeps what was already written (re-running is idempotent).
    Marks the dataset ready, or failed with the reason.

    start_seen > 0 resumes an interrupted import: `rows` starts after that
    many source rows, the counters carry on from there, and rows_imported is
    recounted from the table at the end so it stays exact.

    finalize=False imports one slice of a longer import: progress is
    committed and the dataset stays "importing" (see finish_import)."""
    mapping = dataset.column_mapping_json
    seen = start_seen
    imported = (dataset.rows_imported or 0) if start_seen else 0
    skipped = (dataset.rows_skipped or 0) if start_seen else 0
    chunk: list[dict] = []
    try:
        for row in rows:
            if mapping is None:
                mapping = map_columns(row.keys(), override)
                dataset.column_mapping_json = mapping
            seen += 1
            values = normalise(row, mapping)
            if values is None:
                skipped += 1
                continue
            chunk.append(values)
            if len(chunk) >= chunk_size:
                imported += _flush(db, dataset, chunk, seen, imported, skipped)
                chunk = []
        imported += _flush(db, dataset, chunk, seen, imported, skipped)
        if mapping is None:
            raise DatasetError("the source returned no rows")
        if not finalize:
            db.commit()
            return dataset
        _mark_ready(db, dataset)
    except Exception as exc:  # noqa: BLE001 -- recorded on the dataset, then re-raised
        db.rollback()
        dataset.status = "failed"
        dataset.error = str(exc)[:2000]
        dataset.finished_at = datetime.now(timezone.utc)
        db.commit()
        raise
    dataset.finished_at = datetime.now(timezone.utc)
    db.commit()
    logger.info("dataset %s imported: %s seen, %s imported, %s skipped",
                dataset.id, seen, imported, skipped)
    return dataset


def _mark_ready(db: Session, dataset: BusinessDataset) -> None:
    dataset.rows_imported = int(db.execute(
        select(func.count(BusinessRecord.id))
        .where(BusinessRecord.dataset_id == dataset.id)).scalar_one() or 0)
    dataset.status = "ready"
    dataset.error = None


def finish_import(db: Session, dataset: BusinessDataset) -> BusinessDataset:
    """The last slice found the end of the source: recount, mark ready."""
    _mark_ready(db, dataset)
    dataset.finished_at = datetime.now(timezone.utc)
    db.commit()
    logger.info("dataset %s ready: %s rows imported", dataset.id, dataset.rows_imported)
    return dataset


def _flush(db: Session, dataset: BusinessDataset, chunk: list[dict],
           seen: int, imported: int, skipped: int) -> int:
    # Duplicate keys inside one chunk: the last row wins, like a re-import.
    unique = list({values["external_key"]: values for values in chunk}.values())
    if unique:
        _upsert_chunk(db, dataset.id, unique)
    dataset.rows_seen = seen
    dataset.rows_imported = imported + len(chunk)
    dataset.rows_skipped = skipped
    db.commit()
    return len(chunk)


# --------------------------------------------------------------------------
# Filtering (what every strategy runs)
# --------------------------------------------------------------------------


def _terms(values) -> list[str]:
    out = []
    for value in values or []:
        text = str(value).strip().lower()
        if text and text not in out:
            out.append(text)
    return out


def _location_clause(location: str):
    """'Austin, Texas, United States' -> city=austin AND state=tx. A part that
    is a US state matches the state; a 5-digit part the zip; anything else the
    city or county. Country words are ignored (US datasets)."""
    parts = [p.strip().lower() for p in str(location).split(",") if p.strip()]
    parts = [p for p in parts if p not in _COUNTRY_WORDS]
    clauses = []
    for part in parts:
        if re.fullmatch(r"\d{5}", part):
            clauses.append(BusinessRecord.postal_code == part)
        elif part in _US_STATES or part in _STATE_CODES:
            clauses.append(BusinessRecord.state == _US_STATES.get(part, part))
        else:
            name = re.sub(r"\s+county$", "", part)
            clauses.append(or_(BusinessRecord.city == part, BusinessRecord.county == name))
    return and_(*clauses) if clauses else None


def _criteria_clauses(criteria: dict | None) -> list:
    """The clauses that come from the CRITERIA: one for industries / keywords,
    one for locations. Empty when the criteria name nothing this data can be
    filtered on."""
    criteria = criteria if isinstance(criteria, dict) else {}
    clauses = []
    words = _terms(criteria.get("industries")) + _terms(criteria.get("keywords"))
    if words:
        name = func.lower(func.coalesce(BusinessRecord.business_name, ""))
        clauses.append(or_(*[or_(BusinessRecord.industry.contains(w), name.contains(w))
                             for w in words]))
    locations = [c for c in (_location_clause(loc) for loc in criteria.get("locations") or [])
                 if c is not None]
    if locations:
        clauses.append(or_(*locations))
    return clauses


def can_filter(criteria: dict | None) -> bool:
    """Would these criteria narrow a dataset search AT ALL?

    False for criteria that hold only job titles or company sizes (neither is
    a dataset filter, see filter_clauses), for `{}`, and for locations that
    are only a country word. Searching with such criteria would return the
    whole dataset -- arbitrary businesses a standing sequence then emails --
    so `choose_source` never picks the dataset for them and `search` returns
    nothing (GAP-OUT-17)."""
    return bool(_criteria_clauses(criteria))


def filter_clauses(criteria: dict, *, require_business: bool = True) -> list:
    """The WHERE clauses for one strategy's ICP criteria.

    industries / keywords: substring match on the record's industry or
    business name (any term). locations: any location (see _location_clause).
    An ICP's titles and company sizes are NOT used as filters: company size is
    not in registry data at all, and a record's own title (where the source
    gives one) is too coarse to filter an ICP on. It is still carried onto the
    lead, where the send gate and F-P-T-A Fit read it."""
    clauses = [BusinessDataset.active.is_(True), BusinessDataset.status == "ready"]
    if require_business:
        clauses.append(BusinessRecord.business_name.isnot(None))
    return clauses + _criteria_clauses(criteria)


def already_used(db: Session, strategy_id) -> set[uuid.UUID]:
    """Record ids this strategy already has a lead for (Lead.external_id holds
    the record id as 32 hex characters)."""
    used: set[uuid.UUID] = set()
    for external_id in db.execute(select(Lead.external_id).where(
            Lead.strategy_id == strategy_id, Lead.source == SOURCE,
            Lead.external_id.isnot(None))).scalars():
        try:
            used.add(uuid.UUID(external_id))
        except ValueError:
            continue
    return used


def search(db: Session, criteria: dict, limit: int, *, strategy_id=None,
           require_business: bool = True) -> list[BusinessRecord]:
    """Records matching the criteria, skipping the ones this strategy already
    has as leads -- so each new batch reaches new businesses. Ordered by id
    for a stable result; records with a phone, email or domain come first.

    Criteria that would not filter the data (`can_filter`) return NOTHING: a
    search is never the whole table, whoever the caller is."""
    if limit <= 0:
        return []
    if not can_filter(criteria):
        logger.warning(
            "dataset_search unfiltered_refused strategy=%s criteria_keys=%s action=returned_none "
            "detail=criteria name no industry, keyword or location the dataset can filter on",
            strategy_id, ",".join(sorted(k for k, v in (criteria or {}).items() if v)) or None)
        return []
    query = (select(BusinessRecord)
             .join(BusinessDataset, BusinessDataset.id == BusinessRecord.dataset_id)
             .where(*filter_clauses(criteria, require_business=require_business)))
    if strategy_id is not None:
        used = already_used(db, strategy_id)
        if used:
            query = query.where(BusinessRecord.id.notin_(used))
    reachable = (BusinessRecord.email.isnot(None)) | (BusinessRecord.domain.isnot(None))
    query = query.order_by(reachable.desc(), BusinessRecord.id).limit(limit)
    return list(db.execute(query).scalars())


def choose_source(db: Session, criteria: dict | None, requested: str | None = None) -> str:
    """The lead source a batch uses: "dataset", the configured provider key, or "hunter".

    requested "dataset" / "provider" / "hunter" is honoured as given.
    "hunter" is an email-finder-only mode: sources leads from the default provider
    but uses Hunter's email_finder and marks found emails as verified.

    With nothing requested, settings.default_lead_source decides; when that is "dataset"
    but no record matches the criteria (no dataset imported yet, or an ICP
    it does not cover), the provider is used instead, so a pipeline is never
    left with an empty batch just because of the default. The dataset is also
    never the default for criteria it cannot filter on (`can_filter`: titles
    or company sizes only) -- every record would "match" them. The provider
    DOES filter on those keys; callers refuse criteria that filter nothing
    anywhere (lead_tasks.has_search_criteria)."""
    from app.config import settings  # noqa: PLC0415

    provider = settings.lead_source_provider
    if requested == "dataset":
        return SOURCE
    if requested == "hunter":
        # Hunter is an email finder, not a lead source; it needs leads from a provider
        # Return the default provider (usually "apollo") but the caller will apply
        # Hunter's email_finder instead of the normal email finding path
        return provider
    if requested == "provider":
        return provider
    if settings.default_lead_source != SOURCE:
        return provider
    if not can_filter(criteria):
        logger.info("default source is the dataset but the criteria name nothing it can "
                    "filter on; using %s", provider)
        return provider
    if count(db, criteria or {}) > 0:
        return SOURCE
    logger.info("default source is the dataset but nothing matches; using %s", provider)
    return provider


def count(db: Session, criteria: dict, *, require_business: bool = True) -> int:
    return int(db.execute(
        select(func.count(BusinessRecord.id))
        .join(BusinessDataset, BusinessDataset.id == BusinessRecord.dataset_id)
        .where(*filter_clauses(criteria, require_business=require_business))
    ).scalar_one() or 0)


def facets(db: Session, *, dataset_id=None, limit: int = 50) -> dict:
    """The most common industries, states and cities -- what the data holds."""
    out: dict[str, list[dict]] = {}
    for field in ("industry", "state", "city"):
        column = getattr(BusinessRecord, field)
        query = (select(column, func.count(BusinessRecord.id).label("n"))
                 .join(BusinessDataset, BusinessDataset.id == BusinessRecord.dataset_id)
                 .where(BusinessDataset.active.is_(True), BusinessDataset.status == "ready",
                        column.isnot(None)))
        if dataset_id is not None:
            query = query.where(BusinessRecord.dataset_id == dataset_id)
        rows = db.execute(query.group_by(column).order_by(func.count(BusinessRecord.id).desc(),
                                                          column).limit(limit)).all()
        out[field] = [{"value": value, "count": int(n)} for value, n in rows]
    return out


