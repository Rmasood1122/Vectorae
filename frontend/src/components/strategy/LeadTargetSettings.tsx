"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  clearLeadTarget, getLeadTarget, setLeadTarget,
  type LeadTargetInfo,
} from "@/lib/api/strategies";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

interface LeadTargetSettingsProps {
  strategyId: string;
}

/** Monthly lead target configuration with slider.
 *  Controls automatic sourcing pacing throughout the month. */
export function LeadTargetSettings({ strategyId }: LeadTargetSettingsProps) {
  const MAX_LEADS = 100000; // Server will validate against plan limit
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [localTarget, setLocalTarget] = useState<number | null>(null);

  const { data, isLoading, error } = useQuery({
    queryKey: ["strategy-lead-target", strategyId],
    queryFn: () => getLeadTarget(strategyId),
    staleTime: 5 * 60 * 1000,
  });

  const setTargetMutation = useMutation({
    mutationFn: (target: number) => setLeadTarget(strategyId, target),
    onSuccess: () => {
      toast.success("Monthly target set");
      queryClient.invalidateQueries({ queryKey: ["strategy-lead-target", strategyId] });
      setEditing(false);
    },
    onError: (err: unknown) => {
      let message = "Failed to set target";
      if (err instanceof Error) {
        if (err.message.includes("above_plan")) {
          message = `Target exceeds plan limit of ${MAX_LEADS} leads`;
        } else {
          message = err.message;
        }
      }
      toast.error(message);
    },
  });

  const clearTargetMutation = useMutation({
    mutationFn: () => clearLeadTarget(strategyId),
    onSuccess: () => {
      toast.success("Monthly target cleared");
      queryClient.invalidateQueries({ queryKey: ["strategy-lead-target", strategyId] });
      setEditing(false);
    },
    onError: (err: unknown) => {
      const message = err instanceof Error ? err.message : "Failed to clear target";
      toast.error(message);
    },
  });

  const handleStartEdit = () => {
    setLocalTarget(data?.monthly_lead_target || null);
    setEditing(true);
  };

  const handleSave = () => {
    if (localTarget !== null && localTarget > 0) {
      setTargetMutation.mutate(localTarget);
    }
  };

  const handleClear = () => {
    clearTargetMutation.mutate();
  };

  const handleCancel = () => {
    setEditing(false);
    setLocalTarget(null);
  };

  const isPending = setTargetMutation.isPending || clearTargetMutation.isPending;

  if (error) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="text-sm">Monthly Lead Target</CardTitle>
        </CardHeader>
        <CardContent className="text-sm text-destructive">
          Could not load target. Try again.
        </CardContent>
      </Card>
    );
  }

  if (isLoading) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="text-sm">Monthly Lead Target</CardTitle>
        </CardHeader>
        <CardContent className="text-sm text-muted-foreground">
          Loading...
        </CardContent>
      </Card>
    );
  }

  const target = data?.monthly_lead_target ?? null;
  const isReady = typeof target === "number" && target > 0;

  if (!editing) {
    return (
      <Card>
        <CardHeader className="flex-row items-center justify-between">
          <CardTitle className="text-sm">Monthly Lead Target</CardTitle>
          <Button
            size="sm"
            variant="outline"
            onClick={handleStartEdit}
          >
            {target ? "Change" : "Set"}
          </Button>
        </CardHeader>
        <CardContent className="space-y-2 text-sm">
          {target ? (
            <>
              <p className="font-medium">{target.toLocaleString()} leads/month</p>
              <p className="text-xs text-muted-foreground">
                Sourcing spread across {data?.days_left_in_month || 30} days.
                {data?.reason && ` Note: ${data.reason}`}
              </p>
            </>
          ) : (
            <p className="text-muted-foreground">
              Set a monthly target to enable automatic lead sourcing
            </p>
          )}
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm">Set Monthly Lead Target</CardTitle>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        <div>
          <label className="block">
            <span className="mb-2 block">
              How many leads per month?
              {localTarget && ` (${localTarget.toLocaleString()})`}
            </span>
            <input
              type="range"
              min="1"
              max={MAX_LEADS}
              value={localTarget || 100}
              onChange={(e) => setLocalTarget(Number(e.target.value))}
              className="w-full"
              disabled={isPending}
            />
            <span className="mt-1 block text-xs text-muted-foreground">
              1 to {MAX_LEADS.toLocaleString()} leads
            </span>
          </label>
        </div>

        <div>
          <label className="block">
            <span className="mb-2 block">Or enter a number:</span>
            <input
              type="number"
              min="1"
              max={MAX_LEADS}
              value={localTarget || ""}
              onChange={(e) => {
                const val = e.target.value ? Number(e.target.value) : null;
                if (val === null || (val > 0 && val <= MAX_LEADS)) {
                  setLocalTarget(val);
                }
              }}
              className="w-full rounded border border-border bg-background px-2 py-1"
              disabled={isPending}
              placeholder="Enter number of leads"
            />
          </label>
        </div>

        {localTarget && (
          <div className="rounded bg-muted p-2 text-xs">
            <p>
              Vectorae will find <strong>{localTarget.toLocaleString()}</strong> leads
              {" "}
              this month using your search criteria, spread across the remaining days.
            </p>
          </div>
        )}

        <div className="flex gap-2">
          <Button
            size="sm"
            onClick={handleSave}
            disabled={!localTarget || localTarget <= 0 || isPending}
          >
            {isPending ? "Saving..." : "Set Target"}
          </Button>
          {typeof target === "number" && (
            <Button
              size="sm"
              variant="destructive"
              onClick={handleClear}
              disabled={isPending}
            >
              Clear
            </Button>
          )}
          <Button
            size="sm"
            variant="outline"
            onClick={handleCancel}
            disabled={isPending}
          >
            Cancel
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
