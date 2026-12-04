"use client";

/** The three part-of-a-whole charts of the Analytics overview. */

import type { AnalyticsOverview, MessageStateRow } from "@/lib/api/analyticsOverview";
import { intentLabel, type IntentLabel } from "@/lib/replyIntent";
import { stageLabel } from "@/lib/plainWords";
import { ShareChart } from "./ShareChart";

/** DONUT: every lead of the account (or campaign) by its status right now. */
export function LeadStatusDonut({
  items,
}: { items: { status: string; count: number }[]; total?: number }) {
  return (
    <ShareChart
      title="Leads by status"
      description="Every lead as of now. This is not limited to the period."
      variant="donut"
      unit="leads"
      emptyHint="No leads have been added yet."
      parts={items.map((item) => ({ key: item.status, label: stageLabel(item.status),
                                    count: item.count }))}
    />
  );
}

/** PIE: every message by its state right now, holds named by their reason. */
export function MessageStatePie({ items }: { items: MessageStateRow[]; total?: number }) {
  return (
    <ShareChart
      title="Messages by current state"
      description="Every message as of now. A held message is kept and goes out once the hold is cleared."
      variant="pie"
      unit="messages"
      emptyHint="No message has been scheduled yet."
      parts={items.map((item) => ({ key: item.key, label: item.label, count: item.count }))}
    />
  );
}

/** PIE: what the replies received in the period said. */
export function ReplyOutcomePie({ outcomes }: { outcomes: AnalyticsOverview["reply_outcomes"] }) {
  const notes: string[] = [];
  if (outcomes.unclassified > 0) notes.push(`${outcomes.unclassified} not classified yet`);
  if (outcomes.machine_replies > 0) {
    notes.push(`${outcomes.machine_replies} automatic replies (out of office, bounces) left out`);
  }
  return (
    <ShareChart
      title="Reply outcomes"
      description="Replies a person wrote in the period, by what they said."
      variant="pie"
      unit="replies"
      emptyHint="No classified reply in this period."
      parts={outcomes.items.map((item) => ({
        key: item.label, label: intentLabel(item.label as IntentLabel), count: item.count,
      }))}
      footer={notes.length > 0
        ? <p className="mt-2 text-xs text-muted-foreground">{notes.join(" · ")}.</p> : null}
    />
  );
}
