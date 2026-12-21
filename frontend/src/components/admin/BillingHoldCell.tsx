"use client";
/** Admin > Users, the Billing column (docs/features/billing-hold.md).
 *
 *  A billing hold stops an account being CHARGED while it keeps working. It is
 *  not the Suspend button in the last column, which blocks sign-in -- the two
 *  are deliberately separate, and this cell says so rather than leaving an
 *  operator to guess.
 *
 *  The one thing this cell must never hide: `still_charging`. When Stripe
 *  refused the pause the hold exists, access is already free, and the card is
 *  STILL being debited. That is shown as a destructive warning carrying the
 *  server's own reason, because an operator who reads "held" and walks away
 *  believes the money stopped when it did not.
 */
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/dialog";
import { NativeSelect } from "@/components/ui/native-select";
import type { BillingHoldSummary } from "@/lib/api/admin";

export const DEFAULT_HOLD_DAYS = 30;

export type PlaceArgs = {
  reason: string;
  days: number;
  on_expiry: "notify" | "suspend";
};

export function BillingHoldCell({
  hold,
  busy,
  onPlace,
  onRelease,
}: {
  hold: BillingHoldSummary | null | undefined;
  busy: boolean;
  onPlace: (args: PlaceArgs) => void;
  onRelease: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [days, setDays] = useState(String(DEFAULT_HOLD_DAYS));
  const [onExpiry, setOnExpiry] = useState<"notify" | "suspend">("notify");

  const dayCount = Number(days);
  // Mirrors the server's own bounds, so the obvious mistakes are caught before
  // a round trip. The server validates again; this is not the guard.
  const daysValid = Number.isInteger(dayCount) && dayCount >= 1 && dayCount <= 365;
  const canSubmit = reason.trim().length > 0 && daysValid && !busy;

  const submit = () => {
    if (!canSubmit) return;
    onPlace({ reason: reason.trim(), days: dayCount, on_expiry: onExpiry });
    setOpen(false);
    setReason("");
    setDays(String(DEFAULT_HOLD_DAYS));
    setOnExpiry("notify");
  };

  if (!hold) {
    return (
      <div className="text-sm">
        <Badge variant="secondary">Charging</Badge>
        <div className="mt-1">
          <Button size="sm" variant="outline" disabled={busy} onClick={() => setOpen(true)}>
            Stop payment
          </Button>
        </div>
        <PlaceDialog
          open={open}
          onClose={() => setOpen(false)}
          reason={reason}
          setReason={setReason}
          days={days}
          setDays={setDays}
          daysValid={daysValid}
          onExpiry={onExpiry}
          setOnExpiry={setOnExpiry}
          canSubmit={canSubmit}
          submit={submit}
        />
      </div>
    );
  }

  const until = new Date(hold.access_until);
  return (
    <div className="max-w-xs text-sm">
      <Badge variant={hold.expired ? "outline" : "secondary"}>
        {hold.expired ? "Hold expired" : "Payment stopped"}
      </Badge>

      <div className="mt-1 text-xs text-muted-foreground">
        {hold.charging_stopped
          ? `Works unpaid until ${until.toLocaleDateString()}`
          : `Window ended ${until.toLocaleDateString()}`}
      </div>
      <div className="text-xs text-muted-foreground">{hold.reason}</div>
      {hold.on_expiry === "suspend" && (
        <div className="text-xs text-muted-foreground">
          Set to suspend the account when the window ends.
        </div>
      )}

      {hold.still_charging && (
        <p role="alert" className="mt-1 text-xs font-medium text-destructive">
          Stripe did not accept the pause, so this card is still being charged.
          {hold.stripe_error ? ` ${hold.stripe_error}` : ""}
        </p>
      )}

      <div className="mt-1">
        <Button size="sm" variant="outline" disabled={busy} onClick={onRelease}>
          Resume payment
        </Button>
      </div>
    </div>
  );
}

function PlaceDialog({
  open, onClose, reason, setReason, days, setDays, daysValid,
  onExpiry, setOnExpiry, canSubmit, submit,
}: {
  open: boolean;
  onClose: () => void;
  reason: string;
  setReason: (v: string) => void;
  days: string;
  setDays: (v: string) => void;
  daysValid: boolean;
  onExpiry: "notify" | "suspend";
  setOnExpiry: (v: "notify" | "suspend") => void;
  canSubmit: boolean;
  submit: () => void;
}) {
  return (
    <Modal open={open} onClose={onClose} title="Stop payment for this account">
      <div className="space-y-3">
        <p className="text-sm text-muted-foreground">
          The account keeps working and keeps its plan — only the charging stops.
          This is not a suspension; the customer can still sign in and use
          everything. Any pay-per-meeting charge is deferred, not cancelled, and
          is charged when you resume payment.
        </p>

        <div>
          <label htmlFor="hold-reason" className="text-sm font-medium">
            Reason
          </label>
          <Input
            id="hold-reason"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="Why charging is being stopped"
            maxLength={500}
          />
          <p className="mt-1 text-xs text-muted-foreground">
            Kept as the record of why the money stopped.
          </p>
        </div>

        <div>
          <label htmlFor="hold-days" className="text-sm font-medium">
            Days the account keeps working
          </label>
          <Input
            id="hold-days"
            type="number"
            min={1}
            max={365}
            value={days}
            onChange={(e) => setDays(e.target.value)}
            aria-invalid={!daysValid}
          />
          {!daysValid && (
            <p role="alert" className="mt-1 text-xs text-destructive">
              Enter a whole number of days between 1 and 365.
            </p>
          )}
        </div>

        <div>
          <label htmlFor="hold-expiry" className="text-sm font-medium">
            When the window ends
          </label>
          <NativeSelect
            id="hold-expiry"
            value={onExpiry}
            onChange={(e) => setOnExpiry(e.target.value as "notify" | "suspend")}
          >
            <option value="notify">Leave the account alone and record it</option>
            <option value="suspend">Suspend the account</option>
          </NativeSelect>
          <p className="mt-1 text-xs text-muted-foreground">
            Suspending blocks sign-in. Charging does not restart by itself
            either way — you resume it here.
          </p>
        </div>

        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button disabled={!canSubmit} onClick={submit}>Stop payment</Button>
        </div>
      </div>
    </Modal>
  );
}
