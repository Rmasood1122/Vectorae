"use client";

/** "Manually verify imported leads": a person declares THEIR OWN bulk-imported
 *  leads VERIFIED in one action (docs/features/bulk-import-manual-verify.md,
 *  "Bulk action"). Two steps, never one:
 *    1. the first press is a PREVIEW: how many leads would move, by status,
 *       and how many have no clean verifier verdict;
 *    2. a separate confirmation with a required reason applies it, and sends
 *       the exact count the person was shown, so a count that changed in the
 *       meantime is refused rather than applied.
 *  Sourced and dataset leads are never affected; every sentence about the
 *  count is the server's own. */

import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { BadgeCheck } from "lucide-react";

import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api/client";
import {
  type BulkVerifyPreview,
  verifyImportedLeads,
} from "@/lib/api/leads";

function errorText(err: unknown): string {
  if (!(err instanceof ApiError)) {
    return "Could not reach the server. Check your connection and try again.";
  }
  if (err.status === 404) return "This strategy no longer exists.";
  if (err.status === 409 || err.status === 422) {
    return err.detail || "Nothing was verified.";
  }
  return err.detail || "Could not verify the imported leads.";
}

export function VerifyImportedLeads({ strategyId }: { strategyId: string }) {
  const qc = useQueryClient();
  const [preview, setPreview] = useState<BulkVerifyPreview | null>(null);
  const [reason, setReason] = useState("");

  const check = useMutation({
    mutationFn: () => verifyImportedLeads(strategyId, { dry_run: true }),
    onSuccess: (report) => {
      setReason("");
      setPreview(report as BulkVerifyPreview);
    },
    onError: (err) => toast.error(errorText(err)),
  });

  const apply = useMutation({
    mutationFn: (count: number) =>
      verifyImportedLeads(strategyId, {
        dry_run: false, reason: reason.trim(), expected_count: count,
      }),
    onSuccess: (res) => {
      const done = res as { verified: number };
      toast.success(`Verified ${done.verified} imported lead${done.verified === 1 ? "" : "s"}.`);
      setPreview(null);
      setReason("");
      void qc.invalidateQueries({ queryKey: ["leads", strategyId] });
      void qc.invalidateQueries({ queryKey: ["strategy", strategyId] });
    },
    onError: (err) => toast.error(errorText(err)),
  });

  const busy = check.isPending || apply.isPending;
  const count = preview?.eligible ?? 0;

  return (
    <div data-testid="verify-imported-leads" className="contents">
      {!preview && (
        <Button variant="outline" size="sm" className="gap-1" disabled={busy}
                onClick={() => check.mutate()}>
          <BadgeCheck size={14} aria-hidden="true" />
          {check.isPending ? "Checking..." : "Manually verify imported leads"}
        </Button>
      )}

      {preview && count === 0 && (
        <div className="basis-full space-y-2">
          <p role="status" className="text-muted-foreground">
            No imported leads are waiting. Only leads you uploaded yourself, still
            before verification, can be declared verified here.
          </p>
          <Button variant="ghost" size="sm" onClick={() => setPreview(null)}>Close</Button>
        </div>
      )}

      {preview && count > 0 && (
        <div className="basis-full space-y-2 rounded border border-border bg-muted/40 p-2 text-sm">
          <p className="font-medium text-foreground">
            This declares {count} imported lead{count === 1 ? "" : "s"} verified.
            Each one can then be contacted. It is your declaration, not a
            deliverability check.
          </p>
          {preview.without_clean_verdict > 0 && (
            <p role="note" className="font-medium text-foreground">
              {preview.without_clean_verdict} of them have no clean verifier result
              (catch-all, invalid, unknown or not checked). Confirm only if you
              know those addresses.
            </p>
          )}
          <label className="block text-xs text-muted-foreground" htmlFor="verify-imported-reason">
            Why are you verifying them? (required, kept in the audit log)
          </label>
          <textarea
            id="verify-imported-reason"
            className="w-full rounded border border-border bg-background p-1 text-sm"
            rows={2}
            value={reason}
            disabled={busy}
            onChange={(e) => setReason(e.target.value)}
          />
          <div className="flex flex-wrap gap-2">
            <Button size="sm" disabled={busy || reason.trim() === ""}
                    onClick={() => apply.mutate(count)}>
              {apply.isPending ? "Verifying..." : `Verify ${count}`}
            </Button>
            <Button variant="ghost" size="sm" disabled={busy}
                    onClick={() => { setPreview(null); setReason(""); }}>
              Cancel
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
