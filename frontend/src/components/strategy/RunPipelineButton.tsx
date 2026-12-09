"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { getIcp, runPipeline } from "@/lib/api/strategies";
import { Button } from "@/components/ui/button";

interface RunPipelineButtonProps {
  strategyId: string;
  disabled?: boolean;
}

/** Run Pipeline button: sources new leads and dispatches due messages.
 *  Requires ICP criteria to be set. */
export function RunPipelineButton({ strategyId, disabled }: RunPipelineButtonProps) {
  const queryClient = useQueryClient();

  const { data: icpData } = useQuery({
    queryKey: ["strategy-icp", strategyId],
    queryFn: () => getIcp(strategyId),
    staleTime: 0,  // Always fetch fresh to reflect auto-selected ICP
  });

  const runMutation = useMutation({
    mutationFn: () => runPipeline(strategyId, { verified_leads_first: true }),
    onSuccess: (result) => {
      if (result.nothing_happened) {
        toast.warning(result.nothing_happened_reason || "Pipeline ran but nothing happened");
      } else if (!result.ok) {
        toast.error(result.sourcing_message || "Pipeline did not start");
      } else {
        toast.success(result.summary || result.sourcing_message || "Pipeline started");
      }
      queryClient.invalidateQueries({ queryKey: ["strategy-lead-target", strategyId] });
      queryClient.invalidateQueries({ queryKey: ["strategy-leads", strategyId] });
      queryClient.invalidateQueries({ queryKey: ["strategy", strategyId] });
    },
    onError: (err: unknown) => {
      const message = err instanceof Error ? err.message : "Failed to run pipeline";
      toast.error(message);
    },
  });

  const hasIcp = icpData?.has_criteria ?? false;
  const isDisabled = disabled || !hasIcp || runMutation.isPending;

  return (
    <Button
      onClick={() => {
        if (!hasIcp) {
          toast.error("Set search criteria first");
          return;
        }
        runMutation.mutate();
      }}
      disabled={isDisabled}
      title={!hasIcp ? "Set search criteria first" : ""}
    >
      {runMutation.isPending ? "Starting..." : "Run Pipeline"}
    </Button>
  );
}
