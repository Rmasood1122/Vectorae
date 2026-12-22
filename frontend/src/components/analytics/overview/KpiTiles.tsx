"use client";

/** The period's totals. A rate with nothing to divide by is a dash, never 0%. */

import type { OverviewTotals } from "@/lib/api/analyticsOverview";
import { StatTile, formatCount } from "@/components/crm/dashboard/primitives";

export function replyRate(totals: Pick<OverviewTotals, "sent" | "replied">): string {
  return totals.sent > 0 ? `${((totals.replied / totals.sent) * 100).toFixed(1)}%` : "—";
}

export function KpiTiles({ totals, days }: { totals: OverviewTotals; days: number }) {
  const period = `last ${days} day${days === 1 ? "" : "s"}`;
  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-7">
      <StatTile label="Emails sent" value={formatCount(totals.emails_sent)}
                sub={totals.sent !== totals.emails_sent
                  ? `${formatCount(totals.sent)} messages on every channel` : period} />
      <StatTile label="Replies" value={formatCount(totals.replied)} sub={period} />
      <StatTile label="Reply rate" value={replyRate(totals)}
                sub="replies ÷ messages sent" />
      <StatTile label="Meetings booked" value={formatCount(totals.booked)} sub={period}
                tone={totals.booked > 0 ? "positive" : "default"} />
      <StatTile label="Leads added" value={formatCount(totals.leads_added)} sub={period} />
      <StatTile label="Enrolled" value={formatCount(totals.enrolled)}
                sub="leads put into a sequence" />
      <StatTile label="Unsubscribed" value={formatCount(totals.unsubscribed)} sub={period} />
    </div>
  );
}
