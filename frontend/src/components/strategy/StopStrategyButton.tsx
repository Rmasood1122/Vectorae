"use client";

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { OctagonX, Pause, Play } from "lucide-react";
import { ApiError } from "@/lib/api/client";
import { pauseCampaign, resumeCampaign, stopCampaign } from "@/lib/api/campaigns";
import { useCampaign } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";

/** Mirrors campaign_control.STOPPED in app/services/campaign_control.py. */
const STOPPED = "stopped";

/** Temporary stop (pause / resume) and permanent stop for a strategy's
 *  outreach. A permanent stop asks for confirmation; the server refuses any
 *  later resume. Leads and history are kept either way. */
export function StopStrategyButton({ strategyId }: { strategyId: string }) {
  const queryClient = useQueryClient();
  const { data: campaign } = useCampaign(strategyId);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const state = campaign?.campaign_state;
  const stopped = state === STOPPED;
  const paused = !!state && state !== "active" && !stopped;

  async function run(action: () => Promise<unknown>, fallback: string) {
    setBusy(true);
    setError(null);
    try {
      await action();
      queryClient.invalidateQueries({ queryKey: ["campaign", strategyId] });
      queryClient.invalidateQueries({ queryKey: ["strategy", strategyId] });
    } catch (err) {
      setError(err instanceof ApiError && err.detail ? err.detail : fallback);
    } finally {
      setBusy(false);
    }
  }

  function onStop() {
    if (!window.confirm(
      "Permanently stop this strategy? No more messages will be sent and it " +
      "cannot be resumed. Leads and history are kept.")) return;
    run(() => stopCampaign(strategyId), "Could not stop the strategy.");
  }

  return (
    <span className="flex items-center gap-2">
      {!stopped && (paused ? (
        <Button variant="outline" size="sm" className="gap-1" disabled={busy}
                onClick={() => run(() => resumeCampaign(strategyId),
                                   "Could not resume the strategy.")}>
          <Play size={14} aria-hidden="true" />
          Resume
        </Button>
      ) : (
        <Button variant="outline" size="sm" className="gap-1" disabled={busy || !campaign}
                onClick={() => run(() => pauseCampaign(strategyId),
                                   "Could not pause the strategy.")}>
          <Pause size={14} aria-hidden="true" />
          Stop temporarily
        </Button>
      ))}
      <Button variant="outline" size="sm" className="gap-1 text-destructive"
              disabled={busy || stopped} onClick={onStop}>
        <OctagonX size={14} aria-hidden="true" />
        {stopped ? "Stopped permanently" : "Stop permanently"}
      </Button>
      {error && <span role="alert" className="text-xs text-destructive">{error}</span>}
    </span>
  );
}
