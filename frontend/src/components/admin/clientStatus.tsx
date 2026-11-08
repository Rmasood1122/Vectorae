/** Shared display helpers for Admin > Clients (overview + per-client dashboard). */
import { Badge } from "@/components/ui/badge";
import type { ClientMeetingStatus, ClientPaymentStatus } from "@/lib/api/admin";

export function formatMoney(cents: number, currency: string): string {
  try {
    return new Intl.NumberFormat(undefined, { style: "currency", currency })
      .format(cents / 100);
  } catch {
    return `${(cents / 100).toFixed(2)} ${currency}`;
  }
}

export function formatDateTime(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString(undefined,
    { dateStyle: "medium", timeStyle: "short" }) : "—";
}

export function formatDate(iso: string | null): string {
  return iso ? new Date(iso).toLocaleDateString(undefined, { dateStyle: "medium" }) : "—";
}

export const MEETING_STATUS_LABELS: Record<ClientMeetingStatus, string> = {
  booked: "Booked",
  completed: "Completed",
  cancelled: "Cancelled",
  no_show: "No-show",
};

const MEETING_TONES: Record<ClientMeetingStatus, "accent" | "success" | "destructive" | "warning"> = {
  booked: "accent",
  completed: "success",
  cancelled: "destructive",
  no_show: "warning",
};

export function MeetingStatusBadge({ status }: { status: ClientMeetingStatus }) {
  return <Badge tone={MEETING_TONES[status]}>{MEETING_STATUS_LABELS[status]}</Badge>;
}

const PAYMENT_TONES: Record<ClientPaymentStatus, "destructive" | "warning" | "success" | "default"> = {
  overdue: "destructive",
  awaiting_payment: "warning",
  needs_invoice: "warning",
  paid: "success",
  nothing_to_bill: "default",
};

export function PaymentStatusBadge({ status, label }: { status: ClientPaymentStatus; label: string }) {
  return <Badge tone={PAYMENT_TONES[status]}>{label}</Badge>;
}
