"""May a cold, automatic FIRST email be written to this lead at all?

Spec: docs/features/lead-hygiene.md. Setting:
`lead_hygiene_enabled` (/admin/settings, default on).

Three leads are not written to: one with no company, one whose address is a
shared inbox (press@, info@), and one whose address is only the company's own
name (hajoca.corporation@hajoca.com). The model has nobody to write to and
nothing true to say to them, and they are the ones that bounce and complain.

Asked at enrolment (sequence_engine.enroll_leads skips and counts) and again
before a queued step 1 is sent (outreach_tasks holds it). Nothing is dropped or
suppressed: the lead is read again each time, so a corrected one goes on.

Never asked for replies, later steps, other channels, a business's own
customers, or people the user picked from their own email contacts.
"""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

SETTING = "lead_hygiene_enabled"

NO_COMPANY = "no_company"
ROLE_INBOX = "role_inbox"
COMPANY_ADDRESS = "company_address"

#: `messages.error` of a held step 1, by problem. why_reasons matches these.
NO_COMPANY_ERROR_PREFIX = "lead has no company: "
ROLE_INBOX_ERROR_PREFIX = "lead has a shared inbox: "
COMPANY_ADDRESS_ERROR_PREFIX = "lead has a company address: "
ERRORS: dict[str, str] = {
    NO_COMPANY: f"{NO_COMPANY_ERROR_PREFIX}there is nothing to write about, so the first "
                "email waits until the company is filled in",
    ROLE_INBOX: f"{ROLE_INBOX_ERROR_PREFIX}the address belongs to a team, not a person, so "
                "the first email waits until the lead has a person's address",
    COMPANY_ADDRESS: f"{COMPANY_ADDRESS_ERROR_PREFIX}the address is only the company's name, so "
                     "the first email waits until the lead has a person's address",
}
ERROR_PREFIXES = (NO_COMPANY_ERROR_PREFIX, ROLE_INBOX_ERROR_PREFIX, COMPANY_ADDRESS_ERROR_PREFIX)


def enabled(db: Session) -> bool:
    from app.services import system_settings  # noqa: PLC0415

    return bool(system_settings.get(db, SETTING))


def problem(lead) -> str | None:
    """NO_COMPANY, ROLE_INBOX, COMPANY_ADDRESS, or None for a lead that may be
    written to. Reads `source`, `company`, `email` and `full_name` only."""
    from app.services import email_network_filter, email_network_messages  # noqa: PLC0415
    from app.services import local_business  # noqa: PLC0415

    if lead.source in (local_business.CUSTOMER_SOURCE, email_network_messages.LEAD_SOURCE):
        return None
    if not (lead.company or "").strip():
        return NO_COMPANY
    email = (lead.email or "").strip().lower()
    if email_network_filter.is_role_inbox(email):
        return ROLE_INBOX
    if _is_company_address(email, lead.company, lead.full_name):
        return COMPANY_ADDRESS
    return None


def unfit_ids(db: Session, leads) -> set:
    """The ids among `leads` that get no first email; empty when switched off.
    Autopilot must not mark them unreachable: that is for good."""
    return {lead.id for lead in leads if problem(lead) is not None} if enabled(db) else set()


def _is_company_address(email: str, company: str, full_name: str | None) -> bool:
    """Is the part before the @ the WHOLE company name -- of two words or more,
    or one word with its legal form? smith@smithplumbing.com is one word of the
    name and passes; so does john.smith@ at John Smith LLC when the lead is John
    Smith, because there the company is named after the person."""
    from app.services import guardrails, person_names  # noqa: PLC0415

    local = re.findall(r"[a-z0-9]+", email.rpartition("@")[0].split("+")[0])
    name = (guardrails.normalize_company(company) or "").split()
    if not local or not name:
        return False
    if person_names.greeting_name(full_name):
        person = re.findall(r"[a-z0-9]+", full_name.lower())
        if set(name) <= set(person) or "".join(local) in "".join(person):
            return False
    joined, core = "".join(local), "".join(name)
    if len(name) > 1 and joined == core:
        return True
    forms = person_names.LEGAL_FORMS | guardrails.LEGAL_SUFFIXES
    if len(local) > 1 and local[-1] in forms and "".join(local[:-1]) == core:
        return True
    # Run together, a short form is part of a word: marco@ is not "Mar Co".
    return any(joined == core + form for form in forms if len(form) > 2)
