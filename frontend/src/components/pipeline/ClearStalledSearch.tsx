"use client";

/** "Clear stuck search": the owner's own way out of a lead search that
 *  stopped and never finished (docs/features/stuck-lead-search.md).
 *
 *  Such a search is still listed as running, so neither Run Pipeline nor the
 *  daily job starts a new one, and the product used to answer "ask your
 *  administrator". Two steps, never one:
 *    1. the first press is a PREVIEW (`dry_run: true`): which search, where
 *       it stopped, how many leads it holds, and that none is deleted;
 *    2. a separate confirmation applies it.
 *  It does not then run the pipeline: that route is rate limited and starts
 *  paid lead sourcing, so the person presses it themselves.
 *
 *  Every sentence about the search is the server's own; a refusal is shown
 *  in the server's words. Used in the Run Pipeline result row (Pipeline and
 *  Campaigns pages) and on the strategy page's Stuck leads card. */

import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api/client";
import {
  type ClearStalledReport,
  type StalledSearch,
  clearStalledSearch,
} from "@/lib/api/pipelineRun";

function errorText(err: unknown): string | null {
  if (!err) return null;
  if (!(err instanceof ApiError)) {
    return "Could not reach the server. Check your connection and try again.";
  }
  if (err.status === 404) return "This strategy was not found for the account you are working in.";
  return err.detail || `The server answered ${err.status}.`;
}

function Search({ search }: { search: StalledSearch }) {
  return (
    <li>
      <p>{search.summary}</p>
      {search.caution && (
        <p role="note" className="mt-1 font-medium text-foreground">{search.caution}</p>
      )}
      {search.next_steps.length > 0 && (
        <ul className="mt-1 list-disc space-y-0.5 pl-4">
          {search.next_steps.map((step) => (
            <li key={step.action}>{step.message}</li>
          ))}
        </ul>
      )}
    </li>
  );
}

export function ClearStalledSearch({ strategyId }: { strategyId: string }) {
  const qc = useQueryClient();
  const [preview, setPreview] = useState<ClearStalledReport | null>(null);
  const [applied, setApplied] = useState<ClearStalledReport | null>(null);

  const check = useMutation({
    mutationFn: () => clearStalledSearch(strategyId, true),
    onSuccess: (report) => { setApplied(null); setPreview(report); },
  });
  const apply = useMutation({
    mutationFn: () => clearStalledSearch(strategyId, false),
    onSuccess: (report) => {
      setPreview(null);
      setApplied(report);
      // What the Doctor and the lead counts said about this strategy is stale.
      void qc.invalidateQueries({ queryKey: ["doctor"] });
      void qc.invalidateQueries({ queryKey: ["leads", strategyId] });
    },
  });

  const error = errorText(check.error ?? apply.error);
  const busy = check.isPending || apply.isPending;
  const open = preview !== null || applied !== null || error !== null;

  return (
    <div data-testid="clear-stalled-search"
         className={open ? "mt-2 w-full space-y-2 text-sm font-normal" : "mt-2"}>
      {!preview && !applied && (
        <Button variant="outline" size="sm" disabled={busy}
                onClick={() => { apply.reset(); check.mutate(); }}>
          {check.isPending ? "Checking…" : "Clear stuck search"}
        </Button>
      )}

      {error && <p role="alert" className="text-destructive">{error}</p>}

      {preview && preview.cleared.length === 0 && (
        <div className="space-y-2">
          <p role="status" className="text-muted-foreground">{preview.message}</p>
          <Button variant="ghost" size="sm" onClick={() => setPreview(null)}>Close</Button>
        </div>
      )}

      {preview && preview.cleared.length > 0 && (
        <div className="space-y-2 rounded border border-border bg-muted/40 p-2">
          <p className="font-medium text-foreground">
            This will clear {preview.cleared.length === 1
              ? "this lead search"
              : `these ${preview.cleared.length} lead searches`}, so that a new one can
            start. No lead is deleted and no lead changes.
          </p>
          <ul className="space-y-2 text-muted-foreground">
            {preview.cleared.map((search) => <Search key={search.batch_id} search={search} />)}
          </ul>
          {preview.skipped_running.length > 0 && (
            <p className="text-muted-foreground">
              {preview.skipped_running.length} other lead search(es) made progress recently
              and will be left alone; no new search starts until that finishes.
            </p>
          )}
          <p className="text-xs text-muted-foreground">
            Clearing starts nothing and costs nothing. The next lead search is paid for
            like any other.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" disabled={busy} onClick={() => apply.mutate()}>
              {apply.isPending ? "Clearing…" : "Yes, clear it"}
            </Button>
            <Button variant="ghost" size="sm" disabled={busy}
                    onClick={() => { apply.reset(); setPreview(null); }}>
              Cancel
            </Button>
          </div>
        </div>
      )}

      {applied && (
        <div role="status" className="space-y-1 rounded border border-border bg-muted/40 p-2">
          <p className="font-medium text-foreground">
            Cleared. {applied.can_search_again
              ? "Run the pipeline again to start a new lead search."
              : "Another lead search of this strategy made progress recently, so no new "
                + "one starts until it finishes."}
          </p>
          {applied.cleared.some((search) => search.next_steps.length > 0) && (
            <ul className="list-disc space-y-0.5 pl-4 text-muted-foreground">
              {applied.cleared.flatMap((search) => search.next_steps.map((step) => (
                <li key={`${search.batch_id}-${step.action}`}>{step.message}</li>
              )))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
