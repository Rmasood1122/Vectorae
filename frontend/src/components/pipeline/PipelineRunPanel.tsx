"use client";

import Link from "next/link";
import {
  PIPELINE_RUN_STATE_LABEL,
  type PipelineRunRow,
  type PipelineRunState,
  needsAttention,
  somethingHappened,
} from "@/lib/api/pipelineRun";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

const TONE: Record<PipelineRunState, "success" | "warning" | "destructive" | "default"> = {
  done: "success",
  no_search: "warning",
  partial: "warning",
  nothing: "default",
  refused: "warning",
  rate_limited: "warning",
  failed: "destructive",
};

/** One strategy's outcome: the state in words, then -- most important first
 *  -- the server's sentence about a lead search that did not start or looks
 *  stuck, a plain line for a known refusal, and the server's own summary or
 *  refusal text. Shared by the Pipeline page's panel and the Campaigns page's
 *  run button, so both word the same outcome the same way. */
export function PipelineRunOutcome({ row }: { row: PipelineRunRow }) {
  return (
    <div className="min-w-0 flex-1">
      <Badge tone={TONE[row.state]}>{PIPELINE_RUN_STATE_LABEL[row.state]}</Badge>
      {row.sourcingMessage && (
        <p data-testid="pipeline-run-sourcing"
           className="mt-1 break-words rounded border border-warning bg-card p-2 font-medium text-foreground">
          <span className="block text-xs font-semibold uppercase tracking-wide text-warning">
            Lead search
          </span>
          {row.sourcingMessage}
        </p>
      )}
      {row.hint && (
        <p data-testid="pipeline-run-hint" className="mt-1 break-words font-medium text-foreground">
          {row.hint}
        </p>
      )}
      <p className="mt-1 break-words text-muted-foreground">{row.text}</p>
    </div>
  );
}

/** What the last Run Pipeline click did, one row per strategy.
 *
 *  It stays on the page until dismissed: a toast is gone in a few seconds,
 *  and "nothing happened, because ..." is exactly what a person needs to read
 *  at their own pace. Every state is written in words (the badge's colour is
 *  decoration), and the text under it is the server's own summary or refusal. */
export function PipelineRunPanel({
  rows,
  total,
  running,
  onDismiss,
}: {
  rows: PipelineRunRow[];
  /** How many strategies this click covers (rows arrive one by one). */
  total: number;
  running: boolean;
  onDismiss: () => void;
}) {
  const happened = rows.filter(somethingHappened).length;
  const attention = rows.filter(needsAttention).length;
  return (
    <section
      aria-label="Run Pipeline results"
      className="rounded border border-border bg-card p-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold">Run Pipeline results</h2>
          <p role="status" className="text-sm text-muted-foreground">
            {running
              ? `Running… ${rows.length} of ${total} campaign(s) answered so far. `
                + "Keep this page open until it finishes."
              : `Something happened for ${happened} of ${total} campaign(s).`
                + (attention
                  ? ` ${attention} ${attention === 1 ? "needs" : "need"} attention.`
                  : "")}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/pending"
            className="inline-flex h-8 items-center rounded border border-border px-3 text-xs font-medium hover:bg-muted"
          >
            Open Needs approval
          </Link>
          {!running && (
            <Button variant="outline" size="sm" onClick={onDismiss}
                    aria-label="Dismiss Run Pipeline results">
              Dismiss
            </Button>
          )}
        </div>
      </div>
      <ul className="mt-3 divide-y divide-border">
        {rows.map((row) => (
          <li key={row.strategyId} data-testid={`pipeline-run-row-${row.strategyId}`}
              className="flex flex-col gap-1 py-2 text-sm sm:flex-row sm:items-start sm:gap-3">
            <div className="flex shrink-0 items-center gap-2 sm:w-64">
              <span className="min-w-0 truncate font-medium" title={row.name}>{row.name}</span>
            </div>
            <PipelineRunOutcome row={row} />
          </li>
        ))}
      </ul>
    </section>
  );
}
