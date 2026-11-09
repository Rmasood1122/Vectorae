"use client";

/** Admin > Sales > one customer: `/admin/sales/customers/detail?id=<user>`.
 *  Profile, plan and payments, how the sales team won them (messages,
 *  replies, meetings), each salesperson's commission with "Mark as paid",
 *  why they left, and notes. Query parameter rather than /[id] because the
 *  frontend is a static export (see /admin/clients/detail). */

import { useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { toast } from "sonner";

import { SOURCE_LABEL, salesApi, type CustomerProfile } from "@/lib/api/adminSales";
import { ApiError } from "@/lib/api/client";
import { pct, toCents } from "@/lib/api/commissions";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import {
  CustomerStatusBadge, LineBadge, Money, SalesNav, fmtDate, planName,
} from "@/components/admin/SalesNav";

const fail = (e: unknown) => toast.error(e instanceof ApiError ? e.detail : "Something went wrong");

function Field({ k, v }: { k: string; v: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-muted-foreground">{k}</dt>
      <dd className="break-words font-medium">{v}</dd>
    </div>
  );
}

export default function SalesCustomerDetailPage() {
  const id = useSearchParams()?.get("id") ?? "";
  const qc = useQueryClient();
  const key = ["admin", "sales", "customer", id];
  const q = useQuery({ queryKey: key, queryFn: () => salesApi.customer(id), enabled: !!id });
  const reps = useQuery({ queryKey: ["admin", "sales", "reps"], queryFn: salesApi.reps });
  const done = (data: CustomerProfile, msg: string) => {
    qc.setQueryData(key, data);
    void qc.invalidateQueries({ queryKey: ["admin", "sales"] });
    toast.success(msg);
  };
  const assign = useMutation({
    mutationFn: (b: Parameters<typeof salesApi.updateCustomer>[1]) => salesApi.updateCustomer(id, b),
    onSuccess: (d) => done(d, "Saved"), onError: fail,
  });
  const payout = useMutation({
    mutationFn: (role: "setter" | "closer") => salesApi.addPayout(id, { role }),
    onSuccess: (d) => done(d, "Commission marked as paid"), onError: fail,
  });
  const [amount, setAmount] = useState("");
  const [paidOn, setPaidOn] = useState(new Date().toISOString().slice(0, 10));
  const [note, setNote] = useState("");
  const pay = useMutation({
    mutationFn: () => {
      const cents = toCents(amount);
      if (cents === null) throw new Error("Enter the amount received, for example 499.");
      return salesApi.addPayment(id, { amount_cents: cents, paid_on: paidOn, note: note || undefined });
    },
    onSuccess: (d) => { setAmount(""); setNote(""); done(d, "Payment recorded"); },
    onError: (e) => toast.error(e instanceof ApiError ? e.detail : (e as Error).message),
  });
  const undoPayment = useMutation({
    mutationFn: (pid: string) => salesApi.removePayment(id, pid),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["admin", "sales"] }); toast.success("Removed"); },
    onError: fail,
  });
  const undoPayout = useMutation({
    mutationFn: (pid: string) => salesApi.removePayout(id, pid),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["admin", "sales"] }); toast.success("Removed"); },
    onError: fail,
  });
  const [notes, setNotes] = useState<string | null>(null);

  const c = q.data;
  const activeReps = (reps.data?.items ?? []).filter((r) => r.active);
  return (
    <div className="space-y-5">
      <Link href="/admin/sales/customers" className="inline-flex items-center gap-1 text-sm text-muted-foreground">
        <ArrowLeft className="h-4 w-4" /> All customers
      </Link>
      <SalesNav />
      {q.isLoading && <p className="text-sm text-muted-foreground">Loading…</p>}
      {q.error && <p role="alert" className="text-sm text-destructive">
        {q.error instanceof ApiError ? q.error.detail : "Could not load this customer."}</p>}
      {c && (
        <>
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-2xl font-semibold">{c.company || c.name || c.email}</h1>
            <CustomerStatusBadge status={c.status} />
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <Card>
              <CardHeader><CardTitle className="text-base">Profile</CardTitle></CardHeader>
              <CardContent>
                <dl className="grid grid-cols-2 gap-3 text-sm">
                  <Field k="Name" v={c.name || "—"} />
                  <Field k="Email" v={c.email} />
                  <Field k="Company" v={c.company || "—"} />
                  <Field k="Country" v={c.country || "—"} />
                  <Field k="Signed up" v={fmtDate(c.signed_up_at)} />
                  <Field k="Last active" v={fmtDate(c.last_active_at)} />
                  <Field k="Campaigns / leads" v={`${c.usage.products} products · ${c.usage.leads} leads`} />
                </dl>
              </CardContent>
            </Card>
            <Card>
              <CardHeader><CardTitle className="text-base">Plan and payments</CardTitle></CardHeader>
              <CardContent>
                <dl className="grid grid-cols-2 gap-3 text-sm">
                  <Field k="Plan" v={planName(c.plan)} />
                  <Field k="Price" v={c.price_cents ? <><Money cents={c.price_cents} /> / {c.price_interval ?? "month"}</> : "—"} />
                  <Field k="Started" v={fmtDate(c.subscription?.started_at)} />
                  <Field k={c.subscription?.cancel_at_period_end ? "Ends on" : "Renews on"}
                         v={fmtDate(c.subscription?.current_period_end)} />
                  <Field k="Trial ends" v={fmtDate(c.subscription?.trial_ends_at)} />
                  <Field k="Left on" v={fmtDate(c.canceled_at)} />
                  <Field k="First payment" v={<><Money cents={c.first_payment_cents} /> {c.first_paid_at ? `on ${fmtDate(c.first_paid_at)}` : ""}</>} />
                  <Field k="Total paid" v={<Money cents={c.total_paid_cents} />} />
                </dl>
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader><CardTitle className="text-base">Commission (on the first payment)</CardTitle></CardHeader>
            <CardContent className="grid gap-3 md:grid-cols-2">
              {c.lines.map((l) => {
                const source = l.role === "setter" ? c.setter_source : c.closer_source;
                return (
                  <div key={l.role} className="space-y-2 rounded border p-3 text-sm">
                    <div className="flex items-center justify-between gap-2">
                      <div className="font-medium">
                        {l.role === "setter" ? "Chatted with them (setter)" : "Closed the meeting (closer)"} · {pct(l.rate_bp)}
                      </div>
                      <LineBadge status={l.status} />
                    </div>
                    <p className="text-muted-foreground">
                      {l.rep ? `${l.rep.name}${source ? ` — ${SOURCE_LABEL[source] ?? source}` : ""}` : "Nobody assigned"}
                    </p>
                    <dl className="grid grid-cols-3 gap-2">
                      <Field k="Owed" v={<Money cents={l.owed_total_cents} />} />
                      <Field k="Paid" v={<Money cents={l.paid_cents} />} />
                      <Field k="Still to pay" v={<Money cents={l.outstanding_cents} />} />
                    </dl>
                    <div className="flex flex-wrap items-end gap-2">
                      <div className="min-w-0 flex-1">
                        <label htmlFor={`rep-${l.role}`} className="text-xs text-muted-foreground">Salesperson</label>
                        <NativeSelect id={`rep-${l.role}`} value={l.rep?.id ?? ""}
                                      disabled={l.paid_cents > 0 || assign.isPending}
                                      onChange={(e) => assign.mutate({ [`${l.role}_rep_id`]: e.target.value || null })}>
                          <option value="">Not assigned</option>
                          {activeReps.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
                          {l.rep && !activeReps.some((r) => r.id === l.rep!.id) &&
                            <option value={l.rep.id}>{l.rep.name}</option>}
                        </NativeSelect>
                      </div>
                      {l.outstanding_cents > 0 && (
                        <Button size="sm" disabled={payout.isPending} onClick={() => payout.mutate(l.role)}>
                          Mark <Money cents={l.outstanding_cents} /> as paid
                        </Button>
                      )}
                    </div>
                  </div>
                );
              })}
            </CardContent>
          </Card>

          <div className="grid gap-4 lg:grid-cols-2">
            <Card>
              <CardHeader><CardTitle className="text-base">How we won them</CardTitle></CardHeader>
              <CardContent className="text-sm space-y-2">
                {!c.sales_lead && (
                  <p className="text-muted-foreground">
                    No lead with this email in the sales account. Pick the salespeople above by hand.
                  </p>
                )}
                {c.sales_lead && (
                  <>
                    <p>Lead <strong>{c.sales_lead.name ?? "—"}</strong>
                      {c.sales_lead.company ? ` at ${c.sales_lead.company}` : ""} · {(c.sales_lead.status ?? "no status").replace(/_/g, " ")}</p>
                    <p>{c.sales_lead.messages_sent} messages sent · {c.sales_lead.replies} replies</p>
                    <ul className="space-y-1">
                      {c.sales_lead.meetings.map((m) => (
                        <li key={m.at}>{fmtDate(m.at)} — meeting with {m.host ?? "unknown"}{m.title ? ` (${m.title})` : ""}</li>
                      ))}
                      {c.sales_lead.meetings.length === 0 && <li className="text-muted-foreground">No meetings recorded.</li>}
                    </ul>
                  </>
                )}
              </CardContent>
            </Card>
            <Card>
              <CardHeader><CardTitle className="text-base">Why they left</CardTitle></CardHeader>
              <CardContent className="text-sm space-y-2">
                {c.cancellations.length === 0 && <p className="text-muted-foreground">
                  {c.status === "canceled" ? "They left without giving a reason." : "Still a customer."}</p>}
                {c.cancellations.map((f) => (
                  <div key={f.at}>
                    <p><strong>{f.label}</strong> · {fmtDate(f.at)} · {f.source === "stripe" ? "via Stripe" : "in the app"}</p>
                    {f.comment && <p className="text-muted-foreground">“{f.comment}”</p>}
                  </div>
                ))}
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader><CardTitle className="text-base">Payments and payouts</CardTitle></CardHeader>
            <CardContent className="space-y-4 text-sm">
              <form className="grid grid-cols-1 gap-2 sm:grid-cols-4"
                    onSubmit={(e) => { e.preventDefault(); pay.mutate(); }}>
                <div><label htmlFor="pay-amount" className="text-xs text-muted-foreground">Amount (USD)</label>
                  <Input id="pay-amount" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} /></div>
                <div><label htmlFor="pay-on" className="text-xs text-muted-foreground">Received on</label>
                  <Input id="pay-on" type="date" value={paidOn} onChange={(e) => setPaidOn(e.target.value)} /></div>
                <div><label htmlFor="pay-note" className="text-xs text-muted-foreground">Note (bank reference)</label>
                  <Input id="pay-note" value={note} onChange={(e) => setNote(e.target.value)} /></div>
                <div className="flex items-end"><Button type="submit" variant="outline" className="w-full"
                  disabled={pay.isPending}>Record a bank transfer</Button></div>
              </form>
              <ul className="space-y-1">
                {c.payments.map((p) => (
                  <li key={p.id} className="flex items-center justify-between gap-2">
                    <span>{fmtDate(p.paid_at)} · paid <Money cents={p.amount_cents} /> ({p.source}){p.note ? ` — ${p.note}` : ""}</span>
                    {p.source === "manual" && <Button size="sm" variant="ghost" onClick={() => undoPayment.mutate(p.id)}>Remove</Button>}
                  </li>
                ))}
                {c.payouts.map((p) => (
                  <li key={p.id} className="flex items-center justify-between gap-2">
                    <span>{fmtDate(p.paid_on)} · commission <Money cents={p.amount_cents} /> paid to the {p.role}{p.method ? ` via ${p.method}` : ""}</span>
                    <Button size="sm" variant="ghost" onClick={() => undoPayout.mutate(p.id)}>Remove</Button>
                  </li>
                ))}
                {c.payments.length === 0 && c.payouts.length === 0 && <li className="text-muted-foreground">No payments yet.</li>}
              </ul>
            </CardContent>
          </Card>

          <Card>
            <CardHeader><CardTitle className="text-base">Notes</CardTitle></CardHeader>
            <CardContent>
              <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); assign.mutate({ notes: notes ?? c.notes ?? "" }); }}>
                <Input id="sale-notes" aria-label="Notes" value={notes ?? c.notes ?? ""}
                       onChange={(e) => setNotes(e.target.value)} className="min-w-0 flex-1" />
                <Button type="submit" variant="outline">Save notes</Button>
              </form>
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
