"use client";

/** The charts of the Analytics page for one period and one campaign filter.
 *
 *  One request (GET /analytics/overview) feeds every chart here, so the
 *  tiles, the line and the bars cannot disagree with one another. A failed
 *  request is an error panel; an account with nothing says "No data yet". */

import { useQuery } from "@tanstack/react-query";

import { getAnalyticsOverview } from "@/lib/api/analyticsOverview";
import { AsyncState } from "@/components/ui/skeleton";
import { CampaignComparisonChart } from "./CampaignComparisonChart";
import { NoData, formatDay } from "./chartKit";
import { DailyActivityChart } from "./DailyActivityChart";
import { DeliveryMetrics } from "./DeliveryMetrics";
import { KpiTiles } from "./KpiTiles";
import { LeadStatusDonut, MessageStatePie, ReplyOutcomePie } from "./ShareCharts";

export function AnalyticsOverviewSection({
  days, strategyId,
}: { days: number; strategyId?: string }) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["analytics", "overview", days, strategyId ?? ""],
    queryFn: () => getAnalyticsOverview(days, strategyId || undefined),
  });

  const nothing = !!data
    && data.lead_statuses.total === 0
    && data.message_states.total === 0
    && Object.values(data.totals).every((value) => value === 0);

  return (
    <AsyncState isLoading={isLoading} error={error}>
      {data && (
        <section aria-label="Overview" className="space-y-4">
          <p className="text-xs text-muted-foreground">
            {formatDay(data.window.first_day)} to {formatDay(data.window.last_day)}, days in{" "}
            {data.window.timezone}
            {data.window.timezone_source === "utc_fallback"
              && " (no time zone is set on the account, so UTC is used)"}.
            {data.window.days < data.window.requested_days && (
              <> Your plan includes {data.window.history_days_limit} days of analytics history,
                so {data.window.days} days are shown instead of {data.window.requested_days}.</>
            )}
          </p>
          {nothing ? (
            <NoData>
              Nothing has been sourced, scheduled or sent yet. The charts appear once a campaign
              has leads or messages.
            </NoData>
          ) : (
            <>
              <KpiTiles totals={data.totals} days={data.window.days} />
              <DeliveryMetrics metrics={data.metrics} days={data.window.days}
                               strategyId={strategyId || undefined} />
              <DailyActivityChart days={data.daily} timezone={data.window.timezone} />
              <CampaignComparisonChart campaigns={data.campaigns.items}
                                       total={data.campaigns.total} />
              <div className="grid gap-4 lg:grid-cols-2">
                <LeadStatusDonut items={data.lead_statuses.items} />
                <MessageStatePie items={data.message_states.items} />
              </div>
              {data.reply_outcomes.human_replies + data.reply_outcomes.machine_replies > 0 && (
                <ReplyOutcomePie outcomes={data.reply_outcomes} />
              )}
            </>
          )}
        </section>
      )}
    </AsyncState>
  );
}
