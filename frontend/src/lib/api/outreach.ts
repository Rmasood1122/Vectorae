import { ApiError, api } from "./client";
import type { SequenceOut, SequenceStepOut } from "./types";

/** One email step. `template` is a messaging brief; the server personalizes it
 *  per lead. */
export interface SequenceStepInput {
  step_no: number;
  template: string;
  delay_days: number;
}

export interface LeadBatch {
  id: string;
  strategy_id: string;
  stage: string;
  requested_leads: number;
}

/** Start sourcing for a VERIFIED strategy. Leads come from the shared
 *  business dataset, which is the only source.
 *
 *  There was a `source` parameter until 2026-12-12. It never reached the wire,
 *  and the server field it mirrored has been removed -- a body that carries
 *  `source` is now refused with 422, so do not add it back
 *  (docs/features/source-param-removal.md). */
export function sourceLeads(
  strategyId: string,
  maxLeads: number,
): Promise<LeadBatch> {
  const body: Record<string, unknown> = { max_leads: maxLeads };
  return api(`/strategies/${strategyId}/leads/source`, { body });
}

export function createSequence(
  strategyId: string,
  input: {
    name: string; steps: SequenceStepInput[]; bookingUrl?: string;
    /** sequence-campaign-duration: run this campaign for N days (1-365),
     *  then stop it automatically. Omitted = no limit. */
    campaignDurationDays?: number;
    /** Standing sequence: enrol this strategy's verified leads automatically
     *  for `days`. Given only when the person ticked the server's
     *  confirmation text; omitted = a plain sequence. */
    autoEnroll?: AutoEnrollOn;
  },
): Promise<SequenceOut> {
  const body: Record<string, unknown> = {
    name: input.name,
    channel: "email",
    steps: input.steps,
  };
  if (input.bookingUrl) body.booking_url = input.bookingUrl;
  if (input.campaignDurationDays) body.campaign_duration_days = input.campaignDurationDays;
  if (input.autoEnroll) Object.assign(body, autoEnrollOnBody(input.autoEnroll));
  return api(`/strategies/${strategyId}/sequences`, { body });
}

// --------------------------------------------------------------------------
// Sequence editing: name, booking link, step content (sequence-editing)
// --------------------------------------------------------------------------

/** Rename a sequence and/or change its booking link. Gated server-side to
 *  owner/manager or a member granted `can_manage_sequences`
 *  (sequence-permissions); a 403 `sequence_permission_required` means that.
 *  Takes effect at any status, launched or not -- both are content, read
 *  when a message renders, not when one is scheduled. `bookingUrl: ""`
 *  clears it; the server answers 422 for a string that is not a web
 *  address. */
export function updateSequenceDetails(
  sequenceId: string,
  input: { name?: string; bookingUrl?: string },
): Promise<SequenceOut> {
  const body: Record<string, unknown> = {};
  if (input.name !== undefined) body.name = input.name;
  if (input.bookingUrl !== undefined) body.booking_url = input.bookingUrl;
  return api(`/sequences/${sequenceId}`, { method: "PATCH", body });
}

/** Edit one step's messaging brief and/or its delay. Same permission gate as
 *  updateSequenceDetails. `template` is content and stays editable at any
 *  status (it renders per lead at send time); the server refuses changing a
 *  step's channel/kind once the sequence has launched (a queued message was
 *  already scheduled against it) -- not offered here. */
export function updateStepContent(
  sequenceId: string,
  stepNo: number,
  input: { template?: string; delayDays?: number },
): Promise<SequenceStepOut> {
  const body: Record<string, unknown> = {};
  if (input.template !== undefined) body.template = input.template;
  if (input.delayDays !== undefined) body.delay_days = input.delayDays;
  return api(`/sequences/${sequenceId}/steps/${stepNo}`, { method: "PATCH", body });
}

// --------------------------------------------------------------------------
// Standing sequence (docs/features/standing-sequence.md)
// --------------------------------------------------------------------------

/** The text a person confirms to switch automatic enrolment on, with the
 *  server's default and maximum number of days
 *  (standing_enrollment.lawful_basis). The text is legal wording owned by the
 *  server: show it word for word, and send `version` back with the switch. */
export interface StandingLawfulBasis {
  version: string;
  text: string;
  default_days: number;
  max_days: number;
}

export const getStandingLawfulBasis = () =>
  api<StandingLawfulBasis>("/launch/standing-lawful-basis");

/** Switching automatic enrolment on: for how many days, and the version of
 *  the confirmation text the person ticked. */
export interface AutoEnrollOn {
  days: number;
  confirmedVersion: string;
}

/** The four fields SequenceCreate / SequencePatch read (app/api/sequences.py).
 *  The server answers 422 `standing_confirmation_required` without the last
 *  two, or when the version is not the current one. */
function autoEnrollOnBody(on: AutoEnrollOn): Record<string, unknown> {
  return {
    auto_enroll: true,
    auto_enroll_days: on.days,
    auto_enroll_confirmed: true,
    auto_enroll_text_version: on.confirmedVersion,
  };
}

/** Switch automatic enrolment on (with the confirmation) or off (`false`) for
 *  an existing sequence. On a sequence that is already on, "on" again sets a
 *  new end date counted from now and needs the confirmation again. Off stops
 *  NEW enrolments only. A refusal comes back as an ApiError whose `detail` is
 *  the server's own sentence. */
export function setAutoEnroll(sequenceId: string, on: AutoEnrollOn | false): Promise<SequenceOut> {
  return api(`/sequences/${sequenceId}`, {
    method: "PATCH",
    body: on ? autoEnrollOnBody(on) : { auto_enroll: false },
  });
}

/** The sentence for a refused create / switch: the server's own (`api()`
 *  already turns `detail.message` into `ApiError.detail`), whatever the code
 *  -- standing_confirmation_required, standing_sequence_exists,
 *  standing_email_only, standing_autopilot_on, standing_sequence_unavailable,
 *  standing_enrollment_forbidden, or a plain 422. */
export function standingErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return error.detail || "Could not change automatic enrolment.";
  }
  return "Could not reach the server, so nothing was changed. Check your connection and try again.";
}

/** Why an automatic-enrolment run enrolled nobody, in a person's words.
 *  One entry per reason `standing_enrollment.enroll_new_leads` can store in
 *  `auto_enroll_last_reason` or return (app/services/standing_enrollment.py:
 *  the reason constants and `_refusal`); the sentences follow that module's
 *  own `_NOTICE`. `launch_refused: <text>` is handled apart, because it
 *  carries the launch gate's own sentence.
 *
 *  Kept complete by src/tests/standingSequenceApi.test.ts, which reads the
 *  reason codes out of the service's source: a reason added there without a
 *  sentence here fails that test. */
export const AUTO_ENROLL_REASON_TEXT: Record<string, string> = {
  no_new_leads: "No new verified lead was waiting to be enrolled.",
  no_standing_sequence: "Automatic enrolment was not on for any sequence of this strategy.",
  confirmation_missing:
    "No lawful-basis confirmation is stored for this sequence. Switch automatic " +
    "enrolment off and on again to confirm.",
  confirmation_stale:
    "The confirmation text has changed since it was confirmed. Switch automatic " +
    "enrolment off and on again to confirm the current text.",
  sequence_paused: "The sequence is paused.",
  sequence_completed: "The sequence is completed, so it takes no new leads.",
  sequence_pending_approval: "A launch of this sequence is waiting for a manager's approval.",
  campaign_paused: "The strategy's campaign is paused. Resume it to enrol leads again.",
  campaign_ended: "The sequence's campaign duration has ended.",
  auto_enroll_ended:
    "Automatic enrolment reached its end date. People already enrolled keep receiving " +
    "their remaining steps; nobody new is enrolled. Set a new end date to continue.",
  autopilot_on:
    "Autopilot is on for this strategy and enrols its leads itself. Turn Autopilot " +
    "off to let this sequence enrol them.",
  channel_not_email:
    "The sequence now has a step that is not email. Automatic enrolment is email only for now.",
  owner_not_found: "The account that owns this strategy was not found.",
  // Stored when enrolment raised part-way: the run is recorded, then the
  // error is re-raised to whoever started it (standing_enrollment.RUN_ERROR).
  run_error:
    "The enrolment run failed part-way and enrolled nobody. Run the pipeline again. " +
    "If it fails again, open the Doctor page to see what is blocking this strategy, or " +
    "enrol the waiting leads yourself with Enroll leads on this sequence.",
  // Returned, never stored: another run holds the strategy's run lock.
  run_in_progress:
    "Another enrolment run for this strategy was already in progress, so this one " +
    "enrolled nobody itself.",
};

/** Reasons that are not a stop: the run worked and there was simply nobody
 *  to enrol (standing_enrollment._QUIET_REASONS, minus the two that cannot
 *  be stored on a sequence). */
export const AUTO_ENROLL_QUIET_REASONS: readonly string[] = ["no_new_leads"];

/** The words for a stored reason; null when there is none (the run enrolled
 *  someone). An unknown code is shown as the code itself: a reason added on
 *  the server must read badly here, never vanish. */
export function autoEnrollReasonText(reason: string | null | undefined): string | null {
  if (!reason) return null;
  const separator = reason.indexOf(":");
  const code = (separator === -1 ? reason : reason.slice(0, separator)).trim();
  const tail = separator === -1 ? "" : reason.slice(separator + 1).trim();
  if (code === "launch_refused") {
    return tail ? `Enrolment was refused: ${tail}` : "Enrolment was refused by the launch checks.";
  }
  return AUTO_ENROLL_REASON_TEXT[code] ?? `Reason code: ${reason}`;
}

/** The lawful-basis text a person confirms before launching (server-owned;
 *  its version is sent back with the launch and recorded). */
export interface LaunchLawfulBasis { version: string; text: string }

export const getLaunchLawfulBasis = () => api<LaunchLawfulBasis>("/launch/lawful-basis");

/** Enroll verified leads and schedule their first message. The server applies
 *  its own gates (lawful-basis confirmation, verified strategy, active
 *  campaign, red-team review, phone proof, manager approval); a refusal comes
 *  back as an ApiError. `confirmedVersion` is the version of the lawful-basis
 *  text the person ticked -- the server refuses (422) without it. */
export function enrollSequence(
  sequenceId: string,
  confirmedVersion: string,
  opts: {
    /** Enroll-leads picker: only these leads (must be `verified` and belong
     *  to this sequence's own strategy — the server scopes it there before
     *  applying the id filter, R-C4). Omitted = every verified lead. */
    leadIds?: string[];
    /** sequence-campaign-duration: same as createSequence's, for a
     *  sequence created without one. Applied only once (never overwrites
     *  an end date already on the row). */
    campaignDurationDays?: number;
  } = {},
): Promise<{ enrolled?: number; warning?: string; status?: string }> {
  const body: Record<string, unknown> = {
    lead_statuses: ["verified"],
    lawful_basis_confirmed: true,
    lawful_basis_text_version: confirmedVersion,
  };
  if (opts.leadIds?.length) body.lead_ids = opts.leadIds;
  if (opts.campaignDurationDays) body.campaign_duration_days = opts.campaignDurationDays;
  return api(`/sequences/${sequenceId}/enroll`, { body });
}

/** Permanently delete a sequence and its steps, enrolments, queued messages
 *  and reviews (GAP-LV-06: three duplicate "Outreach" cadences on one
 *  strategy, and nothing in the product could remove one).
 *
 *  The server REFUSES (409 `sequence_has_sent_mail`) a sequence that has
 *  already sent: those message rows are the record of what was mailed, to whom
 *  and when, and an unsubscribe complaint is answered from them. Pause it
 *  instead. Callers surface that refusal rather than retrying. */
export function deleteSequence(sequenceId: string): Promise<void> {
  return api(`/sequences/${sequenceId}`, { method: "DELETE" });
}

/** The message for a failed deleteSequence, in the user's words.
 *
 *  `api()` already flattens a structured refusal: the server's
 *  `detail.message` becomes `ApiError.detail` and `detail.error` becomes
 *  `ApiError.code`. So the server's own sentence -- which names how many
 *  messages were sent and says to pause instead -- is shown as-is for the
 *  refusal we expect, and anything else falls back to a plain message. */
export function deleteSequenceErrorMessage(error: unknown): string {
  const err = error as { code?: string; detail?: string; message?: string };
  if (err?.code === "sequence_has_sent_mail" && err.detail) return err.detail;
  return err?.detail ?? err?.message ?? "Could not delete the sequence.";
}
