# Activate / Enroll leads with a picker

**Route** `POST /sequences/{sequence_id}/enroll` (`EnrollRequest.lead_ids`, existing route, new optional field) · **Service** `sequence_engine.enroll_leads` (`lead_ids` param already existed, used by Autopilot; now reachable from this route too) · **Frontend** `frontend/src/components/campaigns/EnrollLeadsModal.tsx`, wired from the campaigns page's sequences tab · **Tests** `tests/test_sequences.py` (`TestEnrollment`), `src/tests/EnrollLeadsModal.test.tsx` · **Rules** R-C4, R-C6

## The gap

The campaigns page's sequences tab (`SequencesPanel`) only had a Delete button per sequence. The one way to launch or add leads to a sequence was the strategy page's `OutreachPanel`, and that enrolls every `verified` lead in the strategy — there was no way to pick specific leads, and no "Activate" affordance on the sequences tab itself.

There is **no separate "Activate" concept on the backend.** `app/api/sequences._launch` flips a `DRAFT`/`PENDING_APPROVAL` sequence to `ACTIVE` as a side effect of a successful enroll (`if enrolled and sequence.status in (DRAFT, PENDING_APPROVAL): sequence.status = ACTIVE`). So "Activate" and "Enroll Leads" are the same request with different bodies — enrolling with nothing selected launches the sequence to every verified lead, same as the old bulk behaviour; enrolling with specific leads ticked narrows it to those.

## What shipped

- `EnrollRequest` gained `lead_ids: list[uuid.UUID] | None`. `sequence_engine.enroll_leads` already scopes its candidate query to `Lead.strategy_id == sequence.strategy_id` **before** applying the `lead_ids` filter, so naming another strategy's or account's lead id enrolls nobody rather than leaking across tenants (R-C4) — this is structural, not newly added, and is proven by `test_enroll_with_another_strategys_lead_id_is_a_no_op`.
- `EnrollLeadsModal` lists the strategy's `verified` leads with checkboxes (via the existing `GET /strategies/{id}/leads?status=verified`), the same lawful-basis confirmation checkbox `OutreachPanel` already requires, and submits through the existing `enroll` endpoint via the new `useEnrollSequence` hook.
- `SequencesPanel` (campaigns page, "sequences" tab) now shows an **Activate** button for `draft`/`pending_approval` sequences and an **Enroll leads** button for any sequence — both open the same modal. "Activate" is just the same modal with nothing pre-ticked.
- Manager approval (`_request_approval`/`approve_sequence`) persists `lead_ids` in `approval_payload_json` so an SDR's picked leads survive to the manager's approval, rather than being silently widened to every verified lead.

## Limits (unchanged)

Every existing enroll gate still applies unchanged to a `lead_ids` enrollment: `ENROLLABLE_STATUSES` (verified only), suppression, exclusion lists, lawful-basis confirmation, verified strategy + active campaign, the adversarial review gate, and manager approval in a workspace that requires it. This feature adds no new gate on the send path (R-L1) — it only narrows which rows the existing gate is applied to.
