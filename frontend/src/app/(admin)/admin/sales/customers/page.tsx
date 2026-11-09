"use client";

/** Admin > Sales > Customers: every Vectorae customer with plan, status, what
 *  they paid, who chatted with them, who closed them, and whether each
 *  salesperson's commission is paid. Click a row for the full profile. */

import { useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";

import { salesApi, STATUS_LABEL, type CustomerRow } from "@/lib/api/adminSales";
import { ApiError } from "@/lib/api/client";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import {
  CustomerStatusBadge, LineBadge, Money, SalesNav, fmtDate, planName,
} from "@/components/admin/SalesNav";

const line = (r: CustomerRow, role: "setter" | "closer") => r.lines.find((l) => l.role === role)!;

export default function SalesCustomersPage() {
  const router = useRouter();
  const q = useQuery({ queryKey: ["admin", "sales", "customers"], queryFn: salesApi.customers });
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [plan, setPlan] = useState("");
  const [commission, setCommission] = useState("");
  const rows = useMemo(() => (q.data?.items ?? []).filter((r) => {
    const hay = `${r.email} ${r.name ?? ""} ${r.company ?? ""} ${
      r.lines.map((l) => l.rep?.name ?? "").join(" ")}`.toLowerCase();
    return (!search || hay.includes(search.toLowerCase()))
      && (!status || r.status === status) && (!plan || r.plan === plan)
      && (!commission || r.lines.some((l) => l.status === commission));
  }), [q.data, search, status, plan, commission]);
  const plans = Array.from(new Set((q.data?.items ?? []).map((r) => r.plan).filter(Boolean))) as string[];

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-semibold">Customers</h1>
        <p className="text-sm text-muted-foreground">
          Everyone who signed up for Vectorae, who sold them, and the commission on their first payment.
        </p>
      </div>
      <SalesNav />
      <div className="flex flex-wrap gap-2">
        <Input id="cust-search" aria-label="Search" placeholder="Search email, company or salesperson"
               value={search} onChange={(e) => setSearch(e.target.value)} className="min-w-0 flex-1 basis-60" />
        <NativeSelect id="cust-status" aria-label="Status" className="w-auto" value={status}
                      onChange={(e) => setStatus(e.target.value)}>
          <option value="">All statuses</option>
          {Object.entries(STATUS_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </NativeSelect>
        <NativeSelect id="cust-plan" aria-label="Plan" className="w-auto" value={plan}
                      onChange={(e) => setPlan(e.target.value)}>
          <option value="">All plans</option>
          {plans.map((p) => <option key={p} value={p}>{planName(p)}</option>)}
        </NativeSelect>
        <NativeSelect id="cust-commission" aria-label="Commission" className="w-auto" value={commission}
                      onChange={(e) => setCommission(e.target.value)}>
          <option value="">All commission</option>
          <option value="unpaid">Not paid yet</option>
          <option value="paid">Paid</option>
          <option value="needs_assignment">Needs a salesperson</option>
          <option value="awaiting_first_payment">Awaiting first payment</option>
        </NativeSelect>
      </div>
      {q.isLoading && <p className="text-sm text-muted-foreground">Loading…</p>}
      {q.error && <p role="alert" className="text-sm text-destructive">
        {q.error instanceof ApiError ? q.error.detail : "Could not load customers."}</p>}
      {q.data && (
        <div className="overflow-x-auto rounded border">
          <Table>
            <TableHeader><TableRow>
              <TableHead>Customer</TableHead><TableHead>Plan</TableHead><TableHead>Status</TableHead>
              <TableHead>Signed up</TableHead><TableHead className="text-right">First payment</TableHead>
              <TableHead className="text-right">Total paid</TableHead>
              <TableHead>Chatted (setter)</TableHead><TableHead>Closed (closer)</TableHead>
            </TableRow></TableHeader>
            <TableBody>
              {rows.map((r) => (
                <TableRow key={r.id} tabIndex={0} className="cursor-pointer"
                          onClick={() => router.push(`/admin/sales/customers/detail?id=${r.id}`)}
                          onKeyDown={(e) => { if (e.key === "Enter")
                            router.push(`/admin/sales/customers/detail?id=${r.id}`); }}>
                  <TableCell>
                    <div className="font-medium">{r.company || r.name || r.email}</div>
                    <div className="text-xs text-muted-foreground">{r.email}</div>
                  </TableCell>
                  <TableCell>{planName(r.plan)}</TableCell>
                  <TableCell><CustomerStatusBadge status={r.status} /></TableCell>
                  <TableCell className="whitespace-nowrap">{fmtDate(r.signed_up_at)}</TableCell>
                  <TableCell className="text-right"><Money cents={r.first_payment_cents} /></TableCell>
                  <TableCell className="text-right"><Money cents={r.total_paid_cents} /></TableCell>
                  {(["setter", "closer"] as const).map((role) => {
                    const l = line(r, role);
                    return (
                      <TableCell key={role}>
                        <div>{l.rep?.name ?? "—"}</div>
                        <div className="mt-1 flex items-center gap-1 text-xs">
                          <LineBadge status={l.status} />
                          {l.owed_total_cents > 0 && <Money cents={l.owed_total_cents} />}
                        </div>
                      </TableCell>
                    );
                  })}
                </TableRow>
              ))}
              {rows.length === 0 && (
                <TableRow><TableCell colSpan={8} className="py-6 text-center text-muted-foreground">
                  No customers match these filters.</TableCell></TableRow>
              )}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  );
}
