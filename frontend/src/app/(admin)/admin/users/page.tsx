"use client";
import { useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { adminApi, type AdminEmailResult, type ColdCallingResult } from "@/lib/api/admin";
import { BillingHoldCell, type PlaceArgs } from "@/components/admin/BillingHoldCell";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import { toast } from "sonner";

/** docs/features/cold-calling-access.md: the one plan an administrator's
 *  grant applies to. Scale has calling by plan; no other plan may have it. */
const COLD_CALLING_GRANT_PLAN = "growth";

type EmailAction = "onboarding" | "verification";
/** The server's own sentence for the last email button pressed on a row. */
type EmailAnswer = { text: string; ok: boolean };

export default function AdminUsersPage() {
  const [search, setSearch] = useState("");
  const [emailAnswers, setEmailAnswers] = useState<Record<string, EmailAnswer>>({});
  const qc = useQueryClient();

  const { data: users = [], isLoading } = useQuery({
    queryKey: ["admin", "users"],
    queryFn: () => adminApi.listUsers(),
  });

  const suspendMutation = useMutation({
    mutationFn: ({ id, suspend }: { id: string; suspend: boolean }) =>
      suspend ? adminApi.suspendUser(id, "Admin action") : adminApi.unsuspendUser(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin", "users"] });
      toast.success("User updated");
    },
    onError: () => toast.error("Action failed"),
  });

  // docs/features/cold-calling-access.md: an entitlement only. The server
  // refuses any plan but Growth and its sentence is shown as the error.
  const callingMutation = useMutation({
    mutationFn: ({ id, allow }: { id: string; allow: boolean }): Promise<ColdCallingResult> =>
      allow ? adminApi.allowColdCalling(id) : adminApi.revokeColdCalling(id),
    onSuccess: (result) => {
      qc.invalidateQueries({ queryKey: ["admin", "users"] });
      toast.success(result.cold_calling_allowed ? "Calling allowed" : "Calling revoked");
    },
    onError: (err: unknown) =>
      toast.error((err instanceof Error && err.message)
        || "The request failed. Nothing was changed."),
  });

  // docs/features/onboarding-email.md: neither button can send a second
  // onboarding email or mail an unverified address; the server refuses and
  // its reason is shown under the buttons.
  const emailMutation = useMutation({
    mutationFn: ({ id, action }: { id: string; action: EmailAction }): Promise<AdminEmailResult> =>
      action === "onboarding"
        ? adminApi.sendOnboardingEmail(id)
        : adminApi.resendVerificationEmail(id),
    onSuccess: (result, { id }) => {
      setEmailAnswers((prev) => ({ ...prev, [id]: { text: result.message, ok: true } }));
      qc.invalidateQueries({ queryKey: ["admin", "users"] });
    },
    onError: (err: unknown, { id }) => {
      const text = (err instanceof Error && err.message) || "The request failed. Nothing was sent.";
      setEmailAnswers((prev) => ({ ...prev, [id]: { text, ok: false } }));
    },
  });

  // docs/features/billing-hold.md: stops the CHARGING, never the account.
  // A 409 (already held) or 404 (not held) arrives as the server's sentence.
  const holdMutation = useMutation({
    mutationFn: ({ id, args }: { id: string; args: PlaceArgs | null }) =>
      args ? adminApi.placeBillingHold(id, args) : adminApi.releaseBillingHold(id),
    onSuccess: (result: any) => {
      qc.invalidateQueries({ queryKey: ["admin", "users"] });
      if (result?.still_charging) {
        // Never a success toast here: the card is still being debited.
        toast.error(
          "Hold placed, but Stripe did not accept the pause - this card is "
          + "still being charged.");
      } else if (result?.still_paused) {
        toast.error(
          "Hold released, but Stripe did not resume collection - this account "
          + "is not being charged yet.");
      } else {
        toast.success(result?.status === "released"
          ? "Payment resumed" : "Payment stopped; the account keeps working");
      }
    },
    onError: (err: unknown) =>
      toast.error((err instanceof Error && err.message)
        || "The request failed. Nothing was changed."),
  });

  const filtered = users.filter((u: any) =>
    !search || u.email.toLowerCase().includes(search.toLowerCase())
  );

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-bold">Users</h1>
        <Input
          placeholder="Filter by email…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="w-64"
        />
      </div>

      {isLoading ? (
        <div className="text-muted-foreground">Loading…</div>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Email</TableHead>
              <TableHead>Status</TableHead>
              <TableHead>Email verified</TableHead>
              <TableHead>Onboarding email</TableHead>
              <TableHead>Calling</TableHead>
              <TableHead>Billing</TableHead>
              <TableHead className="text-right">Strategies</TableHead>
              <TableHead className="text-right">Active Campaigns</TableHead>
              <TableHead>Signed up from</TableHead>
              <TableHead>Country (stated / company)</TableHead>
              <TableHead className="text-right">Joined</TableHead>
              <TableHead />
            </TableRow>
          </TableHeader>
          <TableBody>
            {filtered.map((user: any) => (
              <TableRow key={user.id}>
                <TableCell className="font-medium">
                  {user.email}
                  {user.is_admin && (
                    <Badge variant="outline" className="ml-2 text-xs">Admin</Badge>
                  )}
                </TableCell>
                <TableCell>
                  <Badge variant={user.is_suspended ? "destructive" : "secondary"}>
                    {user.is_suspended ? "Suspended" : "Active"}
                  </Badge>
                </TableCell>
                <TableCell>
                  <Badge variant={user.email_verified ? "secondary" : "outline"}>
                    {user.email_verified ? "Verified" : "Not verified"}
                  </Badge>
                </TableCell>
                <TableCell className="text-sm">
                  <div>
                    {user.onboarding_email_sent_at
                      ? `Sent ${new Date(user.onboarding_email_sent_at).toLocaleString()}`
                      : "Not sent"}
                  </div>
                  <div className="mt-1 flex flex-wrap gap-2">
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={emailMutation.isPending}
                      onClick={() => emailMutation.mutate({ id: user.id, action: "onboarding" })}
                    >
                      Send onboarding email
                    </Button>
                    {!user.email_verified && (
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={emailMutation.isPending}
                        onClick={() => emailMutation.mutate({ id: user.id, action: "verification" })}
                      >
                        Resend verification email
                      </Button>
                    )}
                  </div>
                  {emailAnswers[user.id] && (
                    <p
                      role={emailAnswers[user.id].ok ? "status" : "alert"}
                      className={`mt-1 max-w-xs text-xs ${
                        emailAnswers[user.id].ok ? "text-muted-foreground" : "text-destructive"
                      }`}
                    >
                      {emailAnswers[user.id].text}
                    </p>
                  )}
                </TableCell>
                <TableCell className="text-sm">
                  {user.plan === COLD_CALLING_GRANT_PLAN ? (
                    <div className="flex flex-col items-start gap-1">
                      <Badge variant={user.cold_calling_allowed ? "secondary" : "outline"}>
                        {user.cold_calling_allowed ? "Calling allowed" : "Calling not allowed"}
                      </Badge>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={callingMutation.isPending}
                        onClick={() => callingMutation.mutate(
                          { id: user.id, allow: !user.cold_calling_allowed })}
                      >
                        {user.cold_calling_allowed ? "Revoke calling" : "Allow calling"}
                      </Button>
                    </div>
                  ) : (
                    <span className="text-muted-foreground">—</span>
                  )}
                </TableCell>
                <TableCell>
                  <BillingHoldCell
                    hold={user.billing_hold}
                    busy={holdMutation.isPending}
                    onPlace={(args) => holdMutation.mutate({ id: user.id, args })}
                    onRelease={() => holdMutation.mutate({ id: user.id, args: null })}
                  />
                </TableCell>
                <TableCell className="text-right">{user.strategy_count}</TableCell>
                <TableCell className="text-right">{user.active_campaign_count}</TableCell>
                <TableCell className="text-sm">
                  <div>{user.signup_country ?? "—"}</div>
                  <div className="text-xs text-muted-foreground">{user.signup_ip ?? "—"}</div>
                </TableCell>
                <TableCell className="text-sm">
                  <div>{user.declared_country ?? "—"}</div>
                  {user.company_name && (
                    <div className="text-xs text-muted-foreground">
                      {user.company_name}{user.company_country ? ` (${user.company_country})` : ""}
                    </div>
                  )}
                </TableCell>
                <TableCell className="text-right text-sm text-muted-foreground">
                  {user.created_at ? new Date(user.created_at).toLocaleDateString() : "—"}
                </TableCell>
                <TableCell>
                  {!user.is_admin && (
                    <Button
                      size="sm"
                      variant={user.is_suspended ? "outline" : "destructive"}
                      disabled={suspendMutation.isPending}
                      onClick={() =>
                        suspendMutation.mutate({ id: user.id, suspend: !user.is_suspended })
                      }
                    >
                      {user.is_suspended ? "Unsuspend" : "Suspend"}
                    </Button>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </div>
  );
}
