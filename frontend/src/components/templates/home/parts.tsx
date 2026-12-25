"use client";

/** Pieces the eight home screens share. All data is the account's own. */

import Link from "next/link";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check } from "lucide-react";

import { useToast } from "@/components/ui/toast";
import { getAnalyticsOverview, getSendingNow, SENDING_NOW_REFRESH_MS } from "@/lib/api/analyticsOverview";
import { countInbox } from "@/lib/api/inbox";
import { listMeetings, type Meeting } from "@/lib/api/meetings";
import { PENDING_LINK_LABELS, pendingApi, type PendingItem } from "@/lib/api/pending";
import { kickLogo } from "../fx";
import { PENDING_KEY } from "../useNeeds";

/** Approve goes through the route the server named for this item, exactly as
 *  on the Needs approval page; a refusal shows the server's own words. */
export function DecisionCard({ item, onLater }: { item: PendingItem; onLater?: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [refusal, setRefusal] = useState<string | null>(null);
  const approve = useMutation({
    mutationFn: () => pendingApi.approve(item),
    onMutate: () => setRefusal(null),
    onSuccess: () => { kickLogo(); toast("Approved.", "success"); },
    onError: (e) => setRefusal(e instanceof Error ? e.message : "The approval was refused."),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: PENDING_KEY });
      void qc.invalidateQueries({ queryKey: ["send-approval"] });
    },
  });
  const quote = item.subject || item.body_excerpt;
  return (
    <article className="tp-card">
      <h2>{item.title}</h2>
      {item.detail && <p>{item.detail}</p>}
      {quote && (
        <blockquote aria-label="Message to approve">
          {item.subject && <b>{item.subject}</b>}
          {item.body_excerpt && <span>{item.body_excerpt}{item.body_truncated && "…"}</span>}
          {item.body_truncated && <small>This is the start of the message. Open it to read all of it.</small>}
        </blockquote>
      )}
      {item.approve_blocked && <p>{item.approve_blocked}</p>}
      {refusal && <p role="alert" className="tp-alert">{refusal}</p>}
      <div className="tp-acts">
        {item.approve && (
          <button type="button" className="tp-btn tp-pri" disabled={approve.isPending}
                  aria-label={`Approve: ${item.title}`} onClick={() => approve.mutate()}>
            <Check size={18} aria-hidden="true" />{approve.isPending ? "Approving…" : "Approve"}
          </button>
        )}
        <Link className={`tp-btn${item.approve ? "" : " tp-pri"}`} href={item.action_url}>
          {PENDING_LINK_LABELS[item.category]}
        </Link>
        {onLater && <button type="button" className="tp-btn" onClick={onLater}>Later</button>}
      </div>
    </article>
  );
}

export function useUpcoming() {
  // The same key and call as the Meetings page.
  const { data, isLoading, error } = useQuery({
    queryKey: ["meetings", "upcoming"], queryFn: () => listMeetings({ upcoming: true }), refetchInterval: 60_000,
  });
  const meetings = (data ?? []).filter((m) => m.status !== "cancelled")
    .sort((a, b) => a.start_at.localeCompare(b.start_at));
  return { meetings, isLoading, error };
}

const DAY = 86_400_000;
const midnight = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate());

/** "Today at 2:00 PM", "Tomorrow at…", "Wed, Jan 6 at…", in this browser's zone. */
export function whenText(iso: string, now = new Date()): string {
  const d = new Date(iso);
  const time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const days = Math.round((midnight(d).getTime() - midnight(now).getTime()) / DAY);
  if (days === 0) return `Today at ${time}`;
  if (days === 1) return `Tomorrow at ${time}`;
  return `${d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })} at ${time}`;
}

export const meetingName = (m: Meeting) => m.title ?? "Call";

export function MeetingList({ meetings, max = 5 }: { meetings: Meeting[]; max?: number }) {
  if (!meetings.length) return <p className="tp-quiet">No calls booked yet. They show up here as people book.</p>;
  return (
    <ul className="tp-rows">
      {meetings.slice(0, max).map((m) => (
        <li key={m.id}>
          <Link href={`/meetings/detail?id=${m.id}`}><b>{meetingName(m)}</b><span>{whenText(m.start_at)}</span></Link>
        </li>
      ))}
    </ul>
  );
}

/** Shown when nothing waits. */
export function AllClear() {
  const { meetings } = useUpcoming();
  const next = meetings[0];
  return (
    <div className="tp-card tp-clear">
      <h2>Nothing needs you now</h2>
      <p>{next ? `Your next call is ${meetingName(next)}, ${whenText(next.start_at).replace(/^T/, "t")}.`
        : "New replies and approvals show up here."}</p>
      <div className="tp-acts">
        {next && <Link className="tp-btn tp-pri" href={`/meetings/detail?id=${next.id}`}>Open the call</Link>}
        <Link className={`tp-btn${next ? "" : " tp-pri"}`} href="/leads">See your people</Link>
      </div>
    </div>
  );
}

/** The few numbers the home screens show. Undefined until loaded or when the
 *  request failed: a number we do not have is left out, never shown as 0. */
export function useFacts() {
  const overview = useQuery({ queryKey: ["ui-home", "overview"], queryFn: () => getAnalyticsOverview(30), staleTime: 60_000 });
  const inbox = useQuery({ queryKey: ["inbox-count"], queryFn: countInbox, refetchInterval: 60_000, staleTime: 30_000 });
  const { meetings, isLoading, error } = useUpcoming();
  const o = overview.data;
  const calls = isLoading || error ? undefined : meetings.length;
  const say = (n: number | undefined, text: (n: string) => string) =>
    (n === undefined ? undefined : text(n.toLocaleString()));
  return {
    people: say(o?.lead_statuses.total, (n) => `${n} found`),
    emails: say(o?.totals.emails_sent, (n) => `${n} sent in 30 days`),
    replies: say(inbox.data?.needs_reply, (n) => `${n} to answer`),
    meetings: say(calls, (n) => `${n} coming up`),
    research: undefined as string | undefined,
    home: undefined as string | undefined,
  };
}

export function useSending() {
  return useQuery({ queryKey: ["sending-now"], queryFn: getSendingNow, refetchInterval: SENDING_NOW_REFRESH_MS }).data;
}
