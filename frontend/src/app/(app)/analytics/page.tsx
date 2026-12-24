"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { listStrategies } from "@/lib/api/strategies";
import { useAnalytics } from "@/lib/api/hooks";
import type { AnalyticsPoint } from "@/lib/api/types";
import {
  LineChart, Line, BarChart, Bar, XAxis, YAxis, Tooltip,
  Legend, ResponsiveContainer,
} from "recharts";
import { AsyncState } from "@/components/ui/skeleton";
import { BenchmarkPanel } from "@/components/analytics/BenchmarkPanel";
import { ReplyQualityPanel } from "@/components/analytics/ReplyQualityPanel";
import { CompletionPanel } from "@/components/analytics/CompletionPanel";
import { AttributionPanel } from "@/components/analytics/AttributionPanel";
import { MultiVariateResults } from "@/components/strategies/MultiVariateResults";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { historyLabel } from "@/lib/analyticsHistory";
import { Badge } from "@/components/ui/badge";
import { AnalyticsOverviewSection } from "@/components/analytics/overview/AnalyticsOverviewSection";
import { EmailQualityPanel } from "@/components/analytics/overview/EmailQualityPanel";
import { SendingNowPanel } from "@/components/analytics/overview/SendingNowPanel";
import { campaignLabels } from "@/components/analytics/overview/CampaignComparisonChart";
import { DEFAULT_PERIOD, PERIODS, type Period } from "@/lib/api/analyticsOverview";
import { SESSION_ENDED_EVENT } from "@/lib/sessionEvents";
import { cn } from "@/lib/utils";

// CSS-variable-aware recharts theme: reads the current primary/accent
// computed values at render time so every preset recolors charts instantly.
function cssVar(name: string): string {
  if (typeof window === "undefined") return "#000";
  return `rgb(${getComputedStyle(document.documentElement)
    .getPropertyValue(name).trim()})`;
}

function buildSeries(data: AnalyticsPoint[], event: string) {
  // Group by bucket then pivot channels into columns.
  const buckets: Record<string, Record<string, number>> = {};
  for (const p of data.filter(d => d.event === event)) {
    buckets[p.bucket] = buckets[p.bucket] ?? {};
    buckets[p.bucket][p.channel] = p.count;
  }
  return Object.entries(buckets)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([bucket, v]) => ({ bucket, email: v.email ?? 0, whatsapp: v.whatsapp ?? 0 }));
}

export default function AnalyticsPage() {
  const [strategyId, setStrategyId] = useState("");
  const [granularity, setGranularity] = useState("day");
  const [period, setPeriod] = useState<Period>(DEFAULT_PERIOD);
  const { data: strats } = useQuery({ queryKey: ["strategies"], queryFn: listStrategies });
  // The overview takes the filter as chosen ("" = every campaign). The
  // per-campaign panels further down need one campaign, so with no choice
  // they show the newest, and say so.
  const effectiveId = strategyId || (strats?.[0]?.id ?? "");
  const { data, isLoading, error } = useAnalytics(effectiveId, granularity);
  const names = campaignLabels((strats ?? []).map((s) => ({
    strategy_id: s.id, name: s.product_name ?? s.id.slice(0, 8),
  })));

  // The chosen campaign belongs to the account that chose it. When the
  // session ends (sign-out, a refused refresh, another sign-in) forget it,
  // so the next account never starts on the previous one's campaign id.
  useEffect(() => {
    const reset = () => {
      setStrategyId("");
      setPeriod(DEFAULT_PERIOD);
      setGranularity("day");
    };
    window.addEventListener(SESSION_ENDED_EVENT, reset);
    return () => window.removeEventListener(SESSION_ENDED_EVENT, reset);
  }, []);

  // Product defect #18 / review L5: the series covers only the plan's window.
  const historyWindow = historyLabel(data?.history_days);
  const replySeries = data ? buildSeries(data.series, "replied") : [];
  const sentSeries  = data ? buildSeries(data.series, "sent")    : [];
  const variants    = data?.variants ?? {};

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold">Analytics</h1>
        <select className="rounded border border-border bg-card px-2 py-1 text-sm"
                value={strategyId}
                onChange={e => setStrategyId(e.target.value)}
                aria-label="Campaign">
          <option value="">All campaigns</option>
          {strats?.map(s => (
            <option key={s.id} value={s.id}>{names.get(s.id)}</option>
          ))}
        </select>
        <div role="group" aria-label="Period" className="inline-flex overflow-hidden rounded border border-border">
          {PERIODS.map(days => (
            <button key={days} type="button" aria-pressed={period === days}
                    onClick={() => setPeriod(days)}
                    className={cn(
                      "min-h-6 px-2.5 py-1 text-sm focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[rgb(var(--primary))]",
                      period === days
                        ? "bg-primary font-medium text-primary-foreground"
                        : "bg-card text-foreground hover:bg-muted",
                    )}>
              {days} days
            </button>
          ))}
        </div>
        {/* Feature Group 3 */}
        <Link href="/analytics/revenue"
              className="ml-auto text-sm font-medium text-[rgb(var(--primary))] hover:underline">
          Revenue &amp; ROI →
        </Link>
        {/* F07 Spend Guard */}
        <Link href="/analytics/usage"
              className="text-sm font-medium text-[rgb(var(--primary))] hover:underline">
          Usage &amp; spend →
        </Link>
      </div>

      {/* Which campaign is sending mail right now (auto-refreshing). */}
      <SendingNowPanel />

      {/* KPI tiles, line, bar, donut and pie for the chosen period and campaign. */}
      <AnalyticsOverviewSection days={period} strategyId={strategyId || undefined} />

      {/* Spam, automatic-reply and human-reply rates, and what the weekly
          pattern job learned (docs/features/email-quality.md). */}
      <EmailQualityPanel days={period} strategyId={strategyId || undefined} />

      <div className="flex flex-wrap items-center gap-3 border-t border-border pt-4">
        <h2 className="text-base font-semibold">Campaign detail</h2>
        {effectiveId && (
          <p className="text-sm text-muted-foreground">
            {names.get(effectiveId)}
            {!strategyId && " (your newest campaign; choose one above to change it)"}
          </p>
        )}
        <select className="ml-auto rounded border border-border bg-card px-2 py-1 text-sm"
                value={granularity}
                onChange={e => setGranularity(e.target.value)}
                aria-label="Granularity">
          <option value="day">Daily</option>
          <option value="week">Weekly</option>
          <option value="month">Monthly</option>
        </select>
      </div>

      <AsyncState isLoading={isLoading} error={error}
                  empty={!data || data.series.length === 0}
                  emptyLabel="No outcome data yet — send your first campaign.">

        {/* Part 1 Feature 1: positive reply rate beside the raw reply rate. */}
        <ReplyQualityPanel strategyId={effectiveId || undefined} />

        {/* Part 1 Feature 3: did enrolled prospects get the whole sequence? */}
        <CompletionPanel strategyId={effectiveId || undefined} />

        {/* Part 1 Feature 8: which touch earned each outcome, and how sure. */}
        <AttributionPanel strategyId={effectiveId || undefined} />

        <Card aria-label="Volume over time">
          <CardHeader><CardTitle className="text-sm">Messages sent over time{historyWindow ? ` (${historyWindow})` : ""}</CardTitle></CardHeader>
          <CardContent>
            <ResponsiveContainer width="100%" height={220}>
              <LineChart data={sentSeries}>
                <XAxis dataKey="bucket" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} />
                <Tooltip />
                <Legend />
                <Line type="monotone" dataKey="email" name="Email"
                      stroke={cssVar("--primary")} dot={false} />
                <Line type="monotone" dataKey="whatsapp" name="WhatsApp"
                      stroke={cssVar("--accent")} dot={false} />
              </LineChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>

        <Card aria-label="Replies over time">
          <CardHeader><CardTitle className="text-sm">Replies over time{historyWindow ? ` (${historyWindow})` : ""}</CardTitle></CardHeader>
          <CardContent>
            <ResponsiveContainer width="100%" height={180}>
              <BarChart data={replySeries}>
                <XAxis dataKey="bucket" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} />
                <Tooltip />
                <Legend />
                <Bar dataKey="email" name="Email" fill={cssVar("--primary")} />
                <Bar dataKey="whatsapp" name="WhatsApp" fill={cssVar("--accent")} />
              </BarChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>

        {/* Variant comparison — groundwork for M8 A/B */}
        {Object.keys(variants).length > 0 && (
          <Card aria-label="Variant comparison">
            <CardHeader>
              <CardTitle className="text-sm">Variant comparison (A/B groundwork)</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="overflow-x-auto">
                <table className="w-full text-sm" aria-label="A/B variant comparison">
                  <thead>
                    <tr className="border-b border-border text-muted-foreground">
                      <th className="pb-2 text-left">Variant</th>
                      <th className="pb-2 text-right">Sent</th>
                      <th className="pb-2 text-right">Replied</th>
                      <th className="pb-2 text-right">Booked</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(variants).map(([v, counts]) => (
                      <tr key={v} className="border-b border-border/40">
                        <td className="py-1.5 font-medium">{v}</td>
                        <td className="py-1.5 text-right">{counts.sent ?? 0}</td>
                        <td className="py-1.5 text-right">{counts.replied ?? 0}</td>
                        <td className="py-1.5 text-right">{counts.meeting_booked ?? 0}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>
        )}

        {/* Multi-variate (3+ variant) results, ranked with significance. The
            plan gate is the endpoint's: without multi_variate it answers 402
            and the panel says which plan includes it. */}
        {effectiveId && (
          <Card aria-label="Multi-variate test results">
            <CardHeader>
              <CardTitle className="text-sm">Multi-variate test results</CardTitle>
            </CardHeader>
            <CardContent>
              <MultiVariateResults strategyId={effectiveId} />
            </CardContent>
          </Card>
        )}

        {/* Feature 6: anonymised benchmarks across Vectorae accounts. */}
        <BenchmarkPanel strategyId={effectiveId || undefined} />

        {/* M8 learning insights placeholder */}
        <Card className="border-dashed">
          <CardContent className="p-gutter">
            <div className="flex items-center gap-2">
              <Badge>Coming in M8</Badge>
              <span className="text-sm font-medium">Learning insights</span>
            </div>
            <p className="mt-1 text-sm text-muted-foreground">
              Playbook scores, winning patterns, and A/B auto-promotion will
              appear here once the nightly learning loop is running.
            </p>
          </CardContent>
        </Card>
      </AsyncState>
    </div>
  );
}
