"use client";

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { OctagonX } from "lucide-react";
import { ApiError } from "@/lib/api/client";
import { stopCampaign } from "@/lib/api/campaigns";
import { Button } from "@/components/ui/button";

/** Permanently stops a strategy's outreach. Asks for confirmation first;
 *  the server refuses any later resume. Leads and history are kept. */
export function StopStrategyButton({ strategyId }: { strategyId: string }) {
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [stopped, setStopped] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onClick() {
    if (!window.confirm(
      "Permanently stop this strategy? No more messages will be sent and it " +
      "cannot be resumed. Leads and history are kept.")) return;
    setBusy(true);
    setError(null);
    try {
      await stopCampaign(strategyId);
      setStopped(true);
      queryClient.invalidateQueries({ queryKey: ["strategy", strategyId] });
      queryClient.invalidateQueries({ queryKey: ["campaign", strategyId] });
    } catch (err) {
      setError(err instanceof ApiError && err.detail ? err.detail : "Could not stop the strategy.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <span className="flex items-center gap-2">
      <Button variant="outline" size="sm" className="gap-1 text-destructive"
              disabled={busy || stopped} onClick={onClick}>
        <OctagonX size={14} aria-hidden="true" />
        {stopped ? "Stopped" : busy ? "Stopping…" : "Stop permanently"}
      </Button>
      {error && <span role="alert" className="text-xs text-destructive">{error}</span>}
    </span>
  );
}
