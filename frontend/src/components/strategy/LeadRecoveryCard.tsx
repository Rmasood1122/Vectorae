"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Gauge, RefreshCw } from "lucide-react";
import { listLeads, resumeLeadVerification } from "@/lib/api/leads";
import { rescoreStrategyFpta } from "@/lib/api/fpta";
import { ApiError } from "@/lib/api/client";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ClearStalledSearch } from "@/components/pipeline/ClearStalledSearch";
import { VerifyImportedLeads } from "@/components/strategy/VerifyImportedLeads";

/** GAP-UI-01. Both recovery routes existed with NO button and no connector
 *  tool, so a pipeline that stalled could not be restarted from the product.
 *  21 leads sat at `email_found`, unscored, for ten days on the live strategy
 *  while the scorer itself was healthy (GAP-LV-12). */

export function recoveryErrorMessage(err: unknown, fallback: string): string {
  if (!(err instanceof ApiError)) {
    return "Could not reach the server. Check your connection and try again.";
  }
  if (err.status === 409) {
    return err.detail || "Nothing is waiting for email verification right now.";
  }
  if (err.status === 429) {
    return err.detail || "Too many requests. Wait a few minutes and try again.";
  }
  if (err.status === 404) return "This strategy no longer exists.";
  return err.detail || fallback;
}

export function LeadRecoveryCard({ strategyId }: { strategyId: string }) {
  const queryClient = useQueryClient();

  // How many leads are parked with an address found but not yet verified.
  const { data: parked } = useQuery({
    queryKey: ["leads", strategyId, "email_found"],
    queryFn: () => listLeads(strategyId, { status: "email_found" }),
    staleTime: 30_000,
  });
  const waiting = parked?.total ?? 0;

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["leads", strategyId] });
    queryClient.invalidateQueries({ queryKey: ["strategy", strategyId] });
  };

  const score = useMutation({
    mutationFn: () => rescoreStrategyFpta(strategyId, true),
    onSuccess: (res) => {
      toast.success(
        res.scored > 0
          ? `Scored ${res.scored} lead${res.scored === 1 ? "" : "s"} that had no score yet.`
          : "Every scorable lead already has a score.");
      invalidate();
    },
    onError: (err) => toast.error(recoveryErrorMessage(err, "Could not score the leads.")),
  });

  const resume = useMutation({
    mutationFn: () => resumeLeadVerification(strategyId),
    onSuccess: (res) => {
      toast.success(
        `Verification restarted for ${res.leads_to_verify} lead${
          res.leads_to_verify === 1 ? "" : "s"}.`);
      invalidate();
    },
    onError: (err) =>
      toast.error(recoveryErrorMessage(err, "Could not resume verification.")),
  });

  const busy = score.isPending || resume.isPending;

  return (
    <section aria-label="Stuck leads">
      <Card>
        <CardHeader className="flex-row items-center justify-between">
          <CardTitle className="text-sm">Stuck leads</CardTitle>
          {waiting > 0 && (
            <span className="text-xs text-muted-foreground">
              {waiting} waiting for verification
            </span>
          )}
        </CardHeader>
        <CardContent className="space-y-3 text-sm">
          <p className="text-muted-foreground">
            If sourcing stopped part-way, leads sit with an address found but
            no score and no verdict. Scoring does <strong>not</strong> wait for
            verification, so you can score them now and verify separately.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              className="gap-1"
              disabled={busy}
              onClick={() => score.mutate()}
            >
              <Gauge size={14} aria-hidden="true" />
              {score.isPending ? "Scoring..." : "Score unscored leads"}
            </Button>
            <Button
              variant="outline"
              size="sm"
              className="gap-1"
              disabled={busy}
              onClick={() => resume.mutate()}
            >
              <RefreshCw size={14} aria-hidden="true" />
              {resume.isPending ? "Restarting..." : "Resume verification"}
            </Button>
            {/* docs/features/bulk-import-manual-verify.md: the owner's own
                bulk-imported leads, declared verified after a preview. */}
            <VerifyImportedLeads strategyId={strategyId} />
          </div>
          {/* A lead search that stopped and never finished blocks every new
              one, and Resume verification only helps when it left leads with
              an address found. This clears the search itself: a preview
              first, then a confirmation (docs/features/stuck-lead-search.md). */}
          <div className="border-t border-border pt-3">
            <p className="text-muted-foreground">
              If Run Pipeline says the lead search stopped and never finished, clear it
              here so a new one can start. No lead is deleted.
            </p>
            <ClearStalledSearch strategyId={strategyId} />
          </div>
          <p className="text-xs text-muted-foreground">
            Both cost money: scoring is one model call per lead, verification is
            one verifier credit per lead. Neither re-pays for work already done —
            only unscored leads are scored and only unverified addresses checked.
          </p>
        </CardContent>
      </Card>
    </section>
  );
}
