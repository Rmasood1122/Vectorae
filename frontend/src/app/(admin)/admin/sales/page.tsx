"use client";

/** Admin > Sales > Overview: how many customers use Vectorae now, how many
 *  left and why, which plans they are on, revenue, and the sales team's
 *  commission (docs/features/sales-ledger.md). Growth-dashboard viewers only. */

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { salesApi } from "@/lib/api/adminSales";
import { ApiError } from "@/lib/api/client";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import { Money, SalesNav, planName } from "@/components/admin/SalesNav";

function Tile({ label, value, sub, tone }: {
  label: string; value: React.ReactNode; sub?: React.ReactNode; tone?: "warn" | "bad";
}) {
  return (
    <Card>
      <CardContent className="p-4">
        <p className="text-sm text-muted-foreground">{label}</p>
        <p className={`text-2xl font-semibold tabular-nums ${tone === "warn" ? "text-warning"
          : tone === "bad" ? "text-destructive" : ""}`}>{value}</p>
        {sub && <p className="text-xs text-muted-foreground mt-1">{sub}</p>}
      </CardContent>
    </Card>
  );
}

function Bars({ rows }: { rows: { label: string; count: number }[] }) {
  const max = Math.max(1, ...rows.map((r) => r.count));
  if (!rows.length) return <p className="text-sm text-muted-foreground">Nothing yet.</p>;
  return (
    <ul className="space-y-2">
      {rows.map((r) => (
        <li key={r.label} className="text-sm">
          <div className="flex justify-between gap-2"><span>{r.label}</span>
            <span className="tabular-nums">{r.count}</span></div>
          <div className="mt-1 h-2 rounded bg-muted">
            <div className="h-2 rounded bg-primary" style={{ width: `${(r.count / max) * 100}%` }} />
          </div>
        </li>
      ))}
    </ul>
  );
}

function SalesAccount() {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["admin", "sales", "settings"], queryFn: salesApi.settings });
  const [email, setEmail] = useState("");
  const save = useMutation({
    mutationFn: () => salesApi.saveSettings(email.trim()),
    onSuccess: () => {
      toast.success("Sales account saved");
      setEmail("");
      void qc.invalidateQueries({ queryKey: ["admin", "sales"] });
    },
    onError: (e) => toast.error(e instanceof ApiError ? e.detail : "Could not save"),
  });
  return (
    <Card>
      <CardHeader><CardTitle className="text-base">Sales account</CardTitle></CardHeader>
      <CardContent className="space-y-2 text-sm">
        <p className="text-muted-foreground">
          The Vectorae account your team prospects from. Its team members become sales reps, and
          when a customer signs up with the email of a lead there, the rep who chatted and the rep
          who closed the meeting are credited automatically.
        </p>
        <p>Current: <strong>{settings.data?.sales_account_email ?? "not set"}</strong></p>
        <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
          <Input id="sales-account" type="email" required placeholder="sales@yourcompany.com"
                 value={email} onChange={(e) => setEmail(e.target.value)} className="max-w-xs" />
          <Button type="submit" disabled={save.isPending || !email.trim()}>Save</Button>
        </form>
      </CardContent>
    </Card>
  );
}

export default function SalesOverviewPage() {
  const [days, setDays] = useState(30);
  const q = useQuery({ queryKey: ["admin", "sales", "overview", days],
                       queryFn: () => salesApi.overview(days) });
  const o = q.data;
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Sales</h1>
          <p className="text-sm text-muted-foreground">
            Vectorae customers, who sold them, and what each salesperson is owed.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <label htmlFor="sales-days" className="text-sm">Period</label>
          <NativeSelect id="sales-days" className="w-auto" value={days}
                        onChange={(e) => setDays(Number(e.target.value))}>
            <option value={7}>Last 7 days</option>
            <option value={30}>Last 30 days</option>
            <option value={90}>Last 90 days</option>
            <option value={365}>Last 12 months</option>
          </NativeSelect>
        </div>
      </div>
      <SalesNav />
      {q.isLoading && <p className="text-sm text-muted-foreground">Loading…</p>}
      {q.error && <p role="alert" className="text-sm text-destructive">
        {q.error instanceof ApiError ? q.error.detail : "Could not load the sales overview."}</p>}
      {o && (
        <>
          {!o.sales_account_configured && (
            <p role="status" className="rounded border border-warning/50 p-3 text-sm">
              No sales account is set yet, so customers cannot be credited to a salesperson
              automatically. Set it below.
            </p>
          )}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Tile label="Using Vectorae now" value={o.using_now}
                  sub={`${o.paying_now} paying · ${o.trialing} on trial · ${o.cancelling} cancelling`} />
            <Tile label="Customers (all time)" value={o.customers}
                  sub={`${o.signups_period} signed up in this period · ${o.no_plan} never chose a plan`} />
            <Tile label="Left in this period" value={o.churned_period} tone={o.churned_period ? "bad" : undefined}
                  sub={`${(o.churn_rate_period * 100).toFixed(1)}% churn · ${o.churned_total} left in total`} />
            <Tile label="Revenue in this period" value={<Money cents={o.revenue_period_cents} />}
                  sub={<>All time <Money cents={o.revenue_all_cents} /></>} />
            <Tile label="Commission owed now" value={<Money cents={o.commission_outstanding_cents} />}
                  tone={o.commission_outstanding_cents ? "warn" : undefined}
                  sub="Earned on first payments, not yet paid" />
            <Tile label="Commission paid" value={<Money cents={o.commission_paid_cents} />}
                  sub={<>of <Money cents={o.commission_earned_cents} /> earned</>} />
            <Tile label="Need a salesperson" value={o.needs_assignment}
                  tone={o.needs_assignment ? "warn" : undefined}
                  sub="Commission lines with nobody assigned" />
          </div>

          <div className="grid gap-4 lg:grid-cols-3">
            <Card>
              <CardHeader><CardTitle className="text-base">Plans in use now</CardTitle></CardHeader>
              <CardContent>
                <Bars rows={o.plans_using.map((p) => ({ label: planName(p.plan), count: p.count }))} />
              </CardContent>
            </Card>
            <Card>
              <CardHeader><CardTitle className="text-base">Why customers left (this period)</CardTitle></CardHeader>
              <CardContent>
                <Bars rows={o.churn_reasons_period.map((r) => ({ label: r.label, count: r.count }))} />
              </CardContent>
            </Card>
            <Card>
              <CardHeader><CardTitle className="text-base">Why customers left (all time)</CardTitle></CardHeader>
              <CardContent>
                <Bars rows={o.churn_reasons_all.map((r) => ({ label: r.label, count: r.count }))} />
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader><CardTitle className="text-base">Month by month</CardTitle></CardHeader>
            <CardContent className="overflow-x-auto">
              <Table>
                <TableHeader><TableRow>
                  <TableHead>Month</TableHead><TableHead className="text-right">Signed up</TableHead>
                  <TableHead className="text-right">Started paying</TableHead>
                  <TableHead className="text-right">Left</TableHead>
                </TableRow></TableHeader>
                <TableBody>
                  {[...o.monthly].reverse().map((m) => (
                    <TableRow key={m.month}>
                      <TableCell>{new Date(`${m.month}-01T00:00:00`).toLocaleDateString(
                        "en-US", { month: "long", year: "numeric" })}</TableCell>
                      <TableCell className="text-right tabular-nums">{m.signups}</TableCell>
                      <TableCell className="text-right tabular-nums">{m.new_paying}</TableCell>
                      <TableCell className="text-right tabular-nums">{m.churned}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
          <SalesAccount />
        </>
      )}
    </div>
  );
}
