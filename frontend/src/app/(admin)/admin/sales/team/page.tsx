"use client";

/** Admin > Sales > Sales team: every salesperson with how many customers they
 *  brought in (chatted) and closed, commission earned, paid and still owed.
 *  Add a salesperson here; members of the sales account are added for you. */

import { useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { salesApi } from "@/lib/api/adminSales";
import { ApiError } from "@/lib/api/client";
import { pct } from "@/lib/api/commissions";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Money, SalesNav } from "@/components/admin/SalesNav";

function AddRep() {
  const qc = useQueryClient();
  const [form, setForm] = useState({ name: "", email: "", phone: "", role: "", setter: "10",
                                     closer: "15", payout: "" });
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm({ ...form, [k]: e.target.value });
  const add = useMutation({
    mutationFn: () => salesApi.addRep({
      name: form.name.trim(), email: form.email || null, phone: form.phone || null,
      role: form.role || null, payout_method: form.payout || null,
      setter_rate_bp: Math.round(Number(form.setter) * 100),
      closer_rate_bp: Math.round(Number(form.closer) * 100),
    }),
    onSuccess: () => {
      toast.success("Salesperson added");
      setForm({ ...form, name: "", email: "", phone: "", role: "", payout: "" });
      void qc.invalidateQueries({ queryKey: ["admin", "sales"] });
    },
    onError: (e) => toast.error(e instanceof ApiError ? e.detail : "Could not add"),
  });
  const fields: [keyof typeof form, string, string][] = [
    ["name", "Name", "text"], ["email", "Email", "email"], ["phone", "Phone", "tel"],
    ["role", "Role (e.g. SDR, closer)", "text"], ["setter", "Chatting %", "text"],
    ["closer", "Closing %", "text"], ["payout", "Paid by (bank, Wise…)", "text"],
  ];
  return (
    <Card>
      <CardHeader><CardTitle className="text-base">Add a salesperson</CardTitle></CardHeader>
      <CardContent>
        <form className="grid grid-cols-1 gap-2 sm:grid-cols-4"
              onSubmit={(e) => { e.preventDefault(); add.mutate(); }}>
          {fields.map(([k, label, type]) => (
            <div key={k}>
              <label htmlFor={`rep-${k}`} className="text-xs text-muted-foreground">{label}</label>
              <Input id={`rep-${k}`} type={type} required={k === "name"} value={form[k]}
                     inputMode={k === "setter" || k === "closer" ? "decimal" : undefined}
                     onChange={set(k)} />
            </div>
          ))}
          <div className="flex items-end">
            <Button type="submit" className="w-full" disabled={add.isPending || !form.name.trim()}>
              Add salesperson
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

export default function SalesTeamPage() {
  const q = useQuery({ queryKey: ["admin", "sales", "reps"], queryFn: salesApi.reps });
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-semibold">Sales team</h1>
        <p className="text-sm text-muted-foreground">
          Who brought in and closed Vectorae customers, and the commission each is owed.
        </p>
      </div>
      <SalesNav />
      <AddRep />
      {q.isLoading && <p className="text-sm text-muted-foreground">Loading…</p>}
      {q.error && <p role="alert" className="text-sm text-destructive">
        {q.error instanceof ApiError ? q.error.detail : "Could not load the team."}</p>}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
        {(q.data?.items ?? []).map((r) => (
          <Link key={r.id} href={`/admin/sales/team/detail?id=${r.id}`}
                className="block rounded-lg focus-visible:ring-2 focus-visible:ring-accent">
            <Card className={r.active ? "hover:border-primary" : "opacity-60"}>
              <CardContent className="space-y-3 p-4 text-sm">
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="truncate font-medium">{r.name}</div>
                    <div className="text-xs text-muted-foreground">
                      {r.role || "Salesperson"} · chatting {pct(r.setter_rate_bp)} · closing {pct(r.closer_rate_bp)}
                    </div>
                  </div>
                  {!r.active && <Badge>Inactive</Badge>}
                </div>
                <dl className="grid grid-cols-2 gap-2">
                  <div><dt className="text-xs text-muted-foreground">Brought in</dt>
                    <dd className="tabular-nums">{r.customers_set}</dd></div>
                  <div><dt className="text-xs text-muted-foreground">Closed</dt>
                    <dd className="tabular-nums">{r.customers_closed}</dd></div>
                  <div><dt className="text-xs text-muted-foreground">Paid</dt>
                    <dd><Money cents={r.paid_cents} /></dd></div>
                  <div><dt className="text-xs text-muted-foreground">Still owed</dt>
                    <dd className={r.outstanding_cents ? "font-semibold text-warning" : ""}>
                      <Money cents={r.outstanding_cents} /></dd></div>
                </dl>
              </CardContent>
            </Card>
          </Link>
        ))}
      </div>
    </div>
  );
}
