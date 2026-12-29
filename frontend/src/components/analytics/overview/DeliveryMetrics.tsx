"use client";

/**
 * Nine delivery and engagement numbers for the window, beside the KPI tiles.
 * A rate is over messages sent in the window; with nothing sent it is a dash,
 * never 0%, so an empty account does not look like a healthy one.
 */

import type { OverviewMetrics } from "@/lib/api/analyticsOverview";
import { RescheduleLink } from "@/components/analytics/QueueFacts";
import { StatTile, formatCount } from "@/components/crm/dashboard/primitives";

export function ratePct(rate: number | null): string {
  return rate === null ? "—" : `${(rate * 100).toFixed(1)}%`;
}

export function DeliveryMetrics({ metrics, days, strategyId }: {
  metrics: OverviewMetrics; days: number; strategyId?: string;
}) {
  const period = `last ${days} day${days === 1 ? "" : "s"}`;
  return (
    <section aria-labelledby="delivery-metrics-heading" className="space-y-3">
      <h3 id="delivery-metrics-heading" className="text-sm font-medium">
        Delivery and engagement
      </h3>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">
        <StatTile label="Unsubscribe rate" value={ratePct(metrics.unsubscribe_rate)}
                  sub="unsubscribes ÷ messages sent" />
        <StatTile label="Bounced" value={formatCount(metrics.bounced)} sub={period} />
        <StatTile label="Bounce rate" value={ratePct(metrics.bounce_rate)}
                  sub="bounces ÷ messages sent" />
        <StatTile label="Rejected by receiver" value={formatCount(metrics.delivery_rejected)}
                  sub={period} />
        <StatTile label="Clicks" value={formatCount(metrics.clicked)} sub={period} />
        <StatTile label="Click rate" value={ratePct(metrics.click_rate)}
                  sub="clicks ÷ messages sent" />
        <StatTile label="Overdue" value={formatCount(metrics.overdue_scheduled)}
                  sub="due, and missed by more than two sending rounds" />
        <StatTile label="Awaiting review" value={formatCount(metrics.awaiting_review)}
                  sub="held for a person to approve" />
        <StatTile label="Dropped leads" value={formatCount(metrics.dropped_leads)}
                  sub="removed from the pipeline" />
      </div>
      {metrics.overdue_scheduled > 0 && (
        <p className="text-sm">
          Some emails are overdue. You can give them a new time.{" "}
          <RescheduleLink strategyId={strategyId} />
        </p>
      )}
    </section>
  );
}
