"use client";

/** Profile → Plan: the plan, how it is billed, what happens next, and the
 *  online CANCEL PLAN button (docs/features/annual-billing.md, "Online
 *  cancel"). Cancelling calls POST /billing/cancel: a live monthly or annual
 *  plan stops renewing and stays until the end of the paid period; a PAST-DUE
 *  one ends now and its unpaid invoice is voided; pay per meeting (and stub
 *  mode) ends now. The confirm step says which (cancelConsequence). One button, one confirm step — as easy
 *  as signing up. The confirm step also offers an OPTIONAL "why are you
 *  leaving?" (Admin > Sales, docs/features/sales-ledger.md). It is never
 *  required: auto-renewal / click-to-cancel rules forbid extra steps. */

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "@/lib/api/client";
import { billingApi } from "@/lib/api/billing";
import { canCancel, cancelConsequence, subscriptionSummary } from "@/lib/pricing";
import { canUpgrade, planLabel } from "@/lib/profile";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { BillingPortalButton } from "@/components/billing/BillingPortalButton";

export const CANCEL_REASONS: [string, string][] = [
  ["too_expensive", "Too expensive"],
  ["not_enough_meetings", "Not enough meetings booked"],
  ["missing_features", "Missing a feature I need"],
  ["switched_tool", "Switched to another tool"],
  ["not_needed_now", "Don't need it right now"],
  ["technical_issues", "Technical problems"],
  ["too_complex", "Too hard to use"],
  ["customer_service", "Support didn't help"],
  ["other", "Other"],
];

export function PlanCard({ plan }: { plan: string }) {
  const router = useRouter();
  const qc = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [reason, setReason] = useState("");
  const [comment, setComment] = useState("");
  const overview = useQuery({ queryKey: ["billing", "overview"], queryFn: billingApi.overview,
                              retry: false });
  const sub = overview.data?.subscription ?? null;
  const summary = subscriptionSummary(sub, overview.data?.usage?.currency ?? "usd");
  const daysLeft = overview.data?.days_left ?? null;

  const cancel = useMutation({
    mutationFn: () => billingApi.cancel({
      reason: reason || undefined, comment: comment.trim() || undefined,
    }),
    onSuccess: () => {
      setConfirming(false);
      setMessage({ ok: true, text: "Your plan is cancelled. It will not renew." });
      void qc.invalidateQueries({ queryKey: ["billing", "overview"] });
      void qc.invalidateQueries({ queryKey: ["me"] });
    },
    onError: (err) => setMessage({
      ok: false, text: err instanceof ApiError ? err.detail : "Could not cancel. Try again.",
    }),
  });

  return (
    <Card>
      <CardHeader><CardTitle>Plan</CardTitle></CardHeader>
      <CardContent className="space-y-3 text-sm">
        <p>You are on the <strong>{planLabel(plan)}</strong> plan.</p>
        {summary && <p className="text-muted-foreground" data-testid="plan-summary">{summary}</p>}
        {daysLeft !== null && daysLeft !== undefined && (
          <p className="text-muted-foreground text-xs">
            {daysLeft > 0
              ? `${daysLeft} day${daysLeft === 1 ? "" : "s"} remaining on your plan`
              : "Your plan period has ended — please renew."}
          </p>
        )}
        {sub?.needs_support && (
          <p role="status" className="rounded-lg border border-border p-2">
            A second plan was started while your annual plan was already paid. Both are kept
            and the new one will not renew; our team will contact you about a refund or a
            change. Nothing is lost.
          </p>
        )}
        <div className="flex flex-wrap gap-2">
          {canUpgrade(plan)
            ? <Button onClick={() => router.push("/pricing")}>Upgrade plan</Button>
            : <p className="text-muted-foreground">This is the highest plan.</p>}
          {canCancel(sub) && !confirming && (
            <Button variant="outline" onClick={() => { setMessage(null); setConfirming(true); }}>
              Cancel plan
            </Button>
          )}
          <BillingPortalButton />
        </div>
        {confirming && sub && (
          <div role="alertdialog" aria-label="Confirm cancellation"
               className="space-y-2 rounded-lg border border-border p-3">
            <p>{cancelConsequence(sub)}</p>
            <div className="space-y-1">
              <label htmlFor="cancel-reason" className="block text-muted-foreground">
                Why are you leaving? (optional)
              </label>
              <select id="cancel-reason" value={reason}
                      onChange={(e) => setReason(e.target.value)}
                      className="w-full rounded border border-border bg-card px-2 py-1">
                <option value="">Prefer not to say</option>
                {CANCEL_REASONS.map(([value, label]) => (
                  <option key={value} value={value}>{label}</option>
                ))}
              </select>
              {reason && (
                <textarea id="cancel-comment" aria-label="Anything else? (optional)"
                          placeholder="Anything else? (optional)" value={comment} maxLength={2000}
                          onChange={(e) => setComment(e.target.value)}
                          className="w-full rounded border border-border bg-card px-2 py-1" rows={2} />
              )}
            </div>
            <div className="flex flex-wrap gap-2">
              <Button variant="destructive" disabled={cancel.isPending}
                      onClick={() => cancel.mutate()}>
                Yes, cancel my plan
              </Button>
              <Button variant="ghost" onClick={() => setConfirming(false)}>Keep my plan</Button>
            </div>
          </div>
        )}
        {message && (
          <p role={message.ok ? "status" : "alert"}
             className={message.ok ? "" : "text-red-600"}>{message.text}</p>
        )}
      </CardContent>
    </Card>
  );
}
