"use client";

/** Admin > Sales sub-navigation: Overview / Customers / Sales team. */

import Link from "next/link";
import { usePathname } from "next/navigation";
import { cn } from "@/lib/utils";
import { usd } from "@/lib/api/commissions";
import { LINE_LABEL, STATUS_LABEL, type LineStatus } from "@/lib/api/adminSales";
import { Badge } from "@/components/ui/badge";

const LINKS = [
  { href: "/admin/sales", label: "Overview" },
  { href: "/admin/sales/customers", label: "Customers" },
  { href: "/admin/sales/team", label: "Sales team" },
];

export function SalesNav() {
  const path = (usePathname() ?? "").replace(/\/$/, "");
  return (
    <nav aria-label="Sales" className="flex gap-1 rounded-lg bg-muted p-1 text-sm w-fit">
      {LINKS.map((l) => {
        const active = l.href === "/admin/sales" ? path === l.href : path.startsWith(l.href);
        return (
          <Link key={l.href} href={l.href} aria-current={active ? "page" : undefined}
                className={cn("rounded-md px-3 py-1.5",
                              active ? "bg-card font-medium shadow-sm" : "text-muted-foreground")}>
            {l.label}
          </Link>
        );
      })}
    </nav>
  );
}

const STATUS_TONE: Record<string, "success" | "warning" | "destructive" | "accent" | "default"> = {
  active: "success", trialing: "accent", past_due: "destructive", cancelling: "warning",
  canceled: "default", no_plan: "default",
};

export function CustomerStatusBadge({ status }: { status: string }) {
  return <Badge tone={STATUS_TONE[status] ?? "default"}>{STATUS_LABEL[status] ?? status}</Badge>;
}

const LINE_TONE: Record<LineStatus, "success" | "warning" | "destructive" | "default"> = {
  paid: "success", unpaid: "warning", needs_assignment: "destructive",
  awaiting_first_payment: "default",
};

export function LineBadge({ status }: { status: LineStatus }) {
  return <Badge tone={LINE_TONE[status]}>{LINE_LABEL[status]}</Badge>;
}

export function Money({ cents }: { cents: number | null | undefined }) {
  return <span className="tabular-nums">{cents == null ? "—" : usd(cents)}</span>;
}

export const fmtDate = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" })
      : "—";

export const planName = (plan: string | null | undefined) =>
  !plan ? "—" : plan === "pay_per_meeting" ? "Pay per meeting"
    : plan.charAt(0).toUpperCase() + plan.slice(1);
