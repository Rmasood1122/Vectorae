"use client";

/**
 * The pipeline as a funnel instead of a board.
 *
 * The board answers "who is where". The funnel answers the question the board
 * cannot: WHERE DO PEOPLE FALL OUT. One account had 542 leads and 16 ready to
 * send, and nothing on screen made that visible -- you had to count cards.
 *
 * So each row shows the count, a bar for size, and how many were LOST since
 * the stage before it. The drop is the point of the view; without it this is
 * just a list with bars.
 *
 * Stage wording comes from lib/plainWords, the same list the board uses.
 */

import type { LeadOut, LeadStatus } from "@/lib/api/types";
import { stageHelp, stageLabel } from "@/lib/plainWords";
import { cn } from "@/lib/utils";

/**
 * The funnel's order, which is NOT the board's column order: a funnel must be
 * monotonic -- each stage a subset of the one above -- or the bars lie.
 * `flagged` and `dropped` are exits, not steps, so they are shown separately
 * below rather than as rungs people pass through.
 */
const FUNNEL_STAGES: LeadStatus[] = [
  "sourced",
  "enriched",
  "email_found",
  "verified",
  "contacted",
  "replied",
  "meeting_booked",
  "closed_won",
];

const EXIT_STAGES: LeadStatus[] = ["flagged", "dropped"];

function pct(part: number, whole: number): number {
  return whole > 0 ? Math.round((part / whole) * 100) : 0;
}

export function FunnelView({ leads }: { leads: LeadOut[] }) {
  const count = (status: LeadStatus) =>
    leads.filter((l) => l.status === status).length;

  const rows = FUNNEL_STAGES.map((status) => ({ status, n: count(status) }));
  const widest = Math.max(...rows.map((r) => r.n), 1);
  const total = leads.length;

  return (
    <div className="space-y-4">
      <ol className="space-y-1.5" aria-label="Pipeline funnel">
        {rows.map((row, i) => {
          const previous = i === 0 ? null : rows[i - 1];
          // The gap to the stage above. Worded as "fewer than", NOT "did not
          // reach": in outreach a lead at an earlier stage has not failed, it
          // has not got there YET. A funnel cannot tell "not yet" from
          // "never", so the line states the difference and claims nothing
          // about why.
          const lost = previous && previous.n > row.n ? previous.n - row.n : 0;
          return (
            <li key={row.status}>
              <div className="flex items-baseline justify-between gap-2 text-sm">
                <span className="font-medium">{stageLabel(row.status)}</span>
                <span className="tabular-nums text-muted-foreground">
                  {row.n}
                  {total > 0 && (
                    <span className="ml-1.5 text-xs">({pct(row.n, total)}%)</span>
                  )}
                </span>
              </div>
              <div
                className="mt-0.5 h-6 w-full rounded bg-muted"
                title={stageHelp(row.status)}
              >
                <div
                  className={cn("h-6 rounded bg-primary/70", row.n === 0 && "bg-transparent")}
                  style={{ width: `${pct(row.n, widest)}%` }}
                  data-testid={`funnel-bar-${row.status}`}
                />
              </div>
              {lost > 0 && (
                <p className="mt-0.5 text-xs text-muted-foreground">
                  {lost} fewer than the step above
                </p>
              )}
            </li>
          );
        })}
      </ol>

      <div className="rounded border border-border p-3">
        <p className="text-xs font-medium">Left the funnel</p>
        <p className="mt-1 text-xs text-muted-foreground">
          These are not a step people pass through — they stopped here.
        </p>
        <ul className="mt-2 space-y-1">
          {EXIT_STAGES.map((status) => (
            <li key={status} className="flex justify-between gap-2 text-sm">
              <span title={stageHelp(status)}>{stageLabel(status)}</span>
              <span className="tabular-nums text-muted-foreground">
                {count(status)}
                {total > 0 && (
                  <span className="ml-1.5 text-xs">({pct(count(status), total)}%)</span>
                )}
              </span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
