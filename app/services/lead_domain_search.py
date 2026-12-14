"""Search a domain for the leads of a batch that have no website on record.

Spec: docs/features/run-pipeline-v2-domain-search.md (step P6.3 of
docs/program/run-pipeline-v2/STEPS.yaml). OFF by default (`FLAG`), and called
by NOTHING yet: wiring it into the lead run is a separate change.

The owner's words: "Then open every Website of those who have leads and
search domain for those who don't have websites". His cap for lead data is
$50 a month, "cannot spent 0.1 more than $50".

WHAT ALREADY EXISTED. `domain_lookup.resolve_domains` looks a company's
domain up by name (one paid provider call) inside the find-emails stage, for
dataset leads with no email only, with no budget of its own. This module does
not replace or edit it.

WHAT THIS ADDS
  * which leads of a batch have no domain, owner-filtered (R-C4);
  * `allowance` / `plan`: how many paid lookups the month's budget still
    buys. Default budget 0.00, so nothing is paid for until one is set; a
    budget above `MONTHLY_CAP_USD` is refused, not clamped;
  * `free_candidates`: domains the row ALREADY holds, at no cost and with no
    network call (a business email's domain, a website column the import did
    not carry);
  * `settle` / `run`: per lead, free candidates first, then -- only inside
    the allowance, and only through a lookup callable the CALLER hands in --
    the paid lookup.

EVERY candidate, free or paid, must pass the EXISTING acceptance rules,
`domain_lookup.names_match` and `domain_lookup.geography_allows`. They are
called here, never copied and never loosened (M-52: supply the evidence,
never relax the gate; M-57: the lead, then the strategy, then nothing).

WHAT THIS DOES NOT DO. It writes nothing: no lead, no batch, no ledger row.
The caller persists each lead's outcome (see `run`'s `on_settled`). It calls
no provider, fetches no URL, calls no model and sets no email.

PROGRESS IS THE CALLER'S, AND EXPLICIT. Because nothing is written here, the
batch query on its own would hand back the same oldest `CHUNK` leads on every
call and lead 101 would never be reached (M-92). So `run` REQUIRES the caller
to state where it is: `after_id` (None = from the start, said on purpose) and
it returns `next_after_id` to pass to the next call. A lead that already
carries an ANSWERED `enrichment_json["domain_lookup"]["result"]` mark -- the
one durable record that exists, written by `domain_lookup.resolve_domains` --
is not returned again.

THE BUDGET IS NOT SAFE UNDER CONCURRENCY. `spent_this_month_usd` is a figure
the caller read once. Two runs started at the same moment each read the same
figure and can each spend the same remainder, so together they can pass the
monthly budget and the $50 cap. Nothing in this module can prevent that: it
has no ledger and takes no lock. Until a real one exists, run AT MOST ONE
domain search at a time per deployment. See the spec, "The cap under
concurrency", for what would make it safe.
"""

from __future__ import annotations

import re
from decimal import ROUND_UP, Decimal, InvalidOperation

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import Lead, LeadBatch, LeadStatus, Product, Strategy
from app.integrations.base import DomainMatch
from app.services import business_dataset, domain_lookup

logger = get_logger("services.lead_domain_search")

#: The system setting that switches this on. NOT registered in
#: `system_settings.DEFAULTS` by this change (that file is shared), so
#: `enabled` answers False until the wiring change registers it with a
#: default of False.
FLAG = "domain_search_enabled"

#: The owner's hard ceiling for lead data, per month. A budget above it is a
#: configuration error and is refused.
MONTHLY_CAP_USD = Decimal("50.00")
#: Nothing is looked up until somebody sets a budget.
DEFAULT_MONTHLY_BUDGET_USD = Decimal("0.00")
#: One run settles at most this many leads (the find and verify stages'
#: chunk idea: a whole batch in one pass cannot be resumed, M-92).
CHUNK = 100
#: `already_settled` is for a handful of ids the caller knows are done and the
#: cursor has not passed. The cursor is the way through a batch; a set larger
#: than this is refused rather than turned into an enormous NOT IN.
MAX_ALREADY_SETTLED = 1000

# Outcome codes. The first six are the contract; the last three say why a
# paid lookup was NOT made, or failed, without borrowing another code's name.
ALREADY_HAD = "already_had"
FOUND_FREE = "found_free"
FOUND_PAID = "found_paid"
REJECTED = "rejected"
NOT_LOOKED_UP_BUDGET = "not_looked_up_budget"
NO_CANDIDATE = "no_candidate"
PREVIOUSLY_LOOKED_UP = "previously_looked_up"
LOOKUP_ERROR = "lookup_error"
NOT_LOOKED_UP_PAUSED = "not_looked_up_paused"
OUTCOMES = (ALREADY_HAD, FOUND_FREE, FOUND_PAID, REJECTED, NOT_LOOKED_UP_BUDGET,
            NO_CANDIDATE, PREVIOUSLY_LOOKED_UP, LOOKUP_ERROR, NOT_LOOKED_UP_PAUSED)

#: `domain_lookup.resolve_domains` writes these to
#: enrichment_json["domain_lookup"]["result"]; the same words are used here so
#: a caller can persist one vocabulary.
RESULT_REJECTED = "rejected"
RESULT_NOT_FOUND = "not_found"
#: A stored result that is an ANSWER about this lead. "error" is left out on
#: purpose: a failed lookup decided nothing and may be asked again.
_ANSWERED = frozenset({RESULT_NOT_FOUND, RESULT_REJECTED, "geography_mismatch",
                       "geography_unknown"})

#: Mailbox providers whose domain says nothing about WHICH business a lead
#: is. Explicit and small on purpose; a superset of
#: `guardrails.CONSUMER_DOMAINS` (asserted by a test) plus the US ISP
#: mailboxes small trades really use. `names_match` stands behind it: a
#: missed entry is still refused unless the host spells the business name.
FREE_MAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "hotmail.co.uk",
    "live.com", "msn.com", "yahoo.com", "yahoo.co.uk", "ymail.com", "rocketmail.com",
    "icloud.com", "me.com", "mac.com", "aol.com", "aim.com", "proton.me", "pm.me",
    "protonmail.com", "gmx.com", "gmx.de", "gmx.net", "mail.com", "yandex.com",
    "yandex.ru", "zoho.com", "fastmail.com", "hey.com", "qq.com", "163.com", "web.de",
    "comcast.net", "att.net", "sbcglobal.net", "bellsouth.net", "verizon.net",
    "cox.net", "charter.net", "earthlink.net", "juno.com", "netzero.net", "rr.com",
    "frontier.com", "windstream.net", "centurylink.net", "optonline.net",
})

_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")
#: Column names a source may use for a website, beyond the import's own
#: aliases: the provider payload's organisation keys.
_EXTRA_DOMAIN_KEYS = ("website_url", "primary_domain", "company_website", "company_url")
_EXTRA_EMAIL_KEYS = ("work_email", "company_email")


class BudgetRefused(ValueError):
    """An amount that cannot be used: above the cap, negative, or unreadable."""


class CursorNotFound(LookupError):
    """`after_id` is not a lead of this batch that this owner holds (it never
    was, or the lead was deleted). The run cannot know where it was; the
    caller restarts on purpose with `after_id=None`. Another account's lead
    id answers exactly like an id that exists nowhere (R-C4)."""


# --------------------------------------------------------------------------
# The flag
# --------------------------------------------------------------------------


def enabled(db: Session) -> bool:
    """Only a stored boolean True switches this on. An unregistered key, an
    unreadable row and any other value all answer False."""
    from app.services import system_settings  # noqa: PLC0415

    try:
        return system_settings.get(db, FLAG) is True
    except Exception:  # noqa: BLE001 -- off is the safe answer
        return False


# --------------------------------------------------------------------------
# Which leads
# --------------------------------------------------------------------------


def stored_domain(lead: Lead) -> str:
    """The lead's domain as stored (enrichment_json["company_domain"]; there
    is no column), or "". The same key the website reader opens."""
    value = (lead.enrichment_json or {}).get("company_domain")
    return value.strip().lower() if isinstance(value, str) else ""


def needs_domain(lead: Lead) -> bool:
    """No domain on record, and not dropped. A drop may be a DECISION about a
    person (suppression, an objection, an exclusion), so a dropped lead is
    never searched; a failure-drop returns through `lead_recovery`."""
    return lead.status is not LeadStatus.DROPPED and not stored_domain(lead)


def _owned(batch_id, owner_id):
    """Leads of this batch that belong to this owner (R-C4). The owner is in
    the query, so another account's batch id answers with nothing."""
    return (select(Lead)
            .join(Strategy, Strategy.id == Lead.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Lead.batch_id == batch_id, Product.user_id == owner_id,
                   Lead.status != LeadStatus.DROPPED))


def _no_domain():
    domain = Lead.enrichment_json["company_domain"].as_string()
    return or_(domain.is_(None), domain == "")


def _not_answered():
    """No ANSWERED lookup mark on the row. A lead with no mark, and one whose
    last lookup only failed ("error"), both pass."""
    result = Lead.enrichment_json[("domain_lookup", "result")].as_string()
    return or_(result.is_(None), result.notin_(sorted(_ANSWERED)))


def _require_cursor(db: Session, batch_id, owner_id, after_id) -> None:
    """Raise `CursorNotFound` unless `after_id` is a lead of this batch that
    this owner holds. Found by batch AND owner, but NOT by status or domain:
    the lead a run stopped at may since have been dropped or given a domain,
    and it is still where the run was."""
    found = db.execute(
        select(Lead.id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Lead.id == after_id, Lead.batch_id == batch_id,
               Product.user_id == owner_id)).first()
    if found is None:
        raise CursorNotFound("after_id is not a lead of this batch")


def _after(after_id):
    """Leads after the cursor lead in (created_at, id) order. The cursor's
    `created_at` is compared INSIDE the database (a scalar subquery), never
    read out and bound back: a timestamp that has been through Python does not
    always compare equal to the stored one (SQLite stores a server-default
    timestamp without the fraction a bound one carries)."""
    at = select(Lead.created_at).where(Lead.id == after_id).scalar_subquery()
    return or_(Lead.created_at > at, and_(Lead.created_at == at, Lead.id > after_id))


def batch_lead_ids_needing_domain(db: Session, batch_id, *, owner_id,
                                  limit: int = CHUNK, after_id=None,
                                  exclude_ids=(), include_answered: bool = False) -> list:
    """Up to `limit` leads of this batch with no domain, oldest first.

    `after_id`: only leads AFTER that lead in the same (created_at, id) order
    -- the cursor a previous call ended on. `exclude_ids`: ids left out.
    A lead carrying an answered lookup mark (`_ANSWERED`) is left out unless
    `include_answered` is True: it was asked and answered, and without this
    the query returns it for ever. Raises `CursorNotFound` for a cursor that
    is not this owner's lead in this batch."""
    query = _owned(batch_id, owner_id).with_only_columns(Lead.id).where(_no_domain())
    if not include_answered:
        query = query.where(_not_answered())
    if after_id is not None:
        _require_cursor(db, batch_id, owner_id, after_id)
        query = query.where(_after(after_id))
    excluded = list(exclude_ids or ())
    if excluded:
        query = query.where(Lead.id.notin_(excluded))
    rows = db.execute(query.order_by(Lead.created_at, Lead.id).limit(limit)).scalars().all()
    return list(rows)


def count_needing_domain(db: Session, batch_id, *, owner_id) -> int:
    return int(db.execute(
        _owned(batch_id, owner_id).with_only_columns(func.count(Lead.id))
        .where(_no_domain())
    ).scalar_one() or 0)


def _count_with_domain(db: Session, batch_id, *, owner_id) -> int:
    return int(db.execute(
        _owned(batch_id, owner_id).with_only_columns(func.count(Lead.id))
        .where(~_no_domain())
    ).scalar_one() or 0)


# --------------------------------------------------------------------------
# The budget. Decimal throughout: a float cannot hold a cent.
# --------------------------------------------------------------------------


def _amount(value, name: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise BudgetRefused(f"{name} is not an amount")
    try:
        # str() first, so 0.1 is read as written and not as its binary value.
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise BudgetRefused(f"{name} is not an amount") from exc
    if not amount.is_finite() or amount < 0:
        raise BudgetRefused(f"{name} must be a finite amount of 0 or more")
    return amount


def allowance(*, monthly_budget_usd=DEFAULT_MONTHLY_BUDGET_USD, spent_this_month_usd,
              price_per_lookup_usd) -> int:
    """How many paid lookups the month's budget still buys. Pure arithmetic.

    floor((budget - spent) / price), never negative. Every CALL is counted as
    one paid lookup, although the provider bills only a lookup that resolves:
    the real spend can then only be at or below what was planned.

    Refused (`BudgetRefused`): a budget above `MONTHLY_CAP_USD`, and any
    amount that is negative, not finite or not a number. A price of 0 answers
    0 lookups: "not priced" must never read as "free".
    """
    budget = _amount(monthly_budget_usd, "monthly_budget_usd")
    spent = _amount(spent_this_month_usd, "spent_this_month_usd")
    price = _amount(price_per_lookup_usd, "price_per_lookup_usd")
    if budget > MONTHLY_CAP_USD:
        raise BudgetRefused(
            f"monthly_budget_usd is above the cap of {MONTHLY_CAP_USD} a month")
    if price == 0 or spent >= budget:
        return 0
    return int((budget - spent) // price)


def plan(db: Session, batch: LeadBatch, *, owner_id,
         monthly_budget_usd=DEFAULT_MONTHLY_BUDGET_USD, spent_this_month_usd,
         price_per_lookup_usd) -> dict:
    """How many paid lookups this run may make for this batch: the smaller of
    what the budget still buys and how many leads have no domain."""
    affordable = allowance(monthly_budget_usd=monthly_budget_usd,
                           spent_this_month_usd=spent_this_month_usd,
                           price_per_lookup_usd=price_per_lookup_usd)
    needing = count_needing_domain(db, batch.id, owner_id=owner_id)
    lookups = min(affordable, needing)
    price = _amount(price_per_lookup_usd, "price_per_lookup_usd")
    return {
        "needing": needing,
        "affordable": affordable,
        "lookups": lookups,
        "max_spend_usd": str((lookups * price).quantize(Decimal("0.01"), rounding=ROUND_UP)),
        "monthly_budget_usd": str(_amount(monthly_budget_usd, "monthly_budget_usd")),
    }


# --------------------------------------------------------------------------
# Free candidates: what the row already holds. No network, no cost.
# --------------------------------------------------------------------------


def _key(name) -> str:
    return re.sub(r"[\s\-]+", "_", str(name).strip().lower())


def _host(value) -> str | None:
    """A value as a bare host, or None. `business_dataset._domain` is the
    import's own normaliser: it drops `www.`, a path, and a platform's host
    (a business that lists its Facebook page has no domain of its own)."""
    if not isinstance(value, str):
        return None
    host = business_dataset._domain(value)
    return host if host and _HOST.fullmatch(host) else None


def _email_host(value) -> str | None:
    if not isinstance(value, str) or "@" not in value:
        return None
    host = _host(value.rsplit("@", 1)[1])
    return None if host is None or host in FREE_MAIL_DOMAINS else host


def _rows(lead: Lead, record_raw) -> list[dict]:
    raw = (lead.enrichment_json or {}).get("raw")
    rows = [row for row in (raw, record_raw) if isinstance(row, dict)]
    # A provider payload keeps the company under "organization".
    rows += [row["organization"] for row in list(rows)
             if isinstance(row.get("organization"), dict)]
    return rows


def free_candidates(lead: Lead, record_raw: dict | None = None) -> list[tuple[str, str]]:
    """Domains the row already holds, as (domain, source), best first.

    `source` is "raw" for a website the source stated and "email" for the
    domain of a business email address. A stated website comes first: it is
    the business naming its own site, where an email's domain is an
    inference. Free-mail domains and platform hosts never appear.

    `record_raw` is the source record's own columns, when the caller has
    them: a dataset lead's `raw` keeps eight fixed keys, and a website the
    import did not map lives only on the shared record.

    A candidate is NOT yet a domain: `settle` puts each through the existing
    acceptance rules.
    """
    domain_keys = set(business_dataset.COLUMN_ALIASES["domain"]) | set(_EXTRA_DOMAIN_KEYS)
    email_keys = set(business_dataset.COLUMN_ALIASES["email"]) | set(_EXTRA_EMAIL_KEYS)
    rows = _rows(lead, record_raw)
    found: list[tuple[str, str]] = []

    def _keep(host: str | None, source: str) -> None:
        if host and host not in {h for h, _ in found}:
            found.append((host, source))

    for row in rows:
        for name in sorted(row, key=str):
            if _key(name) in domain_keys:
                _keep(_host(row[name]), "raw")
    _keep(_email_host(lead.email), "email")
    for row in rows:
        for name in sorted(row, key=str):
            if _key(name) in email_keys:
                _keep(_email_host(row[name]), "email")
    return found


# --------------------------------------------------------------------------
# One lead
# --------------------------------------------------------------------------


def judge(lead: Lead, domain: str | None, organization: str | None,
          allowed: set[str] | None) -> tuple[bool, str | None]:
    """The EXISTING acceptance rules, in the order `resolve_domains` applies
    them: the name, then the place. (accepted, refusal reason)."""
    if not domain or not domain_lookup.names_match(lead.company, organization, domain):
        return False, RESULT_REJECTED
    ok, reason = domain_lookup.geography_allows(lead, domain, allowed)
    return (True, None) if ok else (False, reason or RESULT_REJECTED)


def _previously_answered(lead: Lead) -> bool:
    record = (lead.enrichment_json or {}).get("domain_lookup")
    return isinstance(record, dict) and record.get("result") in _ANSWERED


def settle(lead: Lead, *, allowed: set[str] | None = None, lookup=None,
           may_look_up: bool = False, record_raw: dict | None = None) -> dict:
    """One lead, completely: free candidates, then at most ONE paid lookup.

    `lookup` is the caller's paid lookup, `company -> (domain, organization)`
    or a `DomainMatch`. It is invoked only when `may_look_up` is True, no free
    candidate was accepted, the lead names a company and no earlier lookup
    already answered for it. `record["paid"]` says whether it was invoked.

    Returns the outcome; changes nothing.
    """
    record: dict = {"lead_id": lead.id, "outcome": NO_CANDIDATE, "domain": None,
                    "source": None, "reason": None, "organization": None,
                    "geography": domain_lookup.geography_basis(lead, allowed),
                    "free_rejected": [], "paid": False, "match": None}
    if not needs_domain(lead):
        record["outcome"] = ALREADY_HAD
        record["domain"] = stored_domain(lead) or None
        return record

    for domain, source in free_candidates(lead, record_raw):
        accepted, reason = judge(lead, domain, None, allowed)
        if accepted:
            record.update(outcome=FOUND_FREE, domain=domain, source=source)
            return record
        record["free_rejected"].append({"domain": domain, "source": source,
                                        "reason": reason})

    refused = record["free_rejected"]
    if refused:
        record.update(outcome=REJECTED, reason=refused[0]["reason"])
    if lookup is None or not (lead.company or "").strip():
        return record
    if _previously_answered(lead):
        record["outcome"] = PREVIOUSLY_LOOKED_UP
        return record
    if not may_look_up:
        record["outcome"] = NOT_LOOKED_UP_BUDGET
        return record

    record["paid"] = True
    try:
        match = DomainMatch.coerce(lookup(lead.company))
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 -- an outcome, never a failed run
        # The class only: provider text is never stored or logged.
        logger.warning("lead_domain_search_lookup_error", lead_id=str(lead.id),
                       error=type(exc).__name__)
        record.update(outcome=LOOKUP_ERROR, reason="error")
        return record
    domain = (match.domain or "").strip().lower() or None
    record.update(match=match, organization=match.organization)
    if not domain:
        record.update(outcome=NO_CANDIDATE, reason=RESULT_NOT_FOUND)
        return record
    accepted, reason = judge(lead, domain, match.organization, allowed)
    if accepted:
        record.update(outcome=FOUND_PAID, domain=domain, source="paid", reason=None)
    else:
        record.update(outcome=REJECTED, reason=reason)
    return record


# --------------------------------------------------------------------------
# One batch
# --------------------------------------------------------------------------


def run(db: Session, batch: LeadBatch, *, owner_id, after_id,
        monthly_budget_usd=DEFAULT_MONTHLY_BUDGET_USD, spent_this_month_usd=0,
        price_per_lookup_usd=0, lookup=None, limit: int = CHUNK,
        on_settled=None, already_settled=frozenset()) -> dict:
    """Settle up to `limit` domain-less leads of this batch, one completely
    before the next (M-92), and report. Writes nothing.

    `after_id` is REQUIRED and has no default: None means "from the start of
    the batch", and the caller has to say so. Any other value is the
    `next_after_id` an earlier call returned; this call looks only at leads
    after it. The result's `next_after_id` is the last lead this call looked
    at (or `after_id` unchanged when it looked at none), and `more` says
    whether leads remain beyond it. A caller that loops must pass the cursor
    on -- calling again with the same `after_id` looks at the same leads
    again, which is now a visible choice instead of a silent default.

    `already_settled`: ids to leave out as well (at most
    `MAX_ALREADY_SETTLED`), for leads the caller settled and the cursor has
    not passed.

    THE BUDGET: `spent_this_month_usd` is read once, by the caller. Two runs
    at the same time can each spend the same remainder. Not safe under
    concurrency; see the module docstring.

    `lookup` is invoked at most `plan(...)["lookups"]` times. A lookup that
    raises ends the paid lookups of THIS run (a paused provider is not asked
    again for every remaining lead, M-90); the remaining leads still get
    their free candidates.

    `on_settled(lead, record)` is called as soon as a lead is settled and
    before the next lead is looked at, so the caller can persist a paid
    answer before paying for the next one.
    """
    if not enabled(db):
        return {"skipped": "disabled"}
    settled = set(already_settled or ())
    if len(settled) > MAX_ALREADY_SETTLED:
        raise ValueError(f"already_settled holds more than {MAX_ALREADY_SETTLED} ids: "
                         "use the cursor (after_id) to move through a batch")
    budget = plan(db, batch, owner_id=owner_id, monthly_budget_usd=monthly_budget_usd,
                  spent_this_month_usd=spent_this_month_usd,
                  price_per_lookup_usd=price_per_lookup_usd)
    counts = {code: 0 for code in OUTCOMES}
    counts[ALREADY_HAD] = _count_with_domain(db, batch.id, owner_id=owner_id)
    lead_ids = batch_lead_ids_needing_domain(db, batch.id, owner_id=owner_id,
                                             limit=limit + 1, after_id=after_id,
                                             exclude_ids=settled)
    more = len(lead_ids) > limit
    looked_at = lead_ids[:limit]
    allowed = domain_lookup._allowed_countries(db, batch) if lead_ids else set()

    paid = 0
    paused = False
    records: list[dict] = []
    for lead_id in looked_at:
        lead = db.get(Lead, lead_id)
        if lead is None or lead.status is LeadStatus.DROPPED:
            continue
        record = settle(lead, allowed=allowed, lookup=lookup,
                        may_look_up=not paused and paid < budget["lookups"])
        if record["paid"]:
            paid += 1
        if record["outcome"] == LOOKUP_ERROR:
            paused = True
        elif paused and record["outcome"] == NOT_LOOKED_UP_BUDGET:
            record["outcome"] = NOT_LOOKED_UP_PAUSED
        counts[record["outcome"]] += 1
        records.append(record)
        if on_settled is not None:
            on_settled(lead, record)
    return {"plan": budget, "counts": counts, "paid_lookups": paid, "leads": records,
            "more": more, "next_after_id": looked_at[-1] if looked_at else after_id}
