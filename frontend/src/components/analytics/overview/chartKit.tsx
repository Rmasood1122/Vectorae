"use client";

/** Shared pieces of the Analytics overview charts.
 *
 *  Three rules every chart here follows:
 *   - an empty series renders <NoData>, never axes with a line of zeros;
 *   - the chart is one `role="img"` with a label, and the same numbers sit in
 *     a real <table> under "Show the numbers as a table";
 *   - colour is never the only thing telling two series apart (dash pattern,
 *     hatch, or a number printed on the slice), and every colour is a theme
 *     variable, so the light and dark presets recolour it. */

import { useId, type ReactNode } from "react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { cn } from "@/lib/utils";

/** "2026-12-01" -> "Dec 1, 2026". The date is already a calendar day in the
 *  account's zone, so it is formatted as-is (UTC in, UTC out). */
export function formatDay(day: string, withYear = true): string {
  const date = new Date(`${day}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return day;
  return date.toLocaleDateString("en-US", {
    month: "short", day: "numeric", timeZone: "UTC", ...(withYear ? { year: "numeric" } : {}),
  });
}

/** An instant in the named zone: "Dec 2, 12:05 PM". */
export function formatInstant(iso: string | null | undefined, timeZone: string): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const options: Intl.DateTimeFormatOptions = {
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
  };
  try {
    return date.toLocaleString("en-US", { ...options, timeZone });
  } catch {
    return date.toLocaleString("en-US", { ...options, timeZone: "UTC" });
  }
}

export function percent(part: number, whole: number): string {
  return whole > 0 ? `${Math.round((part / whole) * 100)}%` : "—";
}

/** Tooltip colours from the theme, so it is readable on every preset. */
export const tooltipStyle = {
  contentStyle: {
    background: "rgb(var(--card))",
    border: "1px solid rgb(var(--border))",
    borderRadius: 6,
    color: "rgb(var(--card-foreground))",
    fontSize: 12,
  },
  labelStyle: { color: "rgb(var(--card-foreground))", fontWeight: 600 },
  itemStyle: { color: "rgb(var(--card-foreground))" },
} as const;

export function ChartCard({
  title, description, children, className,
}: { title: string; description?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle className="text-sm">{title}</CardTitle>
        {description && <p className="text-xs text-muted-foreground">{description}</p>}
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}

export function NoData({ children }: { children?: ReactNode }) {
  return (
    <div className="rounded border border-dashed border-border px-4 py-8 text-center text-sm text-muted-foreground">
      <p className="font-medium">No data yet</p>
      {children && <p className="mt-1 text-xs">{children}</p>}
    </div>
  );
}

/** The chart itself: one image to assistive technology, with a name. */
export function ChartFigure({
  label, height, children,
}: { label: string; height: number; children: ReactNode }) {
  return (
    <div role="img" aria-label={label} style={{ height }} className="w-full">
      {children}
    </div>
  );
}

export function AxisTitle({ children, className }: { children: ReactNode; className?: string }) {
  return <p className={cn("text-[11px] text-muted-foreground", className)}>{children}</p>;
}

export interface TableColumn {
  key: string;
  label: string;
}

/** The text alternative: the chart's numbers as a table, one keystroke away. */
export function DataTable({
  caption, rowHeader, columns, rows,
}: {
  caption: string;
  rowHeader: string;
  columns: TableColumn[];
  rows: { key: string; header: string; values: Record<string, string | number> }[];
}) {
  const id = useId();
  return (
    <details className="mt-3 text-xs">
      <summary className="cursor-pointer rounded text-muted-foreground hover:text-foreground focus-visible:outline focus-visible:outline-2 focus-visible:outline-[rgb(var(--primary))]">
        Show the numbers as a table
      </summary>
      <div className="mt-2 max-h-64 overflow-auto">
        <table className="w-full text-left tabular-nums" aria-labelledby={id}>
          <caption id={id} className="sr-only">{caption}</caption>
          <thead>
            <tr className="border-b border-border text-muted-foreground">
              <th scope="col" className="py-1 pr-3 font-medium">{rowHeader}</th>
              {columns.map((column) => (
                <th key={column.key} scope="col" className="py-1 pr-3 text-right font-medium">
                  {column.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.key} className="border-b border-border/40">
                <th scope="row" className="py-1 pr-3 font-normal">{row.header}</th>
                {columns.map((column) => (
                  <td key={column.key} className="py-1 pr-3 text-right">{row.values[column.key]}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

export interface SeriesKey {
  key: string;
  label: string;
  color: string;
  /** What tells this series apart without colour, in words. */
  mark: string;
  /** SVG dash array of the line sample (empty = solid). */
  dash?: string;
}

/** A legend that is also a control: each entry is a button that hides or
 *  shows its series, reachable and operable from the keyboard. */
export function SeriesLegend({
  series, hidden, onToggle,
}: { series: SeriesKey[]; hidden: ReadonlySet<string>; onToggle: (key: string) => void }) {
  return (
    <ul className="mb-2 flex flex-wrap gap-2" aria-label="Series shown">
      {series.map((item) => {
        const shown = !hidden.has(item.key);
        return (
          <li key={item.key}>
            <button
              type="button"
              aria-pressed={shown}
              onClick={() => onToggle(item.key)}
              className={cn(
                "inline-flex min-h-6 items-center gap-1.5 rounded border border-border px-2 py-1 text-xs",
                "focus-visible:outline focus-visible:outline-2 focus-visible:outline-[rgb(var(--primary))]",
                shown ? "text-foreground" : "text-muted-foreground line-through",
              )}
            >
              <svg width="22" height="8" aria-hidden="true">
                <line x1="0" y1="4" x2="22" y2="4" stroke={item.color} strokeWidth="2.5"
                      strokeDasharray={item.dash || undefined} />
              </svg>
              {item.label}
              <span className="text-muted-foreground">({item.mark})</span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}
