"use client";

/** A pie or a donut of parts of one whole, with a legend that lists every
 *  part's count and share and a table alternative.
 *
 *  Each slice carries the NUMBER of its legend entry, so a slice can be read
 *  without telling its colour from its neighbour's. */

import { useState, type ReactNode } from "react";
import { Cell, Pie, PieChart, ResponsiveContainer, Tooltip } from "recharts";

import { useChartPalette } from "@/components/crm/dashboard/primitives";
import { cn } from "@/lib/utils";
import { ChartCard, ChartFigure, DataTable, NoData, percent, tooltipStyle } from "./chartKit";

export interface SharePart {
  key: string;
  label: string;
  count: number;
}

/** Slices drawn; the smallest parts beyond this are drawn as one "Other". */
const MAX_SLICES = 6;

export function slices(parts: SharePart[]): SharePart[] {
  const present = parts.filter((p) => p.count > 0).sort((a, b) => b.count - a.count);
  if (present.length <= MAX_SLICES) return present;
  const rest = present.slice(MAX_SLICES - 1);
  return [
    ...present.slice(0, MAX_SLICES - 1),
    { key: "__other__", label: `Other (${rest.length} more)`,
      count: rest.reduce((sum, p) => sum + p.count, 0) },
  ];
}

export function ShareChart({
  title, description, parts, variant, unit, emptyHint, footer, centerLabel,
}: {
  title: string;
  description?: ReactNode;
  parts: SharePart[];
  variant: "donut" | "pie";
  /** What is being counted, plural: "leads", "messages". */
  unit: string;
  emptyHint?: string;
  footer?: ReactNode;
  centerLabel?: string;
}) {
  const palette = useChartPalette();
  const [chosen, setChosen] = useState<string | null>(null);
  const drawn = slices(parts);
  const total = parts.reduce((sum, p) => sum + p.count, 0);
  const colors = [palette.primary, palette.accent, palette.success, palette.warning,
                  palette.destructive, palette.muted];

  if (total === 0) {
    return (
      <ChartCard title={title} description={description}>
        <NoData>{emptyHint}</NoData>
        {footer}
      </ChartCard>
    );
  }

  return (
    <ChartCard title={title} description={description}>
      <div className="grid items-center gap-4 sm:grid-cols-2">
        <div className="relative">
          <ChartFigure label={`${title}: ${drawn.map((p) => `${p.label} ${p.count}`).join(", ")}`}
                       height={220}>
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie data={drawn} dataKey="count" nameKey="label" isAnimationActive={false}
                     innerRadius={variant === "donut" ? "55%" : 0} outerRadius="80%"
                     stroke="rgb(var(--card))" strokeWidth={2} labelLine={false}
                     label={({ index, x, y }: { index?: number; x?: number; y?: number }) => (
                       <text x={x} y={y} textAnchor="middle" dominantBaseline="central"
                             fontSize={11} fill={palette.muted}>{(index ?? 0) + 1}</text>
                     )}>
                  {drawn.map((part, index) => (
                    <Cell key={part.key} fill={colors[index % colors.length]}
                          fillOpacity={chosen && chosen !== part.key ? 0.35 : 1} />
                  ))}
                </Pie>
                <Tooltip {...tooltipStyle} />
              </PieChart>
            </ResponsiveContainer>
          </ChartFigure>
          {variant === "donut" && (
            <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
              <span className="text-xl font-semibold tabular-nums">{total.toLocaleString()}</span>
              <span className="text-[11px] text-muted-foreground">{centerLabel ?? unit}</span>
            </div>
          )}
        </div>
        <ul aria-label={title} className="space-y-1 text-xs">
          {drawn.map((part, index) => (
            <li key={part.key}>
              <button
                type="button"
                aria-pressed={chosen === part.key}
                onClick={() => setChosen((current) => (current === part.key ? null : part.key))}
                className={cn(
                  "flex min-h-6 w-full items-center gap-2 rounded px-1.5 py-1 text-left",
                  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-[rgb(var(--primary))]",
                  chosen === part.key && "bg-muted",
                )}
              >
                <span aria-hidden="true" className="inline-block h-3 w-3 shrink-0 rounded-sm"
                      style={{ background: colors[index % colors.length] }} />
                <span className="w-4 shrink-0 text-muted-foreground">{index + 1}.</span>
                <span className="min-w-0 flex-1 truncate">{part.label}</span>
                <span className="tabular-nums">{part.count.toLocaleString()}</span>
                <span className="w-12 text-right tabular-nums text-muted-foreground">
                  ({percent(part.count, total)})
                </span>
              </button>
            </li>
          ))}
        </ul>
      </div>
      {footer}
      <DataTable
        caption={`${title}, as a table`}
        rowHeader={unit.charAt(0).toUpperCase() + unit.slice(1)}
        columns={[{ key: "count", label: "Count" }, { key: "share", label: "Share" }]}
        rows={parts.map((p) => ({
          key: p.key, header: p.label,
          values: { count: p.count, share: percent(p.count, total) },
        }))}
      />
    </ChartCard>
  );
}
