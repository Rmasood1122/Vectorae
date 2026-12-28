/** What waits to be sent, as the server counts it for every screen
 *  (app/services/send_queue_state.py, docs/features/dashboard-queue-truth.md). */

export interface QueueReason {
  code: string;
  title: string;
  explanation: string;
  fix: string | null;
  count: number | null;
}

export interface QueueFields {
  /** Their time has come; the next sending round tries them. */
  due_now: number;
  /** The part of due_now that missed more than two rounds. */
  overdue: number;
  oldest_overdue_at: string | null;
  /** A check moved them to later; they go by themselves then. */
  put_off: number;
  put_off_reasons: QueueReason[];
  /** They stay until a person does something. */
  held: number;
  held_reasons: QueueReason[];
  paused: number;
  planned: number;
  /** Never a past date. Null when nothing goes by itself: see the reason. */
  next_send_at: string | null;
  next_send_reason: QueueReason | null;
}

/** A server that was not updated yet sends due_now and next_send_at only. */
export type QueueInput = Pick<QueueFields, "next_send_at"> & Partial<QueueFields>;

export interface NextSend {
  /** Words before the time, or all there is to say when there is no time. */
  text: string;
  at: string | null;
}

export function nextSend(queue: QueueInput): NextSend {
  if (queue.next_send_at) return { text: queue.due_now ? "Next try" : "", at: queue.next_send_at };
  return { text: queue.next_send_reason?.title ?? "Nothing scheduled", at: null };
}

export const withCount = (r: QueueReason) => (r.count ? `${r.title} (${r.count})` : r.title);
