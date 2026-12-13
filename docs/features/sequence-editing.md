# Sequence editing: name, booking link, step content

Spec for the follow-up to `docs/features/sequence-permissions.md`: owner,
manager, and a member either of them has granted `can_manage_sequences` may
rename a sequence, change its booking link, or edit a step's messaging
brief and delay -- from the web app, at any sequence status.

## What was asked for

> Build That Owner Manager and those have Permission can Edit Sequence like
> Steps Meeting link Seqence name etc.

## What already existed, and what was missing

`PATCH /sequences/{id}/steps/{step_no}` (step content) already existed and
was already gated by `_require_sequence_permission` — but no frontend code
called it at all (grepped: zero references outside `app/api/sequences.py`
and its own tests). `PATCH /sequences/{id}` existed only for `auto_enroll`;
`name` and `booking_url` were accepted on *creation* only (GAP-OUT-14): a
sequence created with no booking link, or a wrong one, sent every email
with no link and could not be corrected.

## What it does now

Backend (`app/api/sequences.py`):

- `SequencePatch` gained `name` (1-200 chars) and `booking_url` (same
  web-address check as `SequenceCreate`, via the shared
  `booking_url_or_none`; an empty string clears it).
- `update_sequence` applies them before the existing `auto_enroll` logic,
  and commits. Already gated by `_require_sequence_permission` (unchanged).
- Both fields are **content**, not shape: they are read when a message
  renders (the name in the UI, the link in the rendered body), not when a
  message is scheduled, so they stay editable at any status — the same rule
  `update_step`'s content fields already follow (GAP-OUT-05/06).
- `GET /workspaces/current` (`app/api/workspaces.py::_workspace_out`) now
  returns `can_manage_sequences` for the signed-in caller, so the web app
  can show its own edit controls to a granted sdr/viewer, not only to an
  owner or manager whose role it already knows.

Frontend:

- `frontend/src/lib/api/outreach.ts`: `updateSequenceDetails(sequenceId,
  {name?, bookingUrl?})` and `updateStepContent(sequenceId, stepNo,
  {template?, delayDays?})` — each sends only the field given.
- `frontend/src/lib/api/workspaces.ts`: `CurrentWorkspace.can_manage_sequences`.
- `frontend/src/components/campaigns/SequenceEditPanel.tsx` (new):
  `useCanManageSequences()` (owner/manager, or the grant; **fails open**
  while the workspace query hasn't resolved yet, same convention as
  `AutoEnroll.useAutoEnrollForbidden` — the server is the real gate);
  `SequenceNameEdit` (an "Edit" button on the sequence card that reveals
  name + booking-link fields); `StepContentEdit` (an "Edit" link per step
  that reveals its brief and delay). Wired into the Campaigns page's
  sequence card and step list.

## What this does not do (reported, not fixed — R-C1)

- A step's channel, WhatsApp kind/template or LinkedIn action are shape,
  not content (`STRUCTURAL_STEP_FIELDS`); the server already locks them
  once a sequence has launched, and this UI does not offer them at all —
  only `template` and `delay_days`.
- The connector gained no new tool: `sequence_ops.py`'s write tools act
  only on the caller's own account (none takes a `workspace_id`), so a
  permission check there would be a permanently-vacuous no-op, and no tool
  existed before this to rename a sequence or change its booking link
  either. Unchanged from `sequence-permissions.md`'s same finding.

## Tests

`tests/test_workspaces.py`: rename + booking-link change at a launched
(ACTIVE) status; booking_url rejects a non-address (422); an empty string
clears it; a field left out of the body is left alone; an ungranted sdr is
refused (`sequence_permission_required`) and a granted one succeeds;
`GET /workspaces/current` reports `can_manage_sequences` before and after a
grant. `frontend/src/tests/sequenceEditApi.test.ts`: the exact body each
client function sends. `frontend/src/tests/sequenceEditPanel.test.tsx`: the
Edit control's visibility by role/grant (including the fail-open case while
loading) and both forms' save/cancel behaviour.
