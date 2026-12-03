"use client";

/** Is a Run Pipeline loop going in this tab, for the workspace in use?
 *
 *  The run is a loop in the browser: one request per strategy, in turn
 *  (app/(app)/pipeline/page.tsx). Anything that reloads or leaves the page
 *  -- switching workspace does (WorkspaceSwitcher), closing the tab does --
 *  cuts it short with some strategies run and the rest silently not. The
 *  page publishes its progress in the React Query cache (pipelineRunKey);
 *  these hooks read that same entry, so no second store is involved. */

import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { type PipelineRunSnapshot, pipelineRunKey } from "@/lib/api/pipelineRun";

export const PIPELINE_RUN_IN_PROGRESS_TEXT =
  "A pipeline run is in progress. Wait for it to finish before switching workspace.";

/** The run's cache entry. Never fetched: the Pipeline page writes it. */
export function usePipelineRunSnapshot(): PipelineRunSnapshot | null {
  const { data } = useQuery<PipelineRunSnapshot | null>({
    queryKey: pipelineRunKey(),
    queryFn: () => null,
    enabled: false,
    gcTime: Infinity,
  });
  return data ?? null;
}

export function usePipelineRunInProgress(): boolean {
  return !!usePipelineRunSnapshot()?.running;
}

/** While a run is in progress, ask the browser to confirm before the page is
 *  closed or reloaded. Removed the moment the run ends. */
export function useLeaveWarningWhileRunning(running: boolean): void {
  useEffect(() => {
    if (!running) return undefined;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      // Chrome shows its prompt only when returnValue is set.
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [running]);
}
