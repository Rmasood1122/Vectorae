import { api } from "./client";
import type { SequenceOut } from "./types";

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

/** Start sourcing for a VERIFIED strategy. Spends paid Apollo and Hunter
 *  credits, so callers always cap `maxLeads`. The server refuses (409) any
 *  strategy that has not passed verification.
 *
 *  `source` picks where the leads come from: "provider" = the configured data
 *  provider (Apollo), "dataset" = the shared business dataset. Omitted, the key
 *  is left off the body entirely and the server's DEFAULT_LEAD_SOURCE decides. */
export function sourceLeads(
  strategyId: string,
  maxLeads: number,
  source?: "provider" | "dataset",
): Promise<LeadBatch> {
  const body: Record<string, unknown> = { max_leads: maxLeads };
  if (source) body.source = source;
  return api(`/strategies/${strategyId}/leads/source`, { body });
}

export function createSequence(
  strategyId: string,
  input: {
    name: string; steps: SequenceStepInput[]; bookingUrl?: string;
    /** sequence-campaign-duration: run this campaign for N days (1-365),
     *  then stop it automatically. Omitted = no limit. */
    campaignDurationDays?: number;
  },
): Promise<SequenceOut> {
  const body: Record<string, unknown> = {
    name: input.name,
    channel: "email",
    steps: input.steps,
  };
  if (input.bookingUrl) body.booking_url = input.bookingUrl;
  if (input.campaignDurationDays) body.campaign_duration_days = input.campaignDurationDays;
  return api(`/strategies/${strategyId}/sequences`, { body });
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
