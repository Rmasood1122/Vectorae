"use client";

/** Commissions: every won client, the employee who chatted with them, the
 *  employee who closed the meeting, what the client has paid by bank
 *  transfer, and the commission owed and sent to each person.
 *
 *  Filled automatically from the app's own records (docs/features/
 *  commissions.md). Owners and managers record payments and payouts; SDRs and
 *  viewers see only their own deals. The API enforces all of it -- the UI only
 *  hides what the role cannot do. */

import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  addMember, addPayment, addPayout, getLedger, getTeam, pct, removePayment, removePayout,
  toCents, updateMember, updateRecord, usd,
  type CommissionLine, type CommissionRecord, type PaymentStatus, type PayoutStatus,
  type TeamMember,
} from "@/lib/api/commissions";
import { AsyncState } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Modal } from "@/components/ui/dialog";
import { Input, Label } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useToast } from "@/components/ui/toast";

const PAYMENT_LABEL: Record<PaymentStatus, string> = {
  paid: "Paid", partially_paid: "Partially paid", unpaid: "Unpaid", overdue: "Overdue",
};
const PAYMENT_TONE = {
  paid: "success", partially_paid: "accent", unpaid: "default", overdue: "destructive",
} as const;
const PAYOUT_LABEL: Record<PayoutStatus, string> = {
  distributed: "Distributed", pending_payout: "Pending payout",
  awaiting_client_payment: "Awaiting client payment",
};
const PAYOUT_TONE = {
  distributed: "success", pending_payout: "warning", awaiting_client_payment: "default",
} as const;
const SOURCE_LABEL: Record<string, string> = {
  reply_sent: "sent a reply in the app", reply_handled: "handled the client's reply",
  lead_owner: "owns the lead in the CRM", meeting_host: "hosted the meeting",
  manual: "assigned by a manager",
};

const today = () => new Date().toISOString().slice(0, 10);
const fmtDate = (d: string | null) =>
  d ? new Date(`${d}T00:00:00`).toLocaleDateString("en-US", {
    month: "short", day: "numeric", year: "numeric" }) : "—";

function useFail() {
  const toast = useToast();
  return (e: unknown) => toast((e as Error).message, "error");
}

export default function CommissionsPage() {
  const ledger = useQuery({ queryKey: ["commissions-ledger"], queryFn: getLedger });
  const s = ledger.data?.summary;
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Commissions</h1>
        <p className="text-sm text-muted-foreground">
          Who chatted with each client, who closed the meeting, what the client has paid and
          what each person is owed. Filled in automatically from won deals.
        </p>
      </div>
      <AsyncState isLoading={ledger.isLoading} error={ledger.error}>
        {s && ledger.data && (
          <>
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
              <Kpi label="Won deal value" value={usd(s.value_cents)}
                   sub={`${s.clients} client${s.clients === 1 ? "" : "s"}`} />
              <Kpi label="Collected from clients" value={usd(s.received_cents)}
                   sub={`${usd(s.value_cents - s.received_cents)} outstanding · ${usd(s.overdue_cents)} overdue`} />
              <Kpi label="Commission owed now" value={usd(s.commission_owed_cents)}
                   sub="Earned, not yet sent" highlight />
              <Kpi label="Commission sent" value={usd(s.commission_paid_cents)}
                   sub={`of ${usd(s.commission_total_cents)} · ${usd(s.commission_total_cents - s.commission_earned_cents)} waits on client payments`} />
            </div>
            {s.needs_assignment > 0 && ledger.data.can_manage && (
              <p role="status" className="rounded border border-warning/40 bg-card p-3 text-sm">
                {s.needs_assignment === 1
                  ? "1 commission line has"
                  : `${s.needs_assignment} commission lines have`} no employee yet. Open the client and choose who chatted or who closed.
              </p>
            )}
            <Tabs defaultValue="clients">
              <TabsList>
                <TabsTrigger value="clients">Clients</TabsTrigger>
                <TabsTrigger value="team">Employees</TabsTrigger>
              </TabsList>
              <TabsContent value="clients">
                <ClientsPanel rows={ledger.data.rows} canManage={ledger.data.can_manage} />
              </TabsContent>
              <TabsContent value="team"><TeamPanel /></TabsContent>
            </Tabs>
          </>
        )}
      </AsyncState>
    </div>
  );
}

function Kpi({ label, value, sub, highlight }: {
  label: string; value: string; sub: string; highlight?: boolean;
}) {
  return (
    <Card>
      <CardContent className="p-4">
        <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{label}</p>
        <p className={`mt-1 text-2xl font-semibold tabular-nums ${highlight ? "text-warning" : ""}`}>
          {value}
        </p>
        <p className="mt-0.5 text-xs text-muted-foreground">{sub}</p>
      </CardContent>
    </Card>
  );
}

const line = (r: CommissionRecord, role: "setter" | "closer") =>
  r.lines.find((l) => l.role === role);

function Person({ l }: { l: CommissionLine | undefined }) {
  if (!l) return <span className="text-muted-foreground">—</span>;
  if (!l.member) return <Badge tone="warning">Needs assignment</Badge>;
  return <span>{l.member.name}</span>;
}

function ClientsPanel({ rows, canManage }: { rows: CommissionRecord[]; canManage: boolean }) {
  const [q, setQ] = useState("");
  const [pay, setPay] = useState("");
  const [out, setOut] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);
  const shown = useMemo(() => rows.filter((r) => {
    const hay = `${r.client_name} ${r.contact_name ?? ""} ${r.invoice_ref ?? ""} ${
      r.lines.map((l) => l.member?.name ?? "").join(" ")}`.toLowerCase();
    return (!q || hay.includes(q.toLowerCase())) && (!pay || r.payment_status === pay)
      && (!out || r.payout_status === out);
  }), [rows, q, pay, out]);
  const open = rows.find((r) => r.id === openId) ?? null;

  if (rows.length === 0)
    return (
      <Card><CardContent className="p-6 text-sm text-muted-foreground">
        No won deals yet. When a deal is marked won, it appears here with the employee who
        chatted with the client and the employee who closed the meeting.
      </CardContent></Card>
    );

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        <Input className="min-w-0 flex-1 basis-56" placeholder="Search client, employee or invoice"
               aria-label="Search" value={q} onChange={(e) => setQ(e.target.value)} />
        <NativeSelect className="w-auto" aria-label="Client payment" value={pay}
                      onChange={(e) => setPay(e.target.value)}>
          <option value="">All payment statuses</option>
          {Object.entries(PAYMENT_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </NativeSelect>
        <NativeSelect className="w-auto" aria-label="Commission payout" value={out}
                      onChange={(e) => setOut(e.target.value)}>
          <option value="">All payout statuses</option>
          {Object.entries(PAYOUT_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </NativeSelect>
      </div>
      <div className="overflow-x-auto rounded border border-border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Client</TableHead>
              <TableHead>Chatted (setter)</TableHead>
              <TableHead>Closed meeting (closer)</TableHead>
              <TableHead>Closed on</TableHead>
              <TableHead className="text-right">Deal value</TableHead>
              <TableHead>Client payment</TableHead>
              <TableHead className="text-right">Received</TableHead>
              <TableHead className="text-right">Commission</TableHead>
              <TableHead>Payout</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {shown.map((r) => {
              const total = r.lines.reduce((a, l) => a + l.total_cents, 0);
              return (
                <TableRow key={r.id} className="cursor-pointer" tabIndex={0}
                          onClick={() => setOpenId(r.id)}
                          onKeyDown={(e) => { if (e.key === "Enter") setOpenId(r.id); }}>
                  <TableCell>
                    <div className="font-medium">{r.client_name}</div>
                    <div className="text-xs text-muted-foreground">
                      {[r.invoice_ref, r.contact_name].filter(Boolean).join(" · ") || r.deal_name}
                    </div>
                  </TableCell>
                  <TableCell><Person l={line(r, "setter")} /></TableCell>
                  <TableCell><Person l={line(r, "closer")} /></TableCell>
                  <TableCell className="whitespace-nowrap">{fmtDate(r.close_date)}</TableCell>
                  <TableCell className="text-right tabular-nums">{usd(r.value_cents, r.currency)}</TableCell>
                  <TableCell>
                    <Badge tone={PAYMENT_TONE[r.payment_status]}>{PAYMENT_LABEL[r.payment_status]}</Badge>
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{usd(r.received_cents, r.currency)}</TableCell>
                  <TableCell className="text-right tabular-nums">{usd(total, r.currency)}</TableCell>
                  <TableCell>
                    <Badge tone={PAYOUT_TONE[r.payout_status]}>{PAYOUT_LABEL[r.payout_status]}</Badge>
                  </TableCell>
                </TableRow>
              );
            })}
            {shown.length === 0 && (
              <TableRow><TableCell colSpan={9} className="py-6 text-center text-muted-foreground">
                No clients match these filters.
              </TableCell></TableRow>
            )}
          </TableBody>
        </Table>
      </div>
      {open && <RecordModal record={open} canManage={canManage} onClose={() => setOpenId(null)} />}
    </div>
  );
}

function RecordModal({ record: r, canManage, onClose }: {
  record: CommissionRecord; canManage: boolean; onClose: () => void;
}) {
  const qc = useQueryClient();
  const fail = useFail();
  const toast = useToast();
  const team = useQuery({ queryKey: ["commissions-team"], queryFn: getTeam, enabled: canManage });
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["commissions-ledger"] });
    qc.invalidateQueries({ queryKey: ["commissions-team"] });
  };
  const assign = useMutation({
    mutationFn: (body: Parameters<typeof updateRecord>[1]) => updateRecord(r.id, body),
    onSuccess: () => { refresh(); toast("Saved", "success"); }, onError: fail,
  });
  const [amount, setAmount] = useState("");
  const [received, setReceived] = useState(today());
  const [ref, setRef] = useState("");
  const pay = useMutation({
    mutationFn: () => {
      const cents = toCents(amount);
      if (cents === null) throw new Error("Enter the amount the client sent, for example 6000.");
      return addPayment(r.id, { amount_cents: cents, received_on: received, reference: ref || null });
    },
    onSuccess: () => { setAmount(""); setRef(""); refresh(); toast("Payment recorded", "success"); },
    onError: fail,
  });
  const payout = useMutation({
    mutationFn: (role: "setter" | "closer") => addPayout(r.id, { role, paid_on: today() }),
    onSuccess: () => { refresh(); toast("Payout recorded", "success"); }, onError: fail,
  });
  const undoPayment = useMutation({
    mutationFn: (id: string) => removePayment(r.id, id), onSuccess: refresh, onError: fail,
  });
  const undoPayout = useMutation({
    mutationFn: (id: string) => removePayout(r.id, id), onSuccess: refresh, onError: fail,
  });
  const active = (team.data?.items ?? []).filter((m) => m.active);

  return (
    <Modal open onClose={onClose} title={r.client_name} className="max-w-2xl">
      <div className="space-y-5 text-sm">
        <div className="flex flex-wrap gap-2">
          <Badge tone={PAYMENT_TONE[r.payment_status]}>{PAYMENT_LABEL[r.payment_status]}</Badge>
          <Badge tone={PAYOUT_TONE[r.payout_status]}>{PAYOUT_LABEL[r.payout_status]}</Badge>
        </div>
        <dl className="grid grid-cols-2 gap-3">
          <Field k="Contact" v={[r.contact_name, r.contact_email].filter(Boolean).join(" · ") || "—"} />
          <Field k="Deal" v={r.deal_name} />
          <Field k="Deal value" v={usd(r.value_cents, r.currency)} />
          <Field k="Received" v={usd(r.received_cents, r.currency)} />
          <Field k="Balance due" v={usd(r.balance_cents, r.currency)} />
          <Field k="Closed on" v={fmtDate(r.close_date)} />
          <Field k="Invoice" v={r.invoice_ref ?? "—"} />
          <Field k="Due date" v={fmtDate(r.due_date)} />
        </dl>

        <section className="space-y-2">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            Commission
          </h3>
          {r.lines.map((l) => (
            <div key={l.role} className="space-y-2 rounded border border-border p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="font-medium">
                    {l.role === "setter" ? "Chatted with the client" : "Closed the meeting"} ·{" "}
                    {pct(l.rate_bp)}
                  </div>
                  <div className="text-xs text-muted-foreground">
                    {l.member ? `${l.member.name}${
                      (l.role === "setter" ? r.setter_source : r.closer_source)
                        ? ` — ${SOURCE_LABEL[(l.role === "setter" ? r.setter_source : r.closer_source) as string] ?? ""}`
                        : ""}` : "No employee assigned"}
                  </div>
                </div>
                <Badge tone={PAYOUT_TONE[l.status]}>{PAYOUT_LABEL[l.status]}</Badge>
              </div>
              <dl className="grid grid-cols-4 gap-2 text-xs">
                <Field k="Total" v={usd(l.total_cents, r.currency)} />
                <Field k="Earned" v={usd(l.earned_cents, r.currency)} />
                <Field k="Sent" v={usd(l.paid_cents, r.currency)} />
                <Field k="Owed now" v={usd(l.owed_cents, r.currency)} />
              </dl>
              {canManage && (
                <div className="flex flex-wrap items-end gap-2">
                  <div className="min-w-0 flex-1">
                    <Label htmlFor={`assign-${l.role}`}>Employee</Label>
                    <NativeSelect id={`assign-${l.role}`} value={l.member?.id ?? ""}
                                  disabled={l.paid_cents > 0 || assign.isPending}
                                  onChange={(e) => assign.mutate({
                                    [`${l.role}_member_id`]: e.target.value || null })}>
                      <option value="">Not assigned</option>
                      {active.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
                      {l.member && !active.some((m) => m.id === l.member!.id) && (
                        <option value={l.member.id}>{l.member.name}</option>
                      )}
                    </NativeSelect>
                  </div>
                  <Button size="sm" disabled={l.owed_cents === 0 || !l.member || payout.isPending}
                          onClick={() => payout.mutate(l.role)}>
                    Mark {usd(l.owed_cents, r.currency)} as sent
                  </Button>
                </div>
              )}
            </div>
          ))}
        </section>

        {canManage && r.balance_cents > 0 && (
          <section className="space-y-2">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              Record a bank transfer from the client
            </h3>
            <form className="grid grid-cols-1 gap-2 sm:grid-cols-4"
                  onSubmit={(e) => { e.preventDefault(); pay.mutate(); }}>
              <div><Label htmlFor="pay-amount">Amount ({r.currency})</Label>
                <Input id="pay-amount" inputMode="decimal" placeholder={String(r.balance_cents / 100)}
                       value={amount} onChange={(e) => setAmount(e.target.value)} /></div>
              <div><Label htmlFor="pay-date">Received on</Label>
                <Input id="pay-date" type="date" value={received}
                       onChange={(e) => setReceived(e.target.value)} /></div>
              <div><Label htmlFor="pay-ref">Bank reference</Label>
                <Input id="pay-ref" value={ref} onChange={(e) => setRef(e.target.value)} /></div>
              <div className="flex items-end">
                <Button type="submit" className="w-full" disabled={pay.isPending}>Record payment</Button>
              </div>
            </form>
          </section>
        )}

        {canManage && <DetailsForm record={r} onSave={(b) => assign.mutate(b)} />}

        <section className="space-y-2">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">History</h3>
          {r.payments.length === 0 && r.payouts.length === 0 && (
            <p className="text-muted-foreground">No payments recorded yet.</p>
          )}
          <ul className="space-y-1">
            {r.payments.map((p) => (
              <li key={p.id} className="flex items-center justify-between gap-2">
                <span>{fmtDate(p.received_on)} · Client paid {usd(p.amount_cents, r.currency)}
                  {p.reference ? ` (${p.reference})` : ""}</span>
                {canManage && <Button variant="ghost" size="sm"
                  onClick={() => undoPayment.mutate(p.id)}>Remove</Button>}
              </li>
            ))}
            {r.payouts.map((p) => (
              <li key={p.id} className="flex items-center justify-between gap-2">
                <span>{fmtDate(p.paid_on)} · {usd(p.amount_cents, r.currency)} sent to{" "}
                  {line(r, p.role)?.member?.name ?? p.role}{p.method ? ` via ${p.method}` : ""}</span>
                {canManage && <Button variant="ghost" size="sm"
                  onClick={() => undoPayout.mutate(p.id)}>Remove</Button>}
              </li>
            ))}
          </ul>
        </section>
        {r.notes && !canManage && <p className="rounded bg-muted p-3">{r.notes}</p>}
      </div>
    </Modal>
  );
}

function DetailsForm({ record: r, onSave }: {
  record: CommissionRecord; onSave: (b: Parameters<typeof updateRecord>[1]) => void;
}) {
  const [invoice, setInvoice] = useState(r.invoice_ref ?? "");
  const [due, setDue] = useState(r.due_date ?? "");
  const [notes, setNotes] = useState(r.notes ?? "");
  return (
    <form className="grid grid-cols-1 gap-2 sm:grid-cols-3"
          onSubmit={(e) => { e.preventDefault();
            onSave({ invoice_ref: invoice || null, due_date: due || null, notes: notes || null }); }}>
      <div><Label htmlFor="inv">Invoice number</Label>
        <Input id="inv" value={invoice} onChange={(e) => setInvoice(e.target.value)} /></div>
      <div><Label htmlFor="due">Payment due</Label>
        <Input id="due" type="date" value={due} onChange={(e) => setDue(e.target.value)} /></div>
      <div className="sm:col-span-3"><Label htmlFor="notes">Notes</Label>
        <Input id="notes" value={notes} onChange={(e) => setNotes(e.target.value)} /></div>
      <div><Button type="submit" variant="outline" size="sm">Save details</Button></div>
    </form>
  );
}

function Field({ k, v }: { k: string; v: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-muted-foreground">{k}</dt>
      <dd className="break-words font-medium tabular-nums">{v}</dd>
    </div>
  );
}

// --------------------------------------------------------------------------
// Employees
// --------------------------------------------------------------------------

function TeamPanel() {
  const team = useQuery({ queryKey: ["commissions-team"], queryFn: getTeam });
  return (
    <AsyncState isLoading={team.isLoading} error={team.error}>
      {team.data && (
        <div className="space-y-4">
          {team.data.can_manage && <AddEmployee />}
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
            {team.data.items.map((m) => (
              <EmployeeCard key={m.id} m={m} canManage={team.data!.can_manage} />
            ))}
          </div>
          {team.data.can_manage && (
            <p className="text-xs text-muted-foreground">
              Everyone invited on the Team page is added here automatically at 10% for chatting
              and 15% for closing. Changing a rate applies to deals won after the change.
            </p>
          )}
        </div>
      )}
    </AsyncState>
  );
}

function AddEmployee() {
  const qc = useQueryClient();
  const fail = useFail();
  const toast = useToast();
  const [name, setName] = useState("");
  const [setter, setSetter] = useState("10");
  const [closer, setCloser] = useState("15");
  const [method, setMethod] = useState("");
  const add = useMutation({
    mutationFn: () => addMember({
      name, setter_rate_bp: Math.round(Number(setter) * 100),
      closer_rate_bp: Math.round(Number(closer) * 100), payout_method: method || null,
    }),
    onSuccess: () => {
      setName(""); setMethod("");
      qc.invalidateQueries({ queryKey: ["commissions-team"] });
      toast("Employee added", "success");
    },
    onError: fail,
  });
  return (
    <Card>
      <CardHeader><CardTitle className="text-base">Add an employee</CardTitle></CardHeader>
      <CardContent>
        <form className="grid grid-cols-1 gap-2 sm:grid-cols-5"
              onSubmit={(e) => { e.preventDefault(); add.mutate(); }}>
          <div className="sm:col-span-2"><Label htmlFor="emp-name">Name</Label>
            <Input id="emp-name" required value={name} onChange={(e) => setName(e.target.value)} /></div>
          <div><Label htmlFor="emp-setter">Chatting %</Label>
            <Input id="emp-setter" inputMode="decimal" value={setter}
                   onChange={(e) => setSetter(e.target.value)} /></div>
          <div><Label htmlFor="emp-closer">Closing %</Label>
            <Input id="emp-closer" inputMode="decimal" value={closer}
                   onChange={(e) => setCloser(e.target.value)} /></div>
          <div><Label htmlFor="emp-method">Paid by</Label>
            <Input id="emp-method" placeholder="Bank transfer" value={method}
                   onChange={(e) => setMethod(e.target.value)} /></div>
          <div><Button type="submit" disabled={add.isPending || !name.trim()}>Add employee</Button></div>
        </form>
      </CardContent>
    </Card>
  );
}

function EmployeeCard({ m, canManage }: { m: TeamMember; canManage: boolean }) {
  const qc = useQueryClient();
  const fail = useFail();
  const toggle = useMutation({
    mutationFn: () => updateMember(m.id, { active: !m.active }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["commissions-team"] }), onError: fail,
  });
  const toast = useToast();
  const [setter, setSetter] = useState(String(m.setter_rate_bp / 100));
  const [closer, setCloser] = useState(String(m.closer_rate_bp / 100));
  const save = useMutation({
    mutationFn: () => updateMember(m.id, {
      setter_rate_bp: Math.round(Number(setter) * 100),
      closer_rate_bp: Math.round(Number(closer) * 100),
    }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["commissions-team"] });
      toast("Rates saved for future deals", "success");
    },
    onError: fail,
  });
  const total = Math.max(m.total_cents, 1);
  return (
    <Card className={m.active ? "" : "opacity-60"}>
      <CardContent className="space-y-3 p-4">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <div className="truncate font-medium">{m.name}</div>
            <div className="text-xs text-muted-foreground">
              Chatting {pct(m.setter_rate_bp)} · Closing {pct(m.closer_rate_bp)}
              {m.payout_method ? ` · ${m.payout_method}` : ""}
            </div>
          </div>
          {!m.active && <Badge>Inactive</Badge>}
        </div>
        <div className="flex h-2 overflow-hidden rounded bg-muted" aria-hidden>
          <span className="bg-success" style={{ width: `${(m.paid_cents / total) * 100}%` }} />
          <span className="bg-warning" style={{ width: `${(m.owed_cents / total) * 100}%` }} />
        </div>
        <dl className="space-y-1 text-sm">
          <Row k="Clients" v={String(m.deals)} />
          <Row k="Sent" v={usd(m.paid_cents)} />
          <Row k="Owed now" v={usd(m.owed_cents)} strong />
          <Row k="Waiting on client payment" v={usd(m.awaiting_client_cents)} />
          <Row k="Lifetime commission" v={usd(m.total_cents)} />
        </dl>
        {canManage && (
          <form className="flex flex-wrap items-end gap-2"
                onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
            <div className="w-20"><Label htmlFor={`s-${m.id}`}>Chat %</Label>
              <Input id={`s-${m.id}`} inputMode="decimal" value={setter}
                     onChange={(e) => setSetter(e.target.value)} /></div>
            <div className="w-20"><Label htmlFor={`c-${m.id}`}>Close %</Label>
              <Input id={`c-${m.id}`} inputMode="decimal" value={closer}
                     onChange={(e) => setCloser(e.target.value)} /></div>
            <Button type="submit" variant="outline" size="sm" disabled={save.isPending}>
              Save rates
            </Button>
            <Button type="button" variant="ghost" size="sm" disabled={toggle.isPending}
                    onClick={() => toggle.mutate()}>
              {m.active ? "Deactivate" : "Reactivate"}
            </Button>
          </form>
        )}
      </CardContent>
    </Card>
  );
}

function Row({ k, v, strong }: { k: string; v: string; strong?: boolean }) {
  return (
    <div className="flex justify-between gap-2">
      <dt className="text-muted-foreground">{k}</dt>
      <dd className={`tabular-nums ${strong ? "font-semibold text-warning" : ""}`}>{v}</dd>
    </div>
  );
}
