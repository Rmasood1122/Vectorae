"""Adapter foundation — interfaces, shared data types, plug-in registry.

Every lead-sourcing or email-verification provider (Apollo, Hunter, and
later LinkedIn/HubSpot/...) implements one of the abstract interfaces
below and registers itself. Core logic (Celery lead tasks, API endpoints)
only ever talks to these interfaces — adding a provider never touches
core code (project knowledge, section E: adapter pattern).
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import ClassVar, NamedTuple

from app.db.models import LeadStatus

# --------------------------------------------------------------------------
# Shared data types (provider-agnostic)
# --------------------------------------------------------------------------


@dataclass
class RawLead:
    """A person as returned by a lead source's search, pre-enrichment."""

    source: str                       # provider key, e.g. "apollo"
    external_id: str | None = None    # provider's person id (dedupe key)
    full_name: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    title: str | None = None
    company: str | None = None
    company_domain: str | None = None
    email: str | None = None
    phone: str | None = None
    raw: dict = field(default_factory=dict)  # full provider payload


@dataclass
class EnrichedLead(RawLead):
    """A RawLead plus the provider's enrichment payload."""

    enrichment: dict = field(default_factory=dict)

    @classmethod
    def from_raw(cls, lead: RawLead, enrichment: dict) -> "EnrichedLead":
        return cls(
            source=lead.source,
            external_id=lead.external_id,
            full_name=lead.full_name,
            first_name=lead.first_name,
            last_name=lead.last_name,
            title=lead.title,
            company=lead.company,
            company_domain=lead.company_domain,
            email=lead.email,
            phone=lead.phone,
            raw=lead.raw,
            enrichment=enrichment,
        )


@dataclass(frozen=True)
class PersonCandidate:
    """One person a provider's DOMAIN search returned, provider-agnostic.

    Hunter's domain-search `emails[]` carries a name, a position, a seniority
    band and a decision-maker flag per person; the fields below are the ones
    any decision is allowed to rest on. `type` is "personal" or "generic" --
    a generic mailbox (info@, sales@) has no human behind it, so it can never
    supply a role to address (see app/services/domain_lookup.py).

    Nothing here is trusted as a FACT about the lead: a position returned for
    a company's domain is INFERRED evidence about whoever Hunter named, and
    only the caller knows whether that is this lead's person.
    """

    email: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    position: str | None = None
    seniority: str | None = None          # executive | senior | junior | None
    department: str | None = None
    decision_maker: bool = False
    confidence: int | None = None         # provider confidence 0-100
    type: str | None = None               # personal | generic
    linkedin: str | None = None

    @property
    def full_name(self) -> str | None:
        name = " ".join(p for p in ((self.first_name or "").strip(),
                                    (self.last_name or "").strip()) if p)
        return name or None


class DomainMatch(NamedTuple):
    """What a domain lookup by COMPANY NAME answered.

    A NamedTuple so the two fields the lookup has always returned keep their
    positions, and the people it used to discard are a third field rather
    than a second call. `coerce` accepts a bare ``(domain, organization)``
    pair, because an adapter (or an injected fake) that predates the people
    is still a valid implementation -- the domain path must never depend on
    them.
    """

    domain: str | None = None
    organization: str | None = None
    candidates: tuple[PersonCandidate, ...] = ()

    @classmethod
    def coerce(cls, result) -> "DomainMatch":
        if isinstance(result, cls):
            return result
        if result is None:
            return cls()
        domain, organization, candidates = (list(result) + [None, None, None])[:3]
        return cls(domain, organization, tuple(candidates or ()))


class EmailVerificationStatus(str, Enum):
    DELIVERABLE = "deliverable"
    RISKY = "risky"
    UNDELIVERABLE = "undeliverable"
    UNKNOWN = "unknown"


# Project-knowledge mapping: deliverable -> verified, risky -> flagged,
# undeliverable -> dropped. UNKNOWN stays flagged for a human decision.
VERIFICATION_TO_LEAD_STATUS: dict[EmailVerificationStatus, LeadStatus] = {
    EmailVerificationStatus.DELIVERABLE: LeadStatus.VERIFIED,
    EmailVerificationStatus.RISKY: LeadStatus.FLAGGED,
    EmailVerificationStatus.UNDELIVERABLE: LeadStatus.DROPPED,
    EmailVerificationStatus.UNKNOWN: LeadStatus.FLAGGED,
}


@dataclass
class VerificationResult:
    email: str
    status: EmailVerificationStatus
    score: int | None = None          # provider confidence 0-100 when given
    raw: dict = field(default_factory=dict)

    @property
    def lead_status(self) -> LeadStatus:
        return VERIFICATION_TO_LEAD_STATUS[self.status]


# --------------------------------------------------------------------------
# Interfaces
# --------------------------------------------------------------------------


class LeadSource(ABC):
    """A provider that can find and enrich people matching an ICP."""

    provider: ClassVar[str]  # unique registry key, e.g. "apollo"

    @abstractmethod
    def search(self, icp_criteria: dict, max_leads: int) -> list[RawLead]:
        """Find people matching the ICP criteria. Must respect max_leads."""

    @abstractmethod
    def enrich(self, lead: RawLead) -> EnrichedLead:
        """Enrich one lead. Implementations MUST cache so the same
        person/company is never paid for twice."""

    @abstractmethod
    def health_check(self) -> bool:
        """Cheap call proving auth + connectivity."""


class EmailVerifier(ABC):
    """A provider that finds and verifies email addresses."""

    provider: ClassVar[str]

    @abstractmethod
    def find_email(self, full_name: str, domain: str) -> str | None:
        """Best-guess email for a person at a domain, or None."""

    @abstractmethod
    def verify(self, email: str) -> VerificationResult:
        """Verify deliverability. Every email must pass through this
        before any later milestone may use it."""

    @abstractmethod
    def health_check(self) -> bool:
        ...


# --------------------------------------------------------------------------
# Registry — new providers plug in without touching core logic
# --------------------------------------------------------------------------

_LEAD_SOURCES: dict[str, type[LeadSource]] = {}
_EMAIL_VERIFIERS: dict[str, type[EmailVerifier]] = {}


def register_lead_source(cls: type[LeadSource]) -> type[LeadSource]:
    """Class decorator: @register_lead_source above a LeadSource subclass."""
    key = getattr(cls, "provider", None)
    if not key:
        raise ValueError(f"{cls.__name__} must define a `provider` key")
    if key in _LEAD_SOURCES:
        raise ValueError(f"lead source '{key}' registered twice")
    _LEAD_SOURCES[key] = cls
    return cls


def register_email_verifier(cls: type[EmailVerifier]) -> type[EmailVerifier]:
    key = getattr(cls, "provider", None)
    if not key:
        raise ValueError(f"{cls.__name__} must define a `provider` key")
    if key in _EMAIL_VERIFIERS:
        raise ValueError(f"email verifier '{key}' registered twice")
    _EMAIL_VERIFIERS[key] = cls
    return cls


def get_lead_source(provider: str, **kwargs) -> LeadSource:
    try:
        return _LEAD_SOURCES[provider](**kwargs)
    except KeyError:
        raise KeyError(
            f"unknown lead source '{provider}' — registered: {sorted(_LEAD_SOURCES)}"
        ) from None


def get_email_verifier(provider: str, **kwargs) -> EmailVerifier:
    try:
        return _EMAIL_VERIFIERS[provider](**kwargs)
    except KeyError:
        raise KeyError(
            f"unknown email verifier '{provider}' — registered: {sorted(_EMAIL_VERIFIERS)}"
        ) from None


def registered_lead_sources() -> list[str]:
    return sorted(_LEAD_SOURCES)


def registered_email_verifiers() -> list[str]:
    return sorted(_EMAIL_VERIFIERS)
