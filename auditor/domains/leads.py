"""Domain 5 of 7 -- leads: supply and qualification, up to a mailable lead.

Blind to mailboxes, cadence, copy, spend, jobs and identity. It can say a
lead is unscored or unmailable; it cannot say whether anyone wrote to it.
"""
from __future__ import annotations

from auditor.collect import View, whole
from auditor.record import Evidence, Observation, Subject

READS = frozenset({"list_leads", "list_strategies"})
DOMAIN = "leads"
CHECKS = frozenset({
    "leads_unscored",
    "verified_lead_without_email",
    "verified_lead_without_title",
})

#: `ENROLLABLE_STATUSES` is exactly {VERIFIED}, and the verification gate
#: holds a title-less lead at FLAGGED -- so a lead with no title is
#: unmailable, however good it is.
VERIFIED = "verified"


def _subject(key: str) -> Subject:
    return Subject("account", "self", key)


def _untrusted(lead: dict, field: str):
    return ((lead.get("untrusted_content") or {}).get(field)
            or lead.get(field))


def run(view: View, *, now: str) -> list[Observation]:
    out: list[Observation] = []
    leads = whole(view.call("list_leads"))
    if not leads:
        return out

    unscored = [x for x in leads if x.get("fpta_overall") is None]
    if unscored:
        out.append(Observation(
            check_id="leads_unscored", domain=DOMAIN,
            subject=_subject("unscored"),
            statement=(
                f"{len(unscored)} of {len(leads)} leads carry no F-P-T-A score, "
                f"so any ranking or 'best leads first' over this pool is "
                f"ordering by arrival, not by fit."),
            evidence=[Evidence("count", "leads with fpta_overall IS NULL",
                               observed_value=f"{len(unscored)} of {len(leads)}")],
            suggested_fix=("Rescore the pool -- it costs one model call per "
                           "lead, so decide the spend first.")))

    verified = [x for x in leads if x.get("status") == VERIFIED]
    no_email = [x for x in verified if not _untrusted(x, "email")]
    if no_email:
        out.append(Observation(
            check_id="verified_lead_without_email", domain=DOMAIN,
            subject=_subject("verified_no_email"),
            statement=(
                f"{len(no_email)} of {len(verified)} verified leads carry no "
                f"email address, so they are counted as mailable and cannot be "
                f"mailed."),
            evidence=[Evidence("count", "leads status=verified with no email",
                               observed_value=str(len(no_email)))],
            suggested_fix="Re-run the email find for those leads."))

    no_title = [x for x in verified if not _untrusted(x, "title")]
    if no_title:
        out.append(Observation(
            check_id="verified_lead_without_title", domain=DOMAIN,
            subject=_subject("verified_no_title"),
            statement=(
                f"{len(no_title)} of {len(verified)} verified leads carry no "
                f"job title. A title-less lead is held by the verification gate, "
                f"and an unknown title scores ABOVE a known junior one -- so "
                f"missing data outranks known-bad data."),
            evidence=[Evidence("count", "leads status=verified with no title",
                               observed_value=str(len(no_title)))],
            suggested_fix=("Supply the title at the source rather than relaxing "
                           "the gate.")))
    return out
