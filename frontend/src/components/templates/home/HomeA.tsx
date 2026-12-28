"use client";

/** A, One at a time: the next decision on one card, the rest in a short list. */

import Link from "next/link";

import type { SendingNow } from "@/lib/api/analyticsOverview";
import { needsTitle, useNeeds } from "../useNeeds";
import { AllClear, DecisionCard, MeetingList, useSending, useUpcoming, whenText } from "./parts";

const LIST = 6;

export function campaignLine(c: SendingNow["campaigns"][number]): string {
  if (c.state === "paused") return "Paused";
  if (c.waiting_for_approval > 0) return `${c.waiting_for_approval} waiting for approval`;
  const parts = [];
  if (c.sent_today > 0) parts.push(`${c.sent_today} sent today`);
  if (c.overdue) parts.push(`${c.overdue} late`);
  if (c.next_send_at) parts.push(`next ${c.overdue ? "try " : ""}${whenText(c.next_send_at).replace(/^T/, "t")}`);
  else if (c.next_send_reason) parts.push(c.next_send_reason.title);
  return parts.join(", ") || "Nothing queued";
}

export default function HomeA() {
  const { items, total, postpone } = useNeeds();
  const { meetings } = useUpcoming();
  const sending = useSending();
  const first = items[0];
  return (
    <>
      <section className="tp-hero"><div className="tp-wrap tp-split">
        <div>
          <h1>{needsTitle(total)}</h1>
          <p>{total ? "Answer one and the next appears." : "Nothing is waiting for your decision."}</p>
          {items.length > 1 && (
            <ol className="tp-queue">
              {items.slice(0, LIST).map((n, i) => <li key={n.id} className={i ? undefined : "now"}><i aria-hidden="true" />{n.title}</li>)}
              {total > LIST && <li><Link href="/pending">and {total - LIST} more</Link></li>}
            </ol>
          )}
        </div>
        <div className="tp-deck">
          {first ? <DecisionCard key={first.id} item={first} onLater={items.length > 1 ? () => postpone(first.id) : undefined} /> : <AllClear />}
          {items.length > 1 && <i aria-hidden="true" />}{items.length > 2 && <i aria-hidden="true" />}
        </div>
      </div></section>
      <section className="tp-wrap tp-two">
        <div>
          <h2>Your campaigns</h2>
          {sending?.campaigns.length ? (
            <ul className="tp-rows">
              {sending.campaigns.slice(0, 5).map((c) => (
                <li key={c.strategy_id}><Link href={`/campaigns?strategy=${c.strategy_id}`}><b>{c.name}</b><span>{campaignLine(c)}</span></Link></li>
              ))}
            </ul>
          ) : <p className="tp-quiet">No campaign is sending yet.</p>}
        </div>
        <div><h2>Your next calls</h2><MeetingList meetings={meetings} /></div>
      </section>
    </>
  );
}
