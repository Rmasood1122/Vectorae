# Lead hygiene (2026-12-29)

**Status:** built on `claude/outreach-hygiene`, on top of `claude/sending-ramp`. Not merged, not deployed. No migration.

A first, automatic email is not written to a lead when:

| Problem | Example | Why code |
|---|---|---|
| The company is blank | | `lead_no_company` |
| The address is a shared inbox | press@, info@, sales-team@ | `lead_shared_inbox` |
| The address is only the company's name | hajoca.corporation@ at Hajoca Corporation | `lead_company_address` |

The third rule matches only the whole name of two words or more, or the name with its legal form.
smith@smithplumbing.com passes. So does john.smith@ at John Smith LLC when the lead is John Smith.

- **Enrolment** skips the lead. The reason is counted in the log, and in `skipped` in the answer of
  `POST /sequences/{id}/enroll` and of the two connector tools that enrol. Autopilot and a standing sequence
  leave the lead out before they choose who is next, so it takes nobody's place.
- **Sending** holds a step 1 that was queued before this rule (`held_unfit_lead`) and looks again every day.
- Nothing is dropped, and the suppression list is not touched. When the lead is corrected, it is enrolled at the
  next enrolment, or its held email goes out at the next daily look.
- Not judged: later steps, replies, other channels, a business's own customers, people picked from the user's
  own email contacts, and text that a person approved or asked to send again.
- Switch: `lead_hygiene_enabled` in /admin/settings, on by default. If the check cannot run, nothing is sent.

Code: `app/services/lead_hygiene.py` (problem).

## Addresses in another country

Not changed. The check in `docs/features/contact-gap-and-queue.md` holds .uk, .ca, .za and .fr for a US
strategy. It does **not** stop them when the strategy has no location, or only city names; or when the lead's
own record names that country.

## Open

- No screen or route changes a lead's company or email yet, so a correction needs a new import or an operator.
- A trade business that publishes only info@ or office@ gets no first email while the switch is on.
- The tests are not in the sealed list (GAP-GATE-06).

## Tests

`tests/test_lead_hygiene.py`.
