"""Turn a user's own LinkedIn connections into mailable leads.

Spec: docs/features/linkedin-connection-enrichment.md.

WHY. The Connections export LinkedIn gives you carries names, companies and
job titles -- and the email column is discarded at parse time and always
will be (app/services/linkedin_network.py, `email=None`; the sealed
tests/test_linkedin_l3_attestation.py::TestNeverEmail pins it). So a
connection has never been mailable, and `convert_connections_to_leads`
answered every request with `skipped_no_email`.

WHAT CHANGED. The address is no longer taken from the file. It is FOUND, by
the same two providers the product already pays for every other lead:
Apollo people/match on (first name, last name, company), then Hunter
find_domain + find_email when Apollo has no unlocked address. The connection
row is never written to -- `LinkedInConnection.email` stays NULL, so the
privacy boundary the import promised is untouched. Only the new `Lead` row
carries an address, and it carries provenance saying which provider found it.

WHAT THIS DOES NOT DECIDE. Nothing here sends. A lead lands at EMAIL_FOUND
and goes through the ordinary verification stage; only VERIFIED leads can be
enrolled, through the campaign's normal launch, under the daily send
approval. Every existing guard applies unchanged (R-L1).

COST. Both providers are billed per lookup. The caller is expected to run
`dry_run=True` first and read `would_enrich`; `spend_guard` still bounds the
batch, and `max_connections` bounds this call.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_logger
from app.db.models import (
    BatchStage,
    Lead,
    LeadBatch,
    LeadStatus,
    LinkedInConnection,
    LinkedInConnectionMatch,
    Strategy,
    User,
)
from app.integrations.base import DomainMatch, RawLead
from app.services import email_network_filter as flt
from app.services import linkedin_profile
from app.services import provenance
from app.services.email_network_messages import country_for_domain

logger = get_logger(__name__)

#: `Lead.source` for everything this module creates. Distinct from
#: "email_network" so the two private-network paths stay separable in
#: reporting, and so recovery can tell them apart.
LEAD_SOURCE = "linkedin_connection"

#: Canada. CASL needs express or implied consent, and a LinkedIn connection
#: is neither -- implied consent wants an existing business relationship
#: (a purchase or enquiry inside 24 months) or a conspicuously published
#: address. Nothing on the send path checks CASL today (the email-network
#: path checks it at its own door, `email_network_messages.contact_block`),
#: so a Canadian connection would otherwise be mailed with no basis at all.
#: Excluded here with a NAMED reason so it is recoverable, not silently lost.
CASL_COUNTRIES = frozenset({"CA"})

#: One call never enriches more than this. Both providers charge per lookup,
#: so an unbounded call is an unbounded bill.
MAX_CONNECTIONS = 500

#: Why a connection produced no lead. Each is recoverable by re-running
#: except `suppressed`, which is a person's decision (lead_recovery.TERMINAL).
NO_DOMAIN = "no_domain"
NO_EMAIL_FOUND = "no_email_found"
PROVIDER_ERROR = "enrichment_error"
SUPPRESSED = "suppressed"
CASL_NO_CONSENT = "casl_no_consent"
ALREADY_A_LEAD = "already_a_lead"


def _name_parts(full_name: str | None) -> tuple[str | None, str | None]:
    """'Dana Okafor' -> ('Dana', 'Okafor'). There is no first_name column on
    a connection, and a one-word name has no surname (M-55)."""
    words = [w for w in (full_name or "").split(" ") if w]
    if not words:
        return None, None
    if len(words) == 1:
        return words[0], None
    return words[0], words[-1]


def _raw_lead(conn: LinkedInConnection) -> RawLead:
    first, last = _name_parts(conn.full_name)
    return RawLead(source=LEAD_SOURCE, full_name=conn.full_name, first_name=first,
                   last_name=last, title=conn.position, company=conn.company)


def find_email(conn: LinkedInConnection, *, apollo, hunter) -> dict:
    """Apollo first, Hunter second. Returns what was found and who found it.

    Never raises: a provider fault is reported as `reason=enrichment_error`
    so one bad lookup cannot end the batch (GAP-LV-01's lesson -- a silent
    provider failure that reads like a clean negative is the expensive bug).
    """
    out: dict = {"email": None, "domain": None, "provider": None, "reason": None}
    raw = _raw_lead(conn)
    if not raw.company:
        out["reason"] = NO_DOMAIN
        return out

    if apollo is not None:
        try:
            enriched = apollo.enrich(raw)
            if enriched.email:
                out.update(email=enriched.email, domain=enriched.company_domain,
                           provider="apollo")
                return out
            out["domain"] = enriched.company_domain or None
        except Exception:
            logger.exception("linkedin_enrich apollo failed connection=%s", conn.id)
            out["reason"] = PROVIDER_ERROR

    if hunter is None:
        out["reason"] = out["reason"] or NO_EMAIL_FOUND
        return out
    try:
        domain = out["domain"]
        if not domain:
            # find_domain also returns the people the same response carried;
            # this path only needs the domain (it already has a person).
            domain = DomainMatch.coerce(hunter.find_domain(raw.company)).domain
        if not domain:
            out["reason"] = NO_DOMAIN
            return out
        out["domain"] = domain
        email = hunter.find_email(raw.full_name or "", domain)
        if email:
            out.update(email=email, provider="hunter", reason=None)
        else:
            out["reason"] = NO_EMAIL_FOUND
    except Exception:
        logger.exception("linkedin_enrich hunter failed connection=%s", conn.id)
        out["reason"] = PROVIDER_ERROR
    return out


#: Which provenance source names the provider that found the address. Hunter's
#: find_email returns a PATTERN-derived address, not a verified one -- the
#: verify stage decides that -- so it is recorded as such and never as
#: HUNTER_VERIFIED.
_EMAIL_PROVENANCE = {"apollo": provenance.APOLLO, "hunter": provenance.HUNTER_PATTERN}


def _matched_connections(db: Session, user: User, strategy: Strategy,
                         min_score: int) -> list[LinkedInConnection]:
    rows = db.execute(
        select(LinkedInConnection)
        .join(LinkedInConnectionMatch,
              LinkedInConnectionMatch.connection_id == LinkedInConnection.id)
        .where(LinkedInConnectionMatch.user_id == user.id,
               LinkedInConnection.user_id == user.id,          # R-C4, both sides
               LinkedInConnectionMatch.product_id == strategy.product_id,
               LinkedInConnectionMatch.score >= min_score)
        .order_by(LinkedInConnectionMatch.score.desc(), LinkedInConnection.full_name)
    ).scalars().all()
    return list(rows)


def convert(db: Session, user: User, strategy: Strategy, *, min_score: int,
            max_connections: int = MAX_CONNECTIONS, dry_run: bool = True,
            apollo=None, hunter=None) -> dict:
    """Enrich matched connections and create leads for the ones with an address.

    `dry_run=True` (the default) counts what WOULD be enriched and spends
    nothing: both providers are billed per lookup, so the bill is answerable
    before it is incurred. The caller has already ownership-checked `strategy`.
    """
    from app.workers.lead_tasks import strategy_lead_room

    matched = _matched_connections(db, user, strategy, min_score)
    room = strategy_lead_room(db, strategy.id)
    budget = min(max_connections, MAX_CONNECTIONS)
    if room is not None:
        budget = min(budget, room)
    picked = matched[:budget]

    if dry_run:
        return {"dry_run": True, "strategy_id": str(strategy.id),
                "total_matched": len(matched), "would_enrich": len(picked),
                "capped_by": ("plan_lead_room" if room is not None and room < max_connections
                              else "max_connections" if len(matched) > budget else None),
                "created": 0, "skipped": {}}

    if apollo is None or hunter is None:
        from app.integrations.apollo import ApolloAdapter
        from app.integrations.hunter import HunterAdapter
        apollo = apollo or ApolloAdapter()
        hunter = hunter or HunterAdapter()

    found: list[tuple[LinkedInConnection, dict]] = []
    skipped: dict[str, int] = {}

    def _skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    for conn in picked:
        result = find_email(conn, apollo=apollo, hunter=hunter)
        if not result["email"]:
            _skip(result["reason"] or NO_EMAIL_FOUND)
            continue
        country = country_for_domain(result["domain"] or "")
        if country in CASL_COUNTRIES:
            _skip(CASL_NO_CONSENT)
            continue
        found.append((conn, result))

    # Suppression and exclusion are checked on the FOUND address, in one
    # query for the batch rather than one per person.
    emails = [r["email"] for _, r in found]
    identity = flt.own_identity(db, user)
    lists = flt.load_blocklists(db, user.id, emails) if emails else None
    existing = {row for row in db.execute(
        select(Lead.email).where(Lead.strategy_id == strategy.id,
                                 Lead.email.in_(emails or [""]))).scalars().all()}

    wanted: list[tuple[LinkedInConnection, dict]] = []
    for conn, result in found:
        email = result["email"]
        if flt.static_reason(email, identity) is not None or (
                lists is not None and lists.reason(email, conn.company) is not None):
            _skip(SUPPRESSED)
        elif email in existing:
            _skip(ALREADY_A_LEAD)
        else:
            wanted.append((conn, result))
            existing.add(email)

    if not wanted:
        logger.warning("linkedin_enrich strategy=%s produced NO mailable lead from %d "
                       "connections skipped=%s", strategy.id, len(picked), skipped)
        return {"dry_run": False, "strategy_id": str(strategy.id),
                "total_matched": len(matched), "created": 0, "skipped": skipped,
                "batch_id": None}

    batch = LeadBatch(strategy_id=strategy.id, requested_leads=len(wanted),
                      icp_criteria_json=None, source_provider=LEAD_SOURCE,
                      verifier_provider=settings.email_verifier_provider)
    batch.stage = BatchStage.VERIFYING
    db.add(batch)
    db.flush()

    for conn, result in wanted:
        domain = result["domain"]
        country = country_for_domain(domain or "")
        lead = Lead(
            strategy_id=strategy.id, batch_id=batch.id, source=LEAD_SOURCE,
            external_id=None,
            full_name=(conn.full_name or None) and conn.full_name[:200],
            title=(conn.position or None) and conn.position[:200],
            company=(conn.company or None) and conn.company[:200],
            email=result["email"], status=LeadStatus.EMAIL_FOUND,
            # GAP-LI-10: the profile URL went only into enrichment_json below,
            # and `personalization_context.linkedin_url_for` looks for the key
            # `linkedin_url`, so nothing recovered it. `sequence_engine` gates a
            # LinkedIn-first sequence on `Lead.linkedin_url.isnot(None)` and
            # `linkedin_tasks.create` refuses an empty URL, so every lead this
            # path built was unreachable on LinkedIn. Canonicalised through the
            # one home of the slug rule; None for a row that had no URL, which
            # fails closed rather than inventing one.
            linkedin_url=linkedin_profile.public_profile_url(conn.profile_url),
            enrichment_json={
                "company_domain": domain,
                # The region rules (notice, no tracking pixel in the EU/UK)
                # key on this; unknown stays unknown and is treated strictest.
                **({"country": country, "country_source": "email_domain"} if country else {}),
                LEAD_SOURCE: {"connection_id": str(conn.id),
                              "profile_url": conn.profile_url,
                              "found_by": result["provider"]},
            })
        db.add(lead)
        db.flush()
        detail = "your own LinkedIn connections (exported and uploaded by you)"
        entries = {f: {"source": provenance.LINKEDIN, "value": v, "detail": detail}
                   for f, v in (("full_name", lead.full_name), ("title", lead.title),
                                ("company", lead.company)) if v}
        entries["email"] = {
            "source": _EMAIL_PROVENANCE[result["provider"]],
            "value": lead.email,
            "detail": f"found by {result['provider']} from the name and company "
                      f"(not taken from the LinkedIn file)"}
        provenance.record_many(db, lead, entries, commit=False)

    db.commit()
    logger.info("linkedin_enrich strategy=%s created=%d skipped=%s batch=%s",
                strategy.id, len(wanted), skipped, batch.id)
    return {"dry_run": False, "strategy_id": str(strategy.id),
            "total_matched": len(matched), "created": len(wanted), "skipped": skipped,
            "batch_id": str(batch.id)}
