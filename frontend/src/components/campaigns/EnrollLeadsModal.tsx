"use client";

import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { listLeads } from "@/lib/api/leads";
import { getLaunchLawfulBasis } from "@/lib/api/outreach";
import { useEnrollSequence } from "@/lib/api/hooks";
import type { SequenceOut } from "@/lib/api/types";
import { ApiError } from "@/lib/api/client";
import { useToast } from "@/components/ui/toast";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input, Label } from "@/components/ui/input";

function errorText(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.detail : fallback;
}

/** Pick specific leads and enroll them into a sequence — the "Activate" and
 *  "Enroll Leads" buttons on the campaigns page both open this.
 *
 *  Only VERIFIED leads are offered: enroll_leads only accepts that status
 *  (sequence_engine.ENROLLABLE_STATUSES), and the server re-scopes every id
 *  to this sequence's own strategy before enrolling, so picking another
 *  strategy's lead here would be a no-op there, not a leak (R-C4).
 *
 *  Leaving every checkbox unticked enrolls every verified lead (the
 *  server's default), same as the strategy page's "Launch" button — so this
 *  doubles as the plain "Activate" action. */
export function EnrollLeadsModal({
  strategyId,
  sequence,
  onClose,
}: {
  strategyId: string;
  sequence: SequenceOut;
  onClose: () => void;
}) {
  const toast = useToast();
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [confirmed, setConfirmed] = useState(false);
  const [durationDays, setDurationDays] = useState("");

  const lawfulBasis = useQuery({
    queryKey: ["launch-lawful-basis"],
    queryFn: getLaunchLawfulBasis,
    staleTime: Infinity,
  });
  const leadsQuery = useQuery({
    queryKey: ["strategy-leads", strategyId, "verified"],
    queryFn: () => listLeads(strategyId, { status: "verified" }),
  });
  const leads = leadsQuery.data?.items ?? [];

  const enroll = useEnrollSequence(strategyId);

  const parsedDays = useMemo(() => {
    const n = Number(durationDays);
    return durationDays.trim() && Number.isFinite(n) && n >= 1 && n <= 365
      ? Math.floor(n) : undefined;
  }, [durationDays]);
  const durationInvalid = durationDays.trim() !== "" && parsedDays === undefined;

  function toggle(id: string, on: boolean) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  function submit() {
    enroll.mutate(
      {
        sequenceId: sequence.id,
        confirmedVersion: lawfulBasis.data?.version ?? "",
        leadIds: selected.size ? Array.from(selected) : undefined,
        campaignDurationDays: sequence.campaign_ends_at ? undefined : parsedDays,
      },
      {
        onSuccess: (r) => {
          toast(
            r.status === "pending_approval"
              ? "Sent to a manager for approval."
              : `Enrolled ${r.enrolled ?? 0} lead(s).${r.warning ? " Warning: " + r.warning : ""}`,
            "success",
          );
          onClose();
        },
        onError: (err) => toast(errorText(err, "Could not enroll leads."), "error"),
      },
    );
  }

  const canSubmit = confirmed && !!lawfulBasis.data && !durationInvalid && !enroll.isPending;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
      <Card className="w-full max-w-xl max-h-[90vh] overflow-y-auto">
        <CardHeader>
          <CardTitle>Enroll leads — {sequence.name}</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4 text-sm">
          <p className="text-muted-foreground">
            Pick which verified leads to enroll, or leave all unchecked to enroll every
            verified lead in this strategy.
          </p>

          {leadsQuery.isLoading && <p>Loading leads…</p>}
          {leadsQuery.error && (
            <p role="alert" className="text-destructive">
              {errorText(leadsQuery.error, "Could not load leads.")}
            </p>
          )}
          {!leadsQuery.isLoading && leads.length === 0 && (
            <p className="text-muted-foreground">No verified leads yet in this strategy.</p>
          )}
          {leads.length > 0 && (
            <div className="max-h-56 space-y-1 overflow-y-auto rounded border border-border p-2">
              {leads.map((lead) => (
                <label key={lead.id} className="flex items-center gap-2 py-0.5">
                  <Checkbox
                    checked={selected.has(lead.id)}
                    onCheckedChange={(on) => toggle(lead.id, on)}
                    aria-label={`Enroll ${lead.full_name ?? lead.email ?? lead.id}`}
                  />
                  <span className="truncate">
                    {lead.full_name ?? lead.email ?? lead.id}
                    {lead.company ? ` — ${lead.company}` : ""}
                  </span>
                </label>
              ))}
            </div>
          )}
          <p className="text-xs text-muted-foreground">
            {selected.size > 0 ? `${selected.size} selected` : "All verified leads (none selected)"}
          </p>

          {!sequence.campaign_ends_at && (
            <div>
              <Label htmlFor="duration-days">
                Run this campaign for (days, optional — leave blank for no limit)
              </Label>
              <Input
                id="duration-days"
                type="number"
                min={1}
                max={365}
                value={durationDays}
                onChange={(e) => setDurationDays(e.target.value)}
                placeholder="e.g. 30"
                className="w-28"
              />
              {durationInvalid && (
                <p role="alert" className="text-xs text-destructive">
                  Must be between 1 and 365 days.
                </p>
              )}
            </div>
          )}
          {sequence.campaign_ends_at && (
            <p className="text-xs text-muted-foreground">
              This campaign already runs until{" "}
              {new Date(sequence.campaign_ends_at).toLocaleDateString()}.
            </p>
          )}

          <label className="flex items-start gap-2">
            <Checkbox checked={confirmed} onCheckedChange={setConfirmed}
                      aria-label="Confirm I may lawfully contact these people" />
            <span>{lawfulBasis.data?.text ?? "Loading the confirmation text…"}</span>
          </label>

          <div className="flex justify-end gap-2 pt-2">
            <Button variant="outline" onClick={onClose} disabled={enroll.isPending}>
              Cancel
            </Button>
            <Button onClick={submit} disabled={!canSubmit}>
              {enroll.isPending ? "Enrolling…" : "Enroll"}
            </Button>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
