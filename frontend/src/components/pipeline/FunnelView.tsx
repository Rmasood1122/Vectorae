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
 * Every lead status, placed as either a RUNG (a step people pass through) or
 * an EXIT (they stopped here).
 *
 * `Record<LeadStatus, ...>` on purpose: it is a compile error to add a status
 * to the API union and not place it here. The first version listed the rungs
 * and exits by hand and silently omitted `opportunity`, `closed_lost` and
 * `disqualified` -- those leads counted towards the total and appeared on no
 * row, so the percentages did not add up.
 */
const STAGE_ROLE: Record<LeadStatus, "rung" | "exit"> = {
  sourced: "rung",
  enriched: "rung",
  email_found: "rung",
  verified: "rung",
  contacted: "rung",
  replied: "rung",
  meeting_booked: "rung",
  opportunity: "rung",
  closed_won: "rung",
  flagged: "exit",
  dropped: "exit",
  closed_lost: "exit",
  disqualified: "exit",
  unsubscribed: "exit",
};

/** The rungs, in the order people pass through them. */
const FUNNEL_STAGES: LeadStatus[] = [
  "sourced",
  "enriched",
  "email_found",
  "verified",
  "contacted",
  "replied",
  "meeting_booked",
  "opportunity",
  "closed_won",
];

const EXIT_STAGES: LeadStatus[] = (Object.keys(STAGE_ROLE) as LeadStatus[])
  .filter((s) => STAGE_ROLE[s] === "exit");

function pct(part: number, whole: number): number {
  return whole > 0 ? Math.round((part / whole) * 100) : 0;
}

export function FunnelView({ leads }: { leads: LeadOut[] }) {
  const count = (status: LeadStatus) =>
    leads.filter((l) => l.status === status).length;

  /**
   * CUMULATIVE: a rung counts everyone at that stage OR ANY LATER ONE,
   * because someone now at "Email sent" did reach "Company found".
   *
   * Counting the exact status instead -- which this did at first -- makes the
   * funnel non-monotonic and inverts it: a healthy pipeline of 100 contacted
   * leads drew an EMPTY top and printed "100 fewer than the step above",
   * which is the opposite of what happened.
   *
   * A lead that EXITED (dropped, flagged, lost, not a fit) is on no rung: we
   * cannot know from its status which rung it reached before leaving, so
   * guessing would invent data. The exits are counted on their own below.
   */
  const rungIndex = new Map(FUNNEL_STAGES.map((s, i) => [s, i]));
  const reached = (from: number) =>
    leads.filter((l) => {
      const i = rungIndex.get(l.status as LeadStatus);
      return i !== undefined && i >= from;
    }).length;

  const rows = FUNNEL_STAGES.map((status, i) => ({ status, n: reached(i) }));
  const widest = Math.max(...rows.map((r) => r.n), 1);
  const total = leads.length;

  return (
    <div className="space-y-4">
      <ol className="space-y-1.5" aria-label="Pipeline funnel">
        {rows.map((row, i) => {
          const previous = i === 0 ? null : rows[i - 1];
          // With cumulative counting the gap between two rungs is EXACTLY the
          // number of leads sitting at the earlier one, so the line can name
          // it instead of hinting. It still claims nothing about failure: a
          // lead waiting at a stage has not been lost, it has not moved on
          // YET, and a funnel cannot tell "not yet" from "never".
          const waiting = previous ? count(previous.status) : 0;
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
              {waiting > 0 && previous && (
                <p className="mt-0.5 text-xs text-muted-foreground">
                  {waiting} still at {stageLabel(previous.status)}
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
