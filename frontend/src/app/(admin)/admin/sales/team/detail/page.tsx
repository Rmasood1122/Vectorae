"use client";

/** Admin > Sales > one salesperson: `/admin/sales/team/detail?id=<rep>`.
 *  Their details and rates (editable), every customer they brought in or
 *  closed with the commission on it, and their payout history. */

import { useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { toast } from "sonner";

import { salesApi, type RepProfile } from "@/lib/api/adminSales";
import { ApiError } from "@/lib/api/client";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import {
  CustomerStatusBadge, LineBadge, Money, SalesNav, fmtDate, planName,
} from "@/components/admin/SalesNav";

type Form = { name: string; email: string; phone: string; role: string; setter: string;
              closer: string; payout: string; joined: string; notes: string };

const toForm = (r: RepProfile): Form => ({
  name: r.name, email: r.email ?? "", phone: r.phone ?? "", role: r.role ?? "",
  setter: String(r.setter_rate_bp / 100), closer: String(r.closer_rate_bp / 100),
  payout: r.payout_method ?? "", joined: r.joined_on ?? "", notes: r.notes ?? "",
});

export default function SalesRepDetailPage() {
  const id = useSearchParams()?.get("id") ?? "";
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["admin", "sales", "rep", id], queryFn: () => salesApi.rep(id),
                       enabled: !!id });
  // Unsaved edits over the loaded profile (no effect copying server state).
  const [edits, setEdits] = useState<Partial<Form>>({});
  const form: Form | null = q.data ? { ...toForm(q.data), ...edits } : null;
  const save = useMutation({
    mutationFn: (body: Parameters<typeof salesApi.updateRep>[1]) => salesApi.updateRep(id, body),
    onSuccess: (d) => {
      qc.setQueryData(["admin", "sales", "rep", id], d);
      setEdits({});
      void qc.invalidateQueries({ queryKey: ["admin", "sales", "reps"] });
      toast.success("Saved. New rates apply to customers assigned from now on.");
    },
    onError: (e) => toast.error(e instanceof ApiError ? e.detail : "Could not save"),
  });
  const r = q.data;
  const set = (k: keyof Form) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setEdits({ ...edits, [k]: e.target.value });

  return (
    <div className="space-y-5">
      <Link href="/admin/sales/team" className="inline-flex items-center gap-1 text-sm text-muted-foreground">
        <ArrowLeft className="h-4 w-4" /> Sales team
      </Link>
      <SalesNav />
      {q.isLoading && <p className="text-sm text-muted-foreground">Loading…</p>}
      {q.error && <p role="alert" className="text-sm text-destructive">
        {q.error instanceof ApiError ? q.error.detail : "Could not load this salesperson."}</p>}
      {r && form && (
        <>
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-2xl font-semibold">{r.name}</h1>
            {!r.active && <Badge>Inactive</Badge>}
            {r.linked_login && <Badge tone="accent">Sales account member</Badge>}
          </div>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            {[["Brought in", r.customers_set], ["Closed", r.customers_closed]].map(([k, v]) => (
              <Card key={k as string}><CardContent className="p-4">
                <p className="text-sm text-muted-foreground">{k}</p>
                <p className="text-2xl font-semibold tabular-nums">{v}</p></CardContent></Card>
            ))}
            {[["Commission earned", r.earned_cents], ["Paid", r.paid_cents],
              ["Still owed", r.outstanding_cents]].map(([k, v]) => (
              <Card key={k as string}><CardContent className="p-4">
                <p className="text-sm text-muted-foreground">{k}</p>
                <p className="text-2xl font-semibold"><Money cents={v as number} /></p></CardContent></Card>
            ))}
          </div>

          <Card>
            <CardHeader><CardTitle className="text-base">Profile and rates</CardTitle></CardHeader>
            <CardContent>
              <form className="grid grid-cols-1 gap-2 sm:grid-cols-3"
                    onSubmit={(e) => { e.preventDefault(); save.mutate({
                      name: form.name, email: form.email || null, phone: form.phone || null,
                      role: form.role || null, payout_method: form.payout || null,
                      joined_on: form.joined || null, notes: form.notes || null,
                      setter_rate_bp: Math.round(Number(form.setter) * 100),
                      closer_rate_bp: Math.round(Number(form.closer) * 100),
                    }); }}>
                {([["name", "Name", "text"], ["email", "Email", "email"], ["phone", "Phone", "tel"],
                   ["role", "Role", "text"], ["setter", "Chatting %", "text"],
                   ["closer", "Closing %", "text"], ["payout", "Paid by", "text"],
                   ["joined", "Joined on", "date"], ["notes", "Notes", "text"]] as [keyof Form, string, string][]
                ).map(([k, label, type]) => (
                  <div key={k}>
                    <label htmlFor={`edit-${k}`} className="text-xs text-muted-foreground">{label}</label>
                    <Input id={`edit-${k}`} type={type} value={form[k]} onChange={set(k)} />
                  </div>
                ))}
                <div className="flex flex-wrap gap-2 sm:col-span-3">
                  <Button type="submit" disabled={save.isPending}>Save</Button>
                  <Button type="button" variant="outline" disabled={save.isPending}
                          onClick={() => save.mutate({ active: !r.active })}>
                    {r.active ? "Deactivate" : "Reactivate"}
                  </Button>
                </div>
              </form>
            </CardContent>
          </Card>

          <Card>
            <CardHeader><CardTitle className="text-base">Customers</CardTitle></CardHeader>
            <CardContent className="overflow-x-auto">
              <Table>
                <TableHeader><TableRow>
                  <TableHead>Customer</TableHead><TableHead>Role</TableHead><TableHead>Plan</TableHead>
                  <TableHead>Status</TableHead><TableHead className="text-right">First payment</TableHead>
                  <TableHead className="text-right">Commission</TableHead><TableHead>Paid?</TableHead>
                </TableRow></TableHeader>
                <TableBody>
                  {r.customers.map((c) => (
                    <TableRow key={`${c.customer_id}-${c.role}`}>
                      <TableCell><Link className="underline" href={`/admin/sales/customers/detail?id=${c.customer_id}`}>
                        {c.company || c.email}</Link></TableCell>
                      <TableCell>{c.role === "setter" ? "Chatted" : "Closed"}</TableCell>
                      <TableCell>{planName(c.plan)}</TableCell>
                      <TableCell><CustomerStatusBadge status={c.status} /></TableCell>
                      <TableCell className="text-right"><Money cents={c.first_payment_cents} /></TableCell>
                      <TableCell className="text-right"><Money cents={c.owed_total_cents} /></TableCell>
                      <TableCell><LineBadge status={c.line_status} /></TableCell>
                    </TableRow>
                  ))}
                  {r.customers.length === 0 && (
                    <TableRow><TableCell colSpan={7} className="py-6 text-center text-muted-foreground">
                      No customers credited to {r.name} yet.</TableCell></TableRow>
                  )}
                </TableBody>
              </Table>
            </CardContent>
          </Card>

          <Card>
            <CardHeader><CardTitle className="text-base">Payout history</CardTitle></CardHeader>
            <CardContent className="text-sm">
              <ul className="space-y-1">
                {r.payouts.map((p, i) => (
                  <li key={i}>{fmtDate(p.paid_on)} · <Money cents={p.amount_cents} /> as {p.role}
                    {p.method ? ` via ${p.method}` : ""}{p.reference ? ` (${p.reference})` : ""}</li>
                ))}
                {r.payouts.length === 0 && <li className="text-muted-foreground">Nothing paid yet.</li>}
              </ul>
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
