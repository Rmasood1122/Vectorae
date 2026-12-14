"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { getIcp } from "@/lib/api/strategies";
import { type PipelineRunRow, runChosenStrategy } from "@/lib/api/pipelineRun";
import { useStrategyChoice } from "@/components/strategy/useStrategyChoice";
import { Button } from "@/components/ui/button";
import type { StrategyOut } from "@/lib/api/types";

interface RunPipelineButtonProps {
  strategyId: string;
  disabled?: boolean;
}

/** Run Pipeline button: sources new leads and dispatches due messages.
 *  Requires ICP criteria to be set.
 *
 *  It ASKS FIRST (run-pipeline-v2 P1.3; the owner's words: "I want this
 *  workflow in every Run Pipeline Button: when I click on Run Pipeline ask to
 *  select a strategy"). The click opens the chooser with this page's strategy
 *  marked; nothing is posted until a strategy is confirmed there, and the one
 *  confirmed is the one run — which may be a different one. */
export function RunPipelineButton({ strategyId, disabled }: RunPipelineButtonProps) {
  const queryClient = useQueryClient();

  const { data: icpData } = useQuery({
    queryKey: ["strategy-icp", strategyId],
    queryFn: () => getIcp(strategyId),
    staleTime: 0,  // Always fetch fresh to reflect auto-selected ICP
  });

  const runMutation = useMutation({
    // "Verified leads first" is what this button has always sent.
    mutationFn: (strategy: StrategyOut): Promise<PipelineRunRow> =>
      runChosenStrategy(strategy, { verifiedLeadsFirst: true }),
    onSuccess: (row) => {
      // The server's own sentence, worded as the Pipeline page words it. Said
      // by name when it is not the strategy this page is about.
      const said = [row.hint, row.sourcingMessage, row.text].filter(Boolean).join(" ");
      const message = row.strategyId === strategyId ? said : `${row.name}: ${said}`;
      if (row.state === "done") toast.success(message);
      else if (row.state === "failed") toast.error(message);
      else toast.warning(message);
      queryClient.invalidateQueries({ queryKey: ["strategy-lead-target", row.strategyId] });
      queryClient.invalidateQueries({ queryKey: ["strategy-leads", row.strategyId] });
      queryClient.invalidateQueries({ queryKey: ["strategy", row.strategyId] });
    },
    onError: (err: unknown) => {
      const message = err instanceof Error ? err.message : "Failed to run pipeline";
      toast.error(message);
    },
  });

  const choice = useStrategyChoice({
    preselectedId: strategyId,
    onChosen: (strategy) => runMutation.mutate(strategy),
  });

  const hasIcp = icpData?.has_criteria ?? false;
  const isDisabled = disabled || !hasIcp || runMutation.isPending;

  return (
    <>
      <Button
        onClick={() => {
          if (!hasIcp) {
            toast.error("Set search criteria first");
            return;
          }
          choice.ask();
        }}
        disabled={isDisabled}
        title={!hasIcp ? "Set search criteria first" : ""}
      >
        {runMutation.isPending ? "Starting..." : "Run Pipeline"}
      </Button>
      {choice.picker}
    </>
  );
}
