"use client";

/** BAR chart: campaigns compared on sent, replies and meetings booked in the
 *  period. The table alternative also carries leads and enrolments. */

import { useId, useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import type { OverviewCampaign } from "@/lib/api/analyticsOverview";
import { useChartPalette } from "@/components/crm/dashboard/primitives";
import {
  AxisTitle, ChartCard, ChartFigure, DataTable, NoData, SeriesLegend, tooltipStyle,
  type SeriesKey,
} from "./chartKit";

/** Bars drawn. More campaigns than this still appear in the table. */
const MAX_BARS = 12;

/** Two campaigns may carry one product name; the id's first characters tell
 *  them apart wherever a name alone would be ambiguous. */
export function campaignLabels(campaigns: { strategy_id: string; name: string }[]): Map<string, string> {
  const seen = new Map<string, number>();
  campaigns.forEach((c) => seen.set(c.name, (seen.get(c.name) ?? 0) + 1));
  return new Map(campaigns.map((c) => [
    c.strategy_id,
    (seen.get(c.name) ?? 0) > 1 ? `${c.name} (${c.strategy_id.slice(0, 8)})` : c.name,
  ]));
}

export function CampaignComparisonChart({
  campaigns, total,
}: { campaigns: OverviewCampaign[]; total: number }) {
  const palette = useChartPalette();
  const patternId = useId().replace(/[^a-zA-Z0-9]/g, "");
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const labels = useMemo(() => campaignLabels(campaigns), [campaigns]);
  const title = "Campaigns compared";
  const series: SeriesKey[] = [
    { key: "sent", label: "Sent", color: palette.primary, mark: "solid bar" },
    { key: "replied", label: "Replies", color: palette.accent, mark: "striped bar", dash: "4 3" },
    { key: "booked", label: "Meetings booked", color: palette.success, mark: "dotted bar",
      dash: "1 4" },
  ];
  const fills: Record<string, string> = {
    sent: palette.primary,
    replied: `url(#${patternId}-stripes)`,
    booked: `url(#${patternId}-dots)`,
  };

  const active = campaigns.filter((c) => c.sent > 0 || c.replied > 0 || c.booked > 0);
  const shortNote = total > campaigns.length
    ? `Showing ${campaigns.length} of ${total} campaigns, the ones that sent most.` : null;

  if (active.length === 0) {
    return (
      <ChartCard title={title} description="Sent, replies and meetings booked in the period.">
        <NoData>No campaign sent a message, got a reply or booked a meeting in this period.</NoData>
      </ChartCard>
    );
  }

  const bars = active.slice(0, MAX_BARS).map((c) => ({
    name: labels.get(c.strategy_id) ?? c.name, sent: c.sent, replied: c.replied, booked: c.booked,
  }));
  const toggle = (key: string) => setHidden((current) => {
    const next = new Set(current);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });

  return (
    <ChartCard title={title} description="Sent, replies and meetings booked in the period.">
      <SeriesLegend series={series} hidden={hidden} onToggle={toggle} />
      <AxisTitle>Messages</AxisTitle>
      <ChartFigure label={`${title}: sent, replies and meetings booked for ${bars.length} campaign${bars.length === 1 ? "" : "s"}`}
                   height={260}>
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={bars} barGap={2} margin={{ top: 8, right: 16, bottom: 0, left: -8 }}>
            <defs>
              <pattern id={`${patternId}-stripes`} width="6" height="6" patternUnits="userSpaceOnUse"
                       patternTransform="rotate(45)">
                <rect width="6" height="6" fill={palette.accent} fillOpacity="0.25" />
                <rect width="3" height="6" fill={palette.accent} />
              </pattern>
              <pattern id={`${patternId}-dots`} width="6" height="6" patternUnits="userSpaceOnUse">
                <rect width="6" height="6" fill={palette.success} fillOpacity="0.25" />
                <circle cx="3" cy="3" r="1.6" fill={palette.success} />
              </pattern>
            </defs>
            <CartesianGrid stroke={palette.border} strokeDasharray="3 3" vertical={false} />
            <XAxis dataKey="name" tick={{ fontSize: 11, fill: palette.muted }}
                   stroke={palette.border} interval={0}
                   tickFormatter={(value: string) => (value.length > 16 ? `${value.slice(0, 15)}…` : value)} />
            <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: palette.muted }}
                   stroke={palette.border} width={44} />
            <Tooltip {...tooltipStyle} cursor={{ fill: palette.border, fillOpacity: 0.3 }} />
            {series.filter((s) => !hidden.has(s.key)).map((s) => (
              <Bar key={s.key} dataKey={s.key} name={s.label} fill={fills[s.key]} stroke={s.color}
                   strokeWidth={1} isAnimationActive={false} maxBarSize={36} />
            ))}
          </BarChart>
        </ResponsiveContainer>
      </ChartFigure>
      <AxisTitle className="text-center">Campaign</AxisTitle>
      {active.length > MAX_BARS && (
        <p className="mt-1 text-xs text-muted-foreground">
          The chart draws the {MAX_BARS} campaigns that sent most; the table has all {campaigns.length}.
        </p>
      )}
      {shortNote && <p className="mt-1 text-xs text-muted-foreground">{shortNote}</p>}
      <DataTable
        caption={`${title}, as a table`}
        rowHeader="Campaign"
        columns={[
          { key: "leads_total", label: "Leads (all time)" }, { key: "leads_added", label: "Leads added" },
          { key: "enrolled", label: "Enrolled" }, { key: "sent", label: "Sent" },
          { key: "replied", label: "Replies" }, { key: "booked", label: "Meetings booked" },
        ]}
        rows={campaigns.map((c) => ({
          key: c.strategy_id, header: labels.get(c.strategy_id) ?? c.name,
          values: { leads_total: c.leads_total, leads_added: c.leads_added, enrolled: c.enrolled,
                    sent: c.sent, replied: c.replied, booked: c.booked },
        }))}
      />
    </ChartCard>
  );
}
