"use client";
/** Admin > Clients > one client: `/admin/clients/detail?id=<client>`.
 *
 * Totals (booked / completed / cancelled / no-show), payment status, every
 * booked meeting with the prospect's name, email, time and status, and the
 * client's invoices: record one as issued, mark it paid, or void it.
 * Query parameter rather than /[id] because the frontend is a static export
 * (see /leads/detail). */
import { useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { toast } from "sonner";

import {
  adminApi,
  type ClientMeetingStatus,
  type IssueInvoiceBody,
  type MonthToInvoice,
} from "@/lib/api/admin";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import {
  MEETING_STATUS_LABELS, MeetingStatusBadge, PaymentStatusBadge,
  formatDate, formatDateTime, formatMoney,
} from "@/components/admin/clientStatus";

const SOURCE_LABELS: Record<string, string> = {
  calendar: "Booking page",
  manual: "Added by hand",
  calendly: "Calendly",
};

function Stat({ label, value, hint }: { label: string; value: React.ReactNode; hint?: string }) {
  return (
    <Card>
      <CardContent className="p-4">
        <div className="text-xs uppercase tracking-wide text-muted-foreground">{label}</div>
        <div className="text-2xl font-bold mt-1">{value}</div>
        {hint && <div className="text-xs text-muted-foreground mt-1">{hint}</div>}
      </CardContent>
    </Card>
  );
}

interface InvoiceDraft {
  period: string;
  amount: string;
  meetings: string;
  reference: string;
  due: string;
}

function draftFrom(month?: MonthToInvoice): InvoiceDraft {
  return {
    period: month?.period ?? "",
    amount: month ? (month.suggested_amount_cents / 100).toFixed(2) : "",
    meetings: month ? String(month.billable_meetings) : "",
    reference: "",
    due: "",
  };
}

export default function AdminClientDetailPage() {
  const params = useSearchParams();
  const clientId = params.get("id") ?? "";
  const [statusFilter, setStatusFilter] = useState<ClientMeetingStatus | "">("");
  const [draft, setDraft] = useState<InvoiceDraft | null>(null);
  const qc = useQueryClient();

  const { data, isLoading, isError } = useQuery({
    queryKey: ["admin", "client", clientId, statusFilter],
    queryFn: () => adminApi.getClient(clientId, statusFilter || undefined),
    enabled: Boolean(clientId),
  });

  const refresh = () => qc.invalidateQueries({ queryKey: ["admin"] });
  const onError = (err: unknown) =>
    toast.error(err instanceof Error ? err.message : "Action failed");

  const issue = useMutation({
    mutationFn: (body: IssueInvoiceBody) => adminApi.issueClientInvoice(clientId, body),
    onSuccess: () => { setDraft(null); refresh(); toast.success("Invoice recorded"); },
    onError,
  });
  const markPaid = useMutation({
    mutationFn: (invoiceId: string) => adminApi.markClientInvoicePaid(clientId, invoiceId),
    onSuccess: () => { refresh(); toast.success("Marked as paid"); },
    onError,
  });
  const voidInvoice = useMutation({
    mutationFn: ({ id, note }: { id: string; note: string }) =>
      adminApi.voidClientInvoice(clientId, id, note),
    onSuccess: () => { refresh(); toast.success("Invoice voided"); },
    onError,
  });

  if (!clientId) return <div className="text-muted-foreground">No client selected.</div>;
  if (isLoading) return <div className="text-muted-foreground">Loading…</div>;
  if (isError || !data) return <div className="text-destructive">Could not load this client.</div>;

  const { meetings, payment } = data;
  // The server's clock at read time: "awaiting outcome" is judged against the
  // same instant the payment status was computed at.
  const now = new Date(data.generated_at).getTime();

  const submitDraft = () => {
    if (!draft) return;
    const amount = Math.round(parseFloat(draft.amount) * 100);
    if (!/^\d{4}-\d{2}$/.test(draft.period) || !(amount > 0)) {
      toast.error("Enter a month (YYYY-MM) and an amount above 0");
      return;
    }
    issue.mutate({
      period: draft.period,
      amount_cents: amount,
      ...(draft.meetings !== "" ? { meetings_count: parseInt(draft.meetings, 10) } : {}),
      ...(draft.reference.trim() ? { reference: draft.reference.trim() } : {}),
      ...(draft.due ? { due_at: new Date(`${draft.due}T23:59:59`).toISOString() } : {}),
    });
  };

  return (
    <div className="space-y-6">
      <div>
        <Link href="/admin/clients"
              className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:underline">
          <ArrowLeft className="w-4 h-4" /> All clients
        </Link>
        <div className="flex flex-wrap items-center gap-3 mt-2">
          <h1 className="text-2xl font-bold">{data.name}</h1>
          <PaymentStatusBadge status={payment.status} label={payment.label} />
        </div>
        <p className="text-sm text-muted-foreground">
          Agency: {data.agency_email ?? "—"} · Billing: {data.billing_email ?? "—"}
          {data.billing_reference ? ` (${data.billing_reference})` : ""} ·{" "}
          {formatMoney(data.per_meeting_fee_cents, data.currency)} per meeting
          {data.monthly_fee_cents > 0 &&
            ` + ${formatMoney(data.monthly_fee_cents, data.currency)} / month`}
        </p>
      </div>

      {/* Client meeting overview */}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        <Stat label="Total booked" value={meetings.total_booked} />
        <Stat label="Completed" value={meetings.completed} />
        <Stat label="Cancelled" value={meetings.cancelled} />
        <Stat label="No-show" value={meetings.no_show} />
        <Stat label="Booked, not yet held" value={meetings.booked}
              hint="Includes past meetings nobody has marked yet" />
      </div>

      {/* Payment status */}
      <Card>
        <CardHeader><CardTitle>Payment status</CardTitle></CardHeader>
        <CardContent className="space-y-4">
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-sm">
            <div><div className="text-muted-foreground">Invoiced (charged)</div>
              <div className="font-semibold">{formatMoney(payment.invoiced_cents, payment.currency)}</div></div>
            <div><div className="text-muted-foreground">Payment received</div>
              <div className="font-semibold">{formatMoney(payment.paid_cents, payment.currency)}</div></div>
            <div><div className="text-muted-foreground">Outstanding</div>
              <div className="font-semibold">{formatMoney(payment.outstanding_cents, payment.currency)}</div></div>
            <div><div className="text-muted-foreground">Unpaid / overdue invoices</div>
              <div className="font-semibold">{payment.unpaid_invoices} / {payment.overdue_invoices}</div></div>
          </div>

          {payment.months_to_invoice.length > 0 && (
            <div>
              <h3 className="text-sm font-semibold mb-2">Months that still need an invoice</h3>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Month</TableHead>
                    <TableHead className="text-right">Billable meetings</TableHead>
                    <TableHead className="text-right">Suggested amount</TableHead>
                    <TableHead />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {payment.months_to_invoice.map((m) => (
                    <TableRow key={m.period}>
                      <TableCell>{m.period}</TableCell>
                      <TableCell className="text-right">{m.billable_meetings}</TableCell>
                      <TableCell className="text-right">
                        {formatMoney(m.suggested_amount_cents, m.currency)}
                      </TableCell>
                      <TableCell className="text-right">
                        <Button size="sm" onClick={() => setDraft(draftFrom(m))}>
                          Record invoice
                        </Button>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
              <p className="text-xs text-muted-foreground mt-1">
                Suggested = monthly fee + per-meeting fee × meetings booked or completed that
                month. Cancelled meetings and no-shows are not counted.
              </p>
            </div>
          )}

          {draft ? (
            <div className="rounded border p-3 space-y-3">
              <h3 className="text-sm font-semibold">Record an issued invoice</h3>
              <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
                <label className="text-xs">Month (YYYY-MM)
                  <Input value={draft.period} placeholder="2026-08"
                         onChange={(e) => setDraft({ ...draft, period: e.target.value })} /></label>
                <label className="text-xs">Amount ({data.currency})
                  <Input value={draft.amount} inputMode="decimal"
                         onChange={(e) => setDraft({ ...draft, amount: e.target.value })} /></label>
                <label className="text-xs">Meetings charged
                  <Input value={draft.meetings} inputMode="numeric"
                         onChange={(e) => setDraft({ ...draft, meetings: e.target.value })} /></label>
                <label className="text-xs">Invoice number
                  <Input value={draft.reference}
                         onChange={(e) => setDraft({ ...draft, reference: e.target.value })} /></label>
                <label className="text-xs">Due date
                  <Input type="date" value={draft.due}
                         onChange={(e) => setDraft({ ...draft, due: e.target.value })} /></label>
              </div>
              <div className="flex gap-2">
                <Button size="sm" onClick={submitDraft} disabled={issue.isPending}>Save</Button>
                <Button size="sm" variant="outline" onClick={() => setDraft(null)}>Cancel</Button>
              </div>
            </div>
          ) : (
            <Button size="sm" variant="outline" onClick={() => setDraft(draftFrom())}>
              Record an invoice for another month
            </Button>
          )}

          <div>
            <h3 className="text-sm font-semibold mb-2">Invoices</h3>
            {data.invoices.length === 0 ? (
              <div className="text-sm text-muted-foreground">No invoices recorded yet.</div>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Month</TableHead>
                    <TableHead>Invoice #</TableHead>
                    <TableHead className="text-right">Amount</TableHead>
                    <TableHead>Charged (issued)</TableHead>
                    <TableHead>Due</TableHead>
                    <TableHead>Payment received</TableHead>
                    <TableHead />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.invoices.map((inv) => (
                    <TableRow key={inv.id} className={inv.status === "void" ? "opacity-50" : ""}>
                      <TableCell>{inv.period}</TableCell>
                      <TableCell>{inv.reference ?? "—"}</TableCell>
                      <TableCell className="text-right">
                        {formatMoney(inv.amount_cents, inv.currency)}
                      </TableCell>
                      <TableCell>{formatDate(inv.issued_at)}</TableCell>
                      <TableCell className={inv.overdue ? "text-destructive font-medium" : ""}>
                        {formatDate(inv.due_at)}{inv.overdue ? " (overdue)" : ""}
                      </TableCell>
                      <TableCell>
                        {inv.status === "paid" ? `Yes, ${formatDate(inv.paid_at)}`
                          : inv.status === "void" ? "Void" : "Not yet"}
                      </TableCell>
                      <TableCell className="text-right space-x-2 whitespace-nowrap">
                        {inv.status === "issued" && (
                          <>
                            <Button size="sm" disabled={markPaid.isPending}
                                    onClick={() => markPaid.mutate(inv.id)}>
                              Mark paid
                            </Button>
                            <Button size="sm" variant="outline" disabled={voidInvoice.isPending}
                                    onClick={() => {
                                      const note = window.prompt("Why is this invoice being voided?");
                                      if (note && note.trim()) voidInvoice.mutate({ id: inv.id, note });
                                    }}>
                              Void
                            </Button>
                          </>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </div>
        </CardContent>
      </Card>

      {/* Meeting details */}
      <Card>
        <CardHeader className="flex flex-row items-center justify-between gap-3">
          <CardTitle>Booked meetings</CardTitle>
          <NativeSelect aria-label="Filter by status" className="w-48" value={statusFilter}
                        onChange={(e) => setStatusFilter(e.target.value as ClientMeetingStatus | "")}>
            <option value="">All statuses</option>
            {(Object.keys(MEETING_STATUS_LABELS) as ClientMeetingStatus[]).map((s) => (
              <option key={s} value={s}>{MEETING_STATUS_LABELS[s]}</option>
            ))}
          </NativeSelect>
        </CardHeader>
        <CardContent>
          {data.meeting_rows.length === 0 ? (
            <div className="text-sm text-muted-foreground">No meetings.</div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Prospect</TableHead>
                  <TableHead>Email</TableHead>
                  <TableHead>Date and time</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Source</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.meeting_rows.map((row) => {
                  const awaiting = row.status === "booked" && row.start_at
                    && new Date(row.start_at).getTime() < now;
                  return (
                    <TableRow key={row.id}>
                      <TableCell className="font-medium">
                        {row.prospect_name ?? "—"}
                        {row.company && (
                          <div className="text-xs text-muted-foreground">{row.company}</div>
                        )}
                      </TableCell>
                      <TableCell>{row.prospect_email ?? "—"}</TableCell>
                      <TableCell>
                        {row.start_at ? formatDateTime(row.start_at) : (
                          <span className="text-muted-foreground">
                            Time not known (booked {formatDate(row.booked_at)})
                          </span>
                        )}
                      </TableCell>
                      <TableCell>
                        <MeetingStatusBadge status={row.status} />
                        {awaiting && (
                          <div className="text-xs text-muted-foreground mt-1">Awaiting outcome</div>
                        )}
                      </TableCell>
                      <TableCell className="text-sm text-muted-foreground">
                        {SOURCE_LABELS[row.source] ?? row.source}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
