/** Part 1 Feature 5 — the human review queue, shaped for the UI.
 *  Pure; tested in src/tests/sendReview.test.ts. */

export type TriggerCode =
  | "prior_objection" | "deal_stalled" | "vip_title" | "tone_flag" | "spam_gate";
export type ReviewStatus = "pending" | "approved" | "rejected";

export interface ReviewTrigger {
  code: TriggerCode;
  label: string;
  detail: string;
}

export interface ReviewMailbox {
  id: string;
  email_address: string;
  display_name: string | null;
}

export function mailboxLabel(box: ReviewMailbox): string {
  return box.display_name ? `${box.display_name} <${box.email_address}>` : box.email_address;
}

/** What the reviewer is told under "Send from". `chosen` is the mailbox id
 *  selected on the card, "" when none is. */
export function senderNote(item: Pick<SendReviewItem, "sender">, chosen: string): string {
  if (chosen && chosen !== item.sender?.id) {
    return "The signature changes to this mailbox's when the email is sent.";
  }
  if (item.sender?.state === "off") {
    return `Written for ${item.sender.email_address}, which is switched off. Pick a mailbox, `
      + "or another active one sends it with its own signature.";
  }
  return item.sender
    ? "The email is signed as this mailbox."
    : "No mailbox is recorded for this email yet.";
}

export interface SendReviewItem {
  id: string;
  message_id: string;
  status: ReviewStatus;
  triggers: ReviewTrigger[];
  subject: string | null;
  body: string | null;
  edited: boolean;
  channel: string | null;
  step_no: number | null;
  message_status: string | null;
  lead: { id: string; full_name: string | null; title: string | null;
          company: string | null; email: string | null } | null;
  /** The custom mailbox this email leaves from; `off` = switched off, so
   *  another active mailbox sends it unless the reviewer picks one. Null when
   *  no custom mailbox is on record. */
  sender?: (ReviewMailbox & { state: "ready" | "off" }) | null;
  decision_note: string | null;
  decided_at: string | null;
  decided_by_user_id: string | null;
  /** Closed by the system when the sequence stopped -- not a person's
   *  rejection (backend send_review.close_for_cancelled). */
  closed_by_system?: boolean;
  /** What a rejection did to the sequence. Present only in the response to
   *  the reject call itself (backend send_review.OUTCOME_TEXT). */
  reject_outcome?: string | null;
  reject_outcome_detail?: string | null;
  created_at: string | null;
}

/** The toast after a reject: the server's own account of what happened --
 *  rejecting a first message ends the enrollment, a later one moves on. */
export function rejectToast(result: Pick<SendReviewItem, "reject_outcome_detail">): string {
  return `Rejected — ${result.reject_outcome_detail || "this message will not be sent"}`;
}

/** What a bulk approval actually did.
 *
 *  Reports every outcome, not just the happy one: a call that approved 48 of
 *  50 because two were decided in another tab must SAY so, or the reviewer
 *  believes the queue is clear when it is not. */
export function bulkApproveToast(result: {
  approved: number; already_decided: number; not_found: number; tagged_as_spam?: number;
}): string {
  const parts = [`Approved ${result.approved}`];
  if (result.already_decided) parts.push(`${result.already_decided} already decided`);
  if (result.not_found) parts.push(`${result.not_found} not found`);
  if (result.tagged_as_spam) {
    parts.push(`${result.tagged_as_spam} still tagged as spam, edit before approving`);
  }
  return `${parts.join(" — ")}. Approved messages send on the next tick.`;
}

/** "Closed by the system" for a review the system closed, else null. */
export function decisionLabel(item: Pick<SendReviewItem, "status" | "closed_by_system">):
  string | null {
  return item.closed_by_system ? "Closed by the system (the sequence stopped)" : null;
}

/** The API refuses a shorter one — a rejected message is never sent, and the
 *  next person to read the queue needs to know why. */
export const MIN_REJECT_NOTE = 5;

/** Most serious first. The spam gate leads because approving alone does not
 *  release it: the words have to change. Then an objection, which can end a
 *  relationship; a tone flag is the one a reviewer can simply fix. */
const SEVERITY: Record<TriggerCode, number> = {
  spam_gate: 0, prior_objection: 1, deal_stalled: 2, vip_title: 3, tone_flag: 4,
};

export function sortTriggers(triggers: ReviewTrigger[]): ReviewTrigger[] {
  return [...triggers].sort((a, b) =>
    (SEVERITY[a.code] ?? 9) - (SEVERITY[b.code] ?? 9) || a.code.localeCompare(b.code));
}

export function triggerTone(code: TriggerCode): "destructive" | "warning" | "default" {
  if (code === "prior_objection" || code === "spam_gate") return "destructive";
  if (code === "deal_stalled" || code === "vip_title") return "warning";
  return "default";
}

/** The headline of a queue row: who, and the single most serious reason. */
export function reviewHeadline(item: SendReviewItem): string {
  const who = item.lead?.full_name ?? item.lead?.email ?? "this prospect";
  const worst = sortTriggers(item.triggers)[0];
  if (!worst) return `Step ${item.step_no ?? "?"} to ${who}`;
  return `${worst.label} — ${who}`;
}

/** "3 days waiting". A queue that does not show its age stops being worked. */
export function waitingFor(item: SendReviewItem, now: Date = new Date()): string {
  if (!item.created_at) return "";
  const ms = now.getTime() - new Date(item.created_at).getTime();
  if (Number.isNaN(ms) || ms < 0) return "";
  const hours = Math.floor(ms / 3_600_000);
  if (hours < 1) return "waiting less than an hour";
  if (hours < 24) return `waiting ${hours} hour${hours === 1 ? "" : "s"}`;
  const days = Math.floor(hours / 24);
  return `waiting ${days} day${days === 1 ? "" : "s"}`;
}

/** True once a held message has waited long enough that sending it would be
 *  odd — the copy referenced "this week" and it is now next week. */
export function isStale(item: SendReviewItem, now: Date = new Date()): boolean {
  if (!item.created_at || item.status !== "pending") return false;
  return now.getTime() - new Date(item.created_at).getTime() > 3 * 24 * 3_600_000;
}

export function canDecide(item: SendReviewItem): boolean {
  return item.status === "pending";
}

export function rejectNoteError(note: string): string | null {
  return note.trim().length < MIN_REJECT_NOTE
    ? `Say why in at least ${MIN_REJECT_NOTE} characters — this message will never be sent.`
    : null;
}

/** True when the reviewer has changed the copy and approving would send the
 *  edit rather than the original. */
export function hasEdits(item: SendReviewItem, subject: string, body: string): boolean {
  return subject !== (item.subject ?? "") || body !== (item.body ?? "");
}
