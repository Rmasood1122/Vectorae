/** What waits to be sent and when it goes, in one set of words for the Sending
 *  now table and a campaign's sending diagnosis. The server counts it. */

import Link from "next/link";

import { overdueHref } from "@/lib/api/overdueMessages";
import { nextSend, withCount, type QueueInput, type QueueReason } from "@/lib/sendQueue";

type Format = (iso: string) => string;

export function NextSendText({ queue, format }: { queue: QueueInput; format: Format }) {
  const { text, at } = nextSend(queue);
  if (!at) return <span className="text-muted-foreground">{text}</span>;
  return <>{text ? `${text} ` : ""}{format(at)}</>;
}

export function RescheduleLink({ strategyId }: { strategyId?: string }) {
  return (
    <Link href={overdueHref(strategyId)} aria-label="Reschedule late emails"
          className="inline-block rounded py-1 font-medium text-foreground underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
      Reschedule
    </Link>
  );
}

/** "7 late, waiting since Dec 23" and the way to give them a new time, or nothing. */
export function LateText({ queue, format, strategyId }: {
  queue: QueueInput; format: Format; strategyId?: string;
}) {
  if (!queue.overdue) return null;
  return (
    <span className="block text-xs font-medium text-destructive">
      {queue.overdue} late{queue.oldest_overdue_at && `, waiting since ${format(queue.oldest_overdue_at)}`}{" "}
      <RescheduleLink strategyId={strategyId} />
    </span>
  );
}

function Reasons({ title, reasons }: { title: string; reasons: QueueReason[] | undefined }) {
  if (!reasons?.length) return null;
  return (
    <div>
      <p className="font-medium">{title}</p>
      <ul>
        {reasons.map((r) => (
          <li key={r.code} title={r.explanation}>
            {withCount(r)}{r.fix && <span className="text-muted-foreground"> {r.fix}</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Mail that is not due now and why. Nothing when there is none. */
export function WaitingReasons({ queue }: { queue: QueueInput }) {
  if (!queue.held_reasons?.length && !queue.put_off_reasons?.length) return null;
  return (
    <div className="space-y-1 text-xs">
      <Reasons title="Needs you" reasons={queue.held_reasons} />
      <Reasons title="Moved to later, goes by itself" reasons={queue.put_off_reasons} />
    </div>
  );
}
