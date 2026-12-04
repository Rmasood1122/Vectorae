"use client";

/** LINE chart: messages sent, replies and meetings booked per day.
 *
 *  `sent` is messages with status sent or bounced by `sent_at`; `replied` and
 *  `booked` are `outcomes` rows by `ts`; a day is a calendar day in the
 *  account's zone (docs/features/analytics-overview.md section 2). */

import { useMemo, useState } from "react";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import type { OverviewDay } from "@/lib/api/analyticsOverview";
import { useChartPalette } from "@/components/crm/dashboard/primitives";
import {
  AxisTitle, ChartCard, ChartFigure, DataTable, NoData, SeriesLegend, formatDay, tooltipStyle,
  type SeriesKey,
} from "./chartKit";

export function DailyActivityChart({ days, timezone }: { days: OverviewDay[]; timezone: string }) {
  const palette = useChartPalette();
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const series: SeriesKey[] = useMemo(() => [
    { key: "sent", label: "Sent", color: palette.primary, mark: "solid line", dash: "" },
    { key: "replied", label: "Replies", color: palette.accent, mark: "dashed line", dash: "7 4" },
    { key: "booked", label: "Meetings booked", color: palette.success, mark: "dotted line",
      dash: "2 4" },
  ], [palette]);

  const hasData = days.some((d) => d.sent > 0 || d.replied > 0 || d.booked > 0);
  const title = "Sent, replies and meetings booked per day";
  const zoneNote = `Days are in ${timezone}.`;

  if (!hasData) {
    return (
      <ChartCard title={title} description={zoneNote}>
        <NoData>Nothing was sent, answered or booked in this period.</NoData>
      </ChartCard>
    );
  }

  const toggle = (key: string) => setHidden((current) => {
    const next = new Set(current);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });
  const showDots = days.length <= 31;

  return (
    <ChartCard title={title} description={zoneNote}>
      <SeriesLegend series={series} hidden={hidden} onToggle={toggle} />
      <AxisTitle>Messages per day</AxisTitle>
      <ChartFigure label={`${title}, ${formatDay(days[0].date)} to ${formatDay(days[days.length - 1].date)}`}
                   height={260}>
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={days} margin={{ top: 8, right: 16, bottom: 0, left: -8 }}>
            <CartesianGrid stroke={palette.border} strokeDasharray="3 3" vertical={false} />
            <XAxis dataKey="date" tickFormatter={(value: string) => formatDay(value, false)}
                   tick={{ fontSize: 11, fill: palette.muted }} stroke={palette.border}
                   minTickGap={24} />
            <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: palette.muted }}
                   stroke={palette.border} width={44} />
            <Tooltip {...tooltipStyle} labelFormatter={(value) => formatDay(String(value))} />
            {series.filter((s) => !hidden.has(s.key)).map((s) => (
              <Line key={s.key} type="monotone" dataKey={s.key} name={s.label} stroke={s.color}
                    strokeWidth={2} strokeDasharray={s.dash} isAnimationActive={false}
                    dot={showDots ? { r: 2.5, fill: s.color, strokeWidth: 0 } : false}
                    activeDot={{ r: 4 }} />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </ChartFigure>
      <AxisTitle className="text-center">Day</AxisTitle>
      <DataTable
        caption={`${title}, as a table`}
        rowHeader="Day"
        columns={[{ key: "sent", label: "Sent" }, { key: "replied", label: "Replies" },
                  { key: "booked", label: "Meetings booked" }]}
        rows={days.map((d) => ({
          key: d.date, header: formatDay(d.date),
          values: { sent: d.sent, replied: d.replied, booked: d.booked },
        }))}
      />
    </ChartCard>
  );
}
