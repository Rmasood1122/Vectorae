"use client";

/** One finding's "Apply this fix" action (PR4 of 4,
 *  docs/features/pipeline-health-checks.md): a dry-run preview first, then a
 *  SEPARATE explicit confirmation to apply it -- never a single click that
 *  both previews and applies, mirroring POST /doctor/fix/{finding_code}'s own
 *  `dry_run` default of true. For a pointer-only finding (smtp_pool_exhausted)
 *  there is nothing to apply, ever: the first call's result IS the report, so
 *  only the preview step exists. */

import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api/client";
import {
  fixKindFor,
  runDoctorFix,
  type DoctorFinding,
  type DoctorFixResult,
} from "@/lib/api/doctor";

function errorText(err: unknown): string | null {
  if (!err) return null;
  // A 422 finding_has_no_fix / strategy_id_required or a 404
  // unknown_finding_code all carry a user-safe `message` via ApiError.detail
  // (app/core/errors.py's shape); anything else gets a generic sentence
  // rather than a raw error dump.
  return err instanceof ApiError ? err.detail : "Something went wrong. Try again shortly.";
}

const SUMMARY_SKIP = new Set([
  "finding_code",
  "applied",
  "dry_run",
  "note",
  "only_unscored",
  "reactivate_route",
  "reactivate_body",
  "deactivated",
  "active_but_capped",
]);

/** Short, readable phrases built from a fix result's own counters -- works
 *  for every mutating finding's shape (`recovered`, `resumed`, `scored`,
 *  `would_score`, `eligible`, `stranded`, ...) without hardcoding each one's
 *  field names. */
function summarize(result: DoctorFixResult): string {
  const parts = Object.entries(result)
    .filter(([key, value]) => !SUMMARY_SKIP.has(key)
      && (typeof value === "number" || typeof value === "string"))
    .map(([key, value]) => `${key.replace(/_/g, " ")}: ${value}`);
  return parts.length > 0 ? parts.join(", ") : "nothing to do right now.";
}

interface Mailbox {
  id: string;
  email_address: string;
  sends_today?: number;
  daily_cap?: number;
}

function mailboxes(value: unknown): Mailbox[] {
  return Array.isArray(value) ? (value as Mailbox[]) : [];
}

export function DoctorFixAction({ finding }: { finding: DoctorFinding }) {
  const qc = useQueryClient();
  const kind = fixKindFor(finding.code);
  const [result, setResult] = useState<DoctorFixResult | null>(null);

  const preview = useMutation({
    mutationFn: () => runDoctorFix(finding.code, {
      strategy_id: finding.strategy_id, dry_run: true,
    }),
    onSuccess: setResult,
  });
  const apply = useMutation({
    mutationFn: () => runDoctorFix(finding.code, {
      strategy_id: finding.strategy_id, dry_run: false,
    }),
    onSuccess: (applied) => {
      setResult(applied);
      // The finding this fixed may now be gone (or its count changed) --
      // refetch rather than assume.
      void qc.invalidateQueries({ queryKey: ["doctor"] });
    },
  });

  if (kind === null) return null;

  const error = errorText(preview.error ?? apply.error);
  const busy = preview.isPending || apply.isPending;

  return (
    <div
      className="mt-2 space-y-1.5 rounded border border-dashed border-primary/40 bg-primary/5 p-2"
      data-testid={`fix-action-${finding.code}`}
    >
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}

      {!result && (
        <Button
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() => preview.mutate()}
        >
          {preview.isPending
            ? "Checking…"
            : kind === "pointer" ? "Check mailbox pool" : "Preview this fix"}
        </Button>
      )}

      {result && kind === "pointer" && (
        <div className="space-y-1 text-xs">
          <p className="text-muted-foreground">{String(result.note ?? "")}</p>
          {mailboxes(result.deactivated).length > 0 && (
            <p>
              Deactivated: {mailboxes(result.deactivated).map((a) => a.email_address).join(", ")}
            </p>
          )}
          {mailboxes(result.active_but_capped).length > 0 && (
            <p>
              At today’s cap: {mailboxes(result.active_but_capped)
                .map((a) => `${a.email_address} (${a.sends_today}/${a.daily_cap})`).join(", ")}
            </p>
          )}
        </div>
      )}

      {result && kind === "mutating" && !result.applied && (
        <div className="space-y-1.5 text-xs">
          <p className="text-muted-foreground">Preview: {summarize(result)}</p>
          <div className="flex gap-2">
            <Button size="sm" disabled={busy} onClick={() => apply.mutate()}>
              {apply.isPending ? "Applying…" : "Apply this fix"}
            </Button>
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => setResult(null)}>
              Cancel
            </Button>
          </div>
        </div>
      )}

      {result && kind === "mutating" && result.applied && (
        <p role="status" className="text-xs text-muted-foreground">
          Applied: {summarize(result)}
        </p>
      )}
    </div>
  );
}
