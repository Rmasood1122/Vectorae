"use client";
/** Admin > Clients: every client workspace with its booked-meeting counts and
 *  payment status (GET /admin/clients). A row opens the client's dashboard at
 *  /admin/clients/detail?id=<client> (a query parameter, not /[id]: the
 *  frontend is a static export, see /leads/detail). */
import { useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { adminApi } from "@/lib/api/admin";
import { Input } from "@/components/ui/input";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import { PaymentStatusBadge, formatDate, formatMoney } from "@/components/admin/clientStatus";

export default function AdminClientsPage() {
  const [search, setSearch] = useState("");
  const [includeArchived, setIncludeArchived] = useState(false);
  const { data: clients = [], isLoading, isError } = useQuery({
    queryKey: ["admin", "clients", includeArchived],
    queryFn: () => adminApi.listClients(includeArchived),
  });

  const needle = search.trim().toLowerCase();
  const filtered = clients.filter((c) => !needle
    || c.name.toLowerCase().includes(needle)
    || (c.agency_email ?? "").toLowerCase().includes(needle));
  const needsAction = clients.filter((c) =>
    ["overdue", "awaiting_payment", "needs_invoice"].includes(c.payment.status)).length;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold">Clients</h1>
          <p className="text-sm text-muted-foreground">
            Booked meetings and payment status for each client.
            {needsAction > 0 && ` ${needsAction} need an invoice or a payment follow-up.`}
          </p>
        </div>
        <div className="flex items-center gap-3">
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={includeArchived}
                   onChange={(e) => setIncludeArchived(e.target.checked)} />
            Show archived
          </label>
          <Input placeholder="Filter by client or agency…" value={search}
                 onChange={(e) => setSearch(e.target.value)} className="w-64" />
        </div>
      </div>

      {isLoading ? (
        <div className="text-muted-foreground">Loading…</div>
      ) : isError ? (
        <div className="text-destructive">Could not load clients.</div>
      ) : filtered.length === 0 ? (
        <div className="text-muted-foreground">No clients yet.</div>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Client</TableHead>
              <TableHead className="text-right">Booked</TableHead>
              <TableHead className="text-right">Completed</TableHead>
              <TableHead className="text-right">Cancelled</TableHead>
              <TableHead className="text-right">No-show</TableHead>
              <TableHead>Payment</TableHead>
              <TableHead className="text-right">Outstanding</TableHead>
              <TableHead>Last invoice</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {filtered.map((c) => (
              <TableRow key={c.id}>
                <TableCell className="font-medium">
                  <Link href={`/admin/clients/detail?id=${c.id}`} className="hover:underline">
                    {c.name}
                  </Link>
                  <div className="text-xs text-muted-foreground">
                    {c.agency_email ?? "—"}{c.status !== "active" ? ` · ${c.status}` : ""}
                  </div>
                </TableCell>
                <TableCell className="text-right font-semibold">{c.meetings.total_booked}</TableCell>
                <TableCell className="text-right">{c.meetings.completed}</TableCell>
                <TableCell className="text-right">{c.meetings.cancelled}</TableCell>
                <TableCell className="text-right">{c.meetings.no_show}</TableCell>
                <TableCell>
                  <PaymentStatusBadge status={c.payment.status} label={c.payment.label} />
                  {c.payment.months_to_invoice.length > 0 && (
                    <div className="text-xs text-muted-foreground mt-1">
                      To invoice: {c.payment.months_to_invoice.map((m) => m.period).join(", ")}
                    </div>
                  )}
                </TableCell>
                <TableCell className="text-right">
                  {formatMoney(c.payment.outstanding_cents, c.currency)}
                </TableCell>
                <TableCell className="text-sm">
                  {c.payment.last_invoice ? (
                    <>
                      <div>{c.payment.last_invoice.period} · {c.payment.last_invoice.status}</div>
                      <div className="text-xs text-muted-foreground">
                        {c.payment.last_invoice.paid_at
                          ? `Paid ${formatDate(c.payment.last_invoice.paid_at)}`
                          : `Issued ${formatDate(c.payment.last_invoice.issued_at)}`}
                      </div>
                    </>
                  ) : "—"}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </div>
  );
}
