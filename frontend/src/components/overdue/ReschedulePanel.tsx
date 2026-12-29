"use client";

/** When the selected emails go back in the queue, in words before the button. */

import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { useToast } from "@/components/ui/toast";
import { Alert, TAP, count, errorText, num } from "@/components/why/parts";
import { MAX_RESCHEDULE, overdueApi, type RescheduleResult } from "@/lib/api/overdueMessages";
import { dayAndTime, fromLocalInput, localZone, nextFullHour, toLocalInput, toOffsetIso } from "@/lib/localTime";

/** Everything that counts late mail or says when the next email goes. */
const COUNTS_LATE_MAIL = [
  "overdue-messages", "analytics", "sending-now", "send-diagnostics", "doctor", "why", "ui-home",
];
const MAX_SPACING = 120;

const movedText = ({ rescheduled, first_at, last_at }: RescheduleResult) => {
  if (rescheduled === 0) return "No emails were moved.";
  const times = [first_at, last_at].map((iso) => (iso ? dayAndTime(new Date(iso)) : null));
  const moved = `Moved ${count(rescheduled, "email")}.`;
  if (!times[0]) return moved;
  if (rescheduled === 1 || !times[1]) return `${moved} It goes at ${times[0]} at the earliest.`;
  return `${moved} First goes at ${times[0]}, last at ${times[1]}, at the earliest.`;
};

export function ResultLine({ result }: { result: RescheduleResult }) {
  const ref = useRef<HTMLDivElement>(null);
  // The button that was pressed is disabled now, so focus would be lost.
  useEffect(() => { ref.current?.focus(); }, [result]);
  const { rescheduled, skipped, remaining } = result;
  return (
    <div ref={ref} tabIndex={-1}
         className="space-y-1 rounded border border-border bg-card p-4 text-sm text-card-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
      <p className="font-medium">{movedText(result)}</p>
      {skipped > 0 && <p>{num(skipped)} had already gone out or {skipped === 1 ? "was" : "were"} moved, so nothing changed for {skipped === 1 ? "it" : "them"}.</p>}
      {remaining > 0 && <p>{count(remaining, "email is", "emails are")} still late. Select them to move them too.</p>}
      {rescheduled > 0 && <p className="text-muted-foreground">Every sending check still applies, so an email can go later than this.</p>}
    </div>
  );
}

export function ReschedulePanel({ ids, all, total, strategyId, onDone }: {
  ids: ReadonlySet<string>;
  all: boolean;
  total: number;
  strategyId?: string;
  onDone: (result: RescheduleResult) => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const [start, setStart] = useState(() => toLocalInput(nextFullHour(new Date())));
  const [spacing, setSpacing] = useState("2");
  // A page left open must notice that the time it shows has passed.
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 30_000);
    return () => clearInterval(timer);
  }, []);

  const sending = useRef(false);
  const work = useMutation({
    mutationFn: overdueApi.reschedule,
    onSuccess: async (result) => {
      toast(movedText(result), result.rescheduled > 0 ? "success" : "info");
      setStart(toLocalInput(nextFullHour(new Date())));
      onDone(result);
      await Promise.all(COUNTS_LATE_MAIL.map((key) => client.invalidateQueries({ queryKey: [key] })));
    },
    onSettled: () => { sending.current = false; },
  });

  const at = fromLocalInput(start);
  const minutes = /^\d+$/.test(spacing.trim()) ? Number(spacing) : NaN;
  const startError = !at ? "Pick a date and a time." : at <= now ? "This time has passed. Pick a later one." : null;
  const spacingError = minutes >= 1 && minutes <= MAX_SPACING ? null : `Type a whole number from 1 to ${MAX_SPACING}.`;
  const selected = all ? total : ids.size;
  const moving = Math.min(selected, MAX_RESCHEDULE);
  const ready = moving > 0 && at !== null && !startError && !spacingError;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!at || !ready || sending.current) return;
    if (at <= new Date()) { setNow(new Date()); return; }
    sending.current = true;
    work.mutate({
      message_ids: all ? null : [...ids], all_overdue: all, strategy_id: strategyId ?? null,
      start_at: toOffsetIso(at), spacing_minutes: minutes,
    });
  };

  let preview = "Select at least one email.";
  if (moving > 0) preview = "Fix the marked field to see the new times.";
  if (ready) {
    const last = new Date(at.getTime() + (moving - 1) * minutes * 60_000);
    preview = moving === 1
      ? `1 email, at ${dayAndTime(at)}`
      : `${num(moving)} emails, from ${dayAndTime(at)} to ${dayAndTime(last)}`;
    preview += ` (${localZone()} time).`;
  }

  return (
    <form id="new-time" onSubmit={submit} noValidate aria-labelledby="new-time-title"
          className="mb-16 scroll-mt-20 space-y-4 rounded border border-border bg-card p-4 text-card-foreground lg:sticky lg:mb-0 lg:top-20">
      <h2 id="new-time-title" className="font-semibold">New time</h2>
      <div className="space-y-1">
        <Label htmlFor="overdue-start">Start</Label>
        <Input id="overdue-start" type="datetime-local" className="h-11" required value={start}
               min={toLocalInput(now)} disabled={work.isPending} aria-invalid={!!startError}
               aria-describedby={startError ? "overdue-start-error" : undefined}
               onChange={(e) => { setNow(new Date()); setStart(e.target.value); }} />
        {startError && <p id="overdue-start-error" className="text-sm text-destructive">{startError}</p>}
      </div>
      <div className="space-y-1">
        <Label htmlFor="overdue-spacing">Minutes between emails</Label>
        <Input id="overdue-spacing" type="number" inputMode="numeric" className="h-11" required min={1}
               max={MAX_SPACING} step={1} value={spacing} disabled={work.isPending}
               aria-invalid={!!spacingError} aria-describedby={spacingError ? "overdue-spacing-error" : undefined}
               onChange={(e) => setSpacing(e.target.value)} />
        {spacingError && <p id="overdue-spacing-error" className="text-sm text-destructive">{spacingError}</p>}
      </div>
      <p aria-live="polite" data-testid="reschedule-preview" className="text-sm font-medium">{preview}</p>
      {selected > MAX_RESCHEDULE && (
        <p className="text-sm">{num(MAX_RESCHEDULE)} are moved at a time. The other {num(selected - MAX_RESCHEDULE)} stay late until you move them too.</p>
      )}
      <p className="text-sm text-muted-foreground">
        Every sending check still applies: sending hours, daily limits and approvals. An email can go later than the time you pick.
      </p>
      {work.isError && <Alert>{errorText(work.error)}</Alert>}
      <Button type="submit" className={`w-full ${TAP}`} disabled={!ready || work.isPending}>
        {work.isPending ? "Moving…" : moving > 0 ? `Reschedule ${count(moving, "email")}` : "Reschedule"}
      </Button>
    </form>
  );
}
