"use client";

/** Sign-ins per day, as bars or a line. PRESENTATIONAL: it takes counts the
 *  caller already has and fetches nothing (built for the Security page).
 *
 *  If the caller counted from one page of a longer history, it must pass
 *  `partial` so the chart says so (MEMORY M-97: a page is not the whole).
 *
 *  Importing this file pulls in recharts. A page that does not otherwise
 *  chart anything should use the lazy export in ./signInCharts.lazy. */

import { Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { useChartPalette } from "@/components/crm/dashboard/primitives";
import {
  AxisTitle, ChartCard, ChartFigure, DataTable, NoData, formatDay, tooltipStyle,
} from "./overview/chartKit";

export interface SignInDay {
  /** YYYY-MM-DD, already in the zone the caller wants shown. */
  date: string;
  count: number;
}

export interface PartialNote {
  shown: number;
  total: number;
}

export function partialText(partial: PartialNote | undefined): string | null {
  if (!partial || partial.total <= partial.shown) return null;
  return `Counted from the ${partial.shown} most recent of ${partial.total} sign-ins.`;
}

export function SignInsPerDayChart({
  days, variant = "bar", timezone, partial,
}: { days: SignInDay[]; variant?: "bar" | "line"; timezone?: string; partial?: PartialNote }) {
  const palette = useChartPalette();
  const title = "Sign-ins per day";
  const note = [timezone ? `Days are in ${timezone}.` : null, partialText(partial)]
    .filter(Boolean).join(" ");
  const total = days.reduce((sum, d) => sum + d.count, 0);

  if (total === 0) {
    return (
      <ChartCard title={title} description={note || undefined}>
        <NoData>No sign-in recorded for these days.</NoData>
      </ChartCard>
    );
  }

  const axes = (
    <>
      <CartesianGrid stroke={palette.border} strokeDasharray="3 3" vertical={false} />
      <XAxis dataKey="date" tickFormatter={(value: string) => formatDay(value, false)}
             tick={{ fontSize: 11, fill: palette.muted }} stroke={palette.border} minTickGap={24} />
      <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: palette.muted }}
             stroke={palette.border} width={36} />
      <Tooltip {...tooltipStyle} labelFormatter={(value) => formatDay(String(value))} />
    </>
  );
  const margin = { top: 8, right: 16, bottom: 0, left: -8 };

  return (
    <ChartCard title={title} description={note || undefined}>
      <AxisTitle>Sign-ins</AxisTitle>
      <ChartFigure label={`${title}: ${total} in ${days.length} day${days.length === 1 ? "" : "s"}`}
                   height={200}>
        <ResponsiveContainer width="100%" height="100%">
          {variant === "line" ? (
            <LineChart data={days} margin={margin}>
              {axes}
              <Line type="monotone" dataKey="count" name="Sign-ins" stroke={palette.primary}
                    strokeWidth={2} isAnimationActive={false}
                    dot={{ r: 2.5, fill: palette.primary, strokeWidth: 0 }} />
            </LineChart>
          ) : (
            <BarChart data={days} margin={margin}>
              {axes}
              <Bar dataKey="count" name="Sign-ins" fill={palette.primary} isAnimationActive={false}
                   maxBarSize={32} />
            </BarChart>
          )}
        </ResponsiveContainer>
      </ChartFigure>
      <AxisTitle className="text-center">Day</AxisTitle>
      <DataTable
        caption={`${title}, as a table`}
        rowHeader="Day"
        columns={[{ key: "count", label: "Sign-ins" }]}
        rows={days.map((d) => ({ key: d.date, header: formatDay(d.date), values: { count: d.count } }))}
      />
    </ChartCard>
  );
}
