/**
 * Plain words for the words the product shows people.
 *
 * WHY THIS EXISTS. The app was showing the raw database value for a lead's
 * stage -- "Sourced", "Enriched", "Flagged" -- in at least three places, each
 * with its own copy of the wording. A founder reading his own pipeline could
 * not tell what "Enriched" meant, or why 453 leads were "Dropped", and asked
 * for the whole product to be readable by someone still learning English.
 *
 * Two rules this file exists to keep:
 *
 *   1. ONE list. Every screen reads from here, so the Pipeline board and the
 *      CRM table can never drift into saying different things about the same
 *      stage.
 *   2. Say what happened, not what the database calls it -- but only what is
 *      TRUE for every lead in that state. `dropped` was first labelled
 *      "No email - stopped", which is wrong for a person who asked not to be
 *      contacted, who is on the do-not-contact list, whose address bounced,
 *      or who was erased on request. Telling a user the only problem was a
 *      missing address invites them to go and find one by hand and re-import
 *      someone who opted out. The label is reason-neutral; the help sentence
 *      lists the reasons and points at the lead for the specific one.
 *
 * The KEYS are the API's own values and must not be renamed -- they are the
 * contract (`LeadStatus` in lib/api/types.ts). Only the words people read
 * change here.
 */

import type { LeadStatus } from "@/lib/api/types";

/** The short label on a card, a column heading or a tab. */
export const STAGE_LABEL: Record<LeadStatus, string> = {
  sourced: "Company found",
  enriched: "Details added",
  email_found: "Email found",
  verified: "Ready to send",
  flagged: "Needs your check",
  dropped: "Stopped",
  contacted: "Email sent",
  replied: "They replied",
  meeting_booked: "Meeting booked",
  opportunity: "In discussion",
  closed_won: "Won",
  closed_lost: "Lost",
  disqualified: "Not a fit",
  unsubscribed: "Unsubscribed",
};

/**
 * One plain sentence for a tooltip or an empty state. Answers "what does this
 * mean?" and, where it matters, "what do I do about it?".
 */
export const STAGE_HELP: Record<LeadStatus, string> = {
  sourced: "We have the company name. Nothing else yet.",
  enriched: "We added company details. We still do not have an email.",
  email_found: "We found an email address. We have not checked it yet.",
  verified: "The email was checked and works. This lead can be emailed.",
  flagged:
    "The email check was not sure about this address. No NEW emails are " +
    "started for this person while they sit here. If they were already in an " +
    "email plan before being flagged, a message already scheduled can still " +
    "go out — pause the campaign to stop those too. Sending to a bad address " +
    "can hurt your inbox health.",
  dropped:
    "We stopped contacting this person. It can be for several reasons: no " +
    "working email was found, they asked not to be contacted, they are on " +
    "your do-not-contact list, the address bounced, or someone removed them. " +
    "Open the lead to see which one.",
  contacted: "We sent the first email. We are waiting for a reply.",
  replied: "This person wrote back to you.",
  meeting_booked: "A meeting is in the calendar.",
  opportunity: "You are talking about real work with them.",
  closed_won: "They became a customer.",
  closed_lost: "They said no, or it went quiet.",
  disqualified: "Not the right fit. We will not contact them again.",
  unsubscribed: "They asked not to be contacted. We will not contact them again.",
};

/**
 * The label for a stage. Falls back to the raw value made readable, so a
 * stage added to the API before it is added here still shows something
 * sensible instead of crashing or showing nothing.
 */
export function stageLabel(stage: string): string {
  return (
    STAGE_LABEL[stage as LeadStatus] ??
    stage.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase())
  );
}

/** The help sentence for a stage, or "" when there is none. */
export function stageHelp(stage: string): string {
  return STAGE_HELP[stage as LeadStatus] ?? "";
}

/**
 * Words the product used to show that a normal reader could not be expected
 * to know. Use the right-hand side in anything a customer reads.
 *
 * Kept here beside the stages so there is one place to look, and exported so
 * a test can assert the old word is not shipped in new user-facing copy.
 */
export const PLAIN_WORD: Record<string, string> = {
  sequence: "email plan",
  cadence: "timing",
  enroll: "add to plan",
  enrolment: "added to plan",
  enrollment: "added to plan",
  enrichment: "extra details",
  provenance: "where this came from",
  attribution: "what won the meeting",
  deliverability: "inbox health",
  suppression: "do-not-contact list",
  verdict: "result",
  icp: "your ideal customer",
};
