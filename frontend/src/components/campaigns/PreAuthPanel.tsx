"use client";

/** Monthly send-approval pre-authorization (Option C) — pre-approve automatic
 *  email sending for up to 30 days, so the daily approval above
 *  (SendApprovalPage) does not need a click every single day. The backend
 *  (app/services/send_approval_pre_auth.py) already runs this end to end: a
 *  07:30 UTC beat task approves email sending for every active pre-auth; this
 *  panel is the missing UI for it.
 *
 *  LinkedIn is NEVER pre-authorized — the server's own beat task never passes
 *  the LinkedIn risk acknowledgement, so only email is offered here.
 *
 *  Gated by the `send_approval_pre_auth_enabled` system setting, default OFF
 *  until an admin updates the Terms of Service / Privacy Policy. A 422 here
 *  is that gate, not a bug — shown as the server's own sentence rather than
 *  a generic error, same pattern as LeadRecoveryCard's error helper. */

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "@/lib/api/client";
import { cancelPreAuth, createPreAuth, getPreAuth } from "@/lib/api/sendApproval";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useToast } from "@/components/ui/toast";

function preAuthErrorMessage(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.detail : fallback;
}

export function PreAuthPanel() {
  const toast = useToast();
  const qc = useQueryClient();
  const [days, setDays] = useState("30");

  const query = useQuery({ queryKey: ["send-approval-pre-auth"], queryFn: getPreAuth });

  const create = useMutation({
    mutationFn: (n: number) => createPreAuth(n),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["send-approval-pre-auth"] });
      toast("Email sending pre-authorized.", "success");
    },
    onError: (err) => toast(preAuthErrorMessage(err, "Could not pre-authorize."), "error"),
  });
  const cancel = useMutation({
    mutationFn: cancelPreAuth,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["send-approval-pre-auth"] });
      toast("Pre-authorization cancelled.", "success");
    },
    onError: (err) => toast(preAuthErrorMessage(err, "Could not cancel."), "error"),
  });

  const parsed = Number(days);
  const daysValid = days.trim() !== "" && Number.isFinite(parsed) && parsed >= 1 && parsed <= 30;
  const busy = create.isPending || cancel.isPending;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Pre-authorize automatic sending
          {query.data?.active && <Badge tone="success">active</Badge>}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <p className="text-muted-foreground">
          Approve automatic EMAIL sending for up to 30 days at once, instead of approving
          every day above. LinkedIn is never pre-authorized — it always needs your own
          daily acknowledgement.
        </p>

        {query.isLoading && <p>Loading…</p>}
        {query.error && (
          <p role="alert" className="text-destructive">
            {preAuthErrorMessage(query.error, "Could not load pre-authorization state.")}
          </p>
        )}

        {query.data?.active ? (
          <div className="space-y-2">
            <p>
              Automatic email sending is approved until{" "}
              {new Date(query.data.authorized_until!).toLocaleString()}.
            </p>
            <Button variant="outline" disabled={busy} onClick={() => cancel.mutate()}>
              {cancel.isPending ? "Cancelling…" : "Cancel pre-authorization"}
            </Button>
          </div>
        ) : (
          query.data && (
            <div className="flex flex-wrap items-end gap-2">
              <label className="flex flex-col gap-1 text-xs text-muted-foreground">
                Days (1–30)
                <Input
                  type="number"
                  min={1}
                  max={30}
                  value={days}
                  onChange={(e) => setDays(e.target.value)}
                  className="w-20"
                  aria-label="Number of days to pre-authorize"
                />
              </label>
              <Button
                disabled={!daysValid || busy}
                onClick={() => create.mutate(Math.floor(parsed))}
              >
                {create.isPending ? "Saving…" : "Pre-authorize"}
              </Button>
            </div>
          )
        )}
      </CardContent>
    </Card>
  );
}
