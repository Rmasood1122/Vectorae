"""Lead source "dataset": the shared business dataset, filtered per strategy.

Lives in app/services, not app/integrations: it reaches no outside service
(app/integrations holds external data processors, see the privacy policy).

Spec: docs/features/business-dataset.md. The rows were imported once by an
admin (app/services/business_dataset.py); this adapter only READS them. It
makes no network call and spends no credit: search() is a database query and
enrich() returns what the record already holds -- it never invents an email,
domain or title the source did not give.

Everything after search() is the normal chain in app/workers/lead_tasks.py:
suppression (email, phone), guardrails, plan limits and dedupe at sourcing;
then email finding and verification. A record with no email and no domain is
dropped there as `no_email_found`, exactly like any other provider's lead.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from app.db.models import BusinessRecord
from app.integrations.base import EnrichedLead, LeadSource, RawLead, register_lead_source
from app.services import business_dataset


def record_to_raw(record: BusinessRecord) -> RawLead:
    """One business record as a lead. external_id is the record id (32 hex
    characters) so a strategy never gets the same record twice."""
    from app.services.domain_lookup import person_name  # noqa: PLC0415

    # Registries write people as "SMITH, JOHN A"; a message says "Hi John".
    name = person_name(record.contact_name)
    first = last = None
    if name and " " in name:
        first, last = name.split(" ", 1)
    return RawLead(
        source=business_dataset.SOURCE,
        external_id=record.id.hex,
        full_name=name,
        first_name=first,
        last_name=last,
        # The source's title where it gives one, never guessed. An empty
        # title holds the lead at FLAGGED for a person to judge (#282), so
        # dropping one the source DID give made every dataset lead unmailable.
        title=record.title or None,
        company=record.business_name or name,
        company_domain=record.domain,
        email=record.email,
        phone=record.phone,
        raw={
            "dataset_id": str(record.dataset_id),
            "external_key": record.external_key,
            "industry": record.industry,
            "city": record.city,
            "state": record.state,
            "county": record.county,
            "postal_code": record.postal_code,
            "country": record.country,
        },
    )


@register_lead_source
class DatasetLeadSource(LeadSource):
    provider = business_dataset.SOURCE

    def __init__(self, session: Session | None = None,
                 strategy_id: uuid.UUID | None = None,
                 require_business: bool = True) -> None:
        self.session = session
        self.strategy_id = strategy_id
        self.require_business = require_business

    def _db(self) -> Session:
        if self.session is None:
            raise RuntimeError("the dataset lead source needs a database session")
        return self.session

    def search(self, icp_criteria: dict, max_leads: int) -> list[RawLead]:
        records = business_dataset.search(
            self._db(), icp_criteria or {}, max_leads, strategy_id=self.strategy_id,
            require_business=self.require_business)
        return [record_to_raw(r) for r in records]

    #: A business-registry row names a company, never a person, so this source
    #: cannot answer a champion/decision-maker role check. champion_tracker
    #: reads this and spends nothing rather than recording a false `not_found`.
    provides_person = False

    def enrich(self, lead: RawLead) -> EnrichedLead:
        # state and postal_code travel with the city: the United States is a
        # multi-zone country, so a payload naming only the country cannot give
        # the lead a timezone and the send window falls back to UTC, whose
        # 09:00 opens at 04:00 US Eastern (GAP-OUT-12). The state is produced
        # upstream (business_dataset.normalise) and was being discarded here --
        # M-52's shape.
        return EnrichedLead.from_raw(lead, {"organization": {
            "industry": lead.raw.get("industry"),
            "city": lead.raw.get("city"),
            "state": lead.raw.get("state"),
            "postal_code": lead.raw.get("postal_code"),
            "country": lead.raw.get("country"),
        }})

    def health_check(self) -> bool:
        return business_dataset.count(self._db(), {}, require_business=False) > 0
