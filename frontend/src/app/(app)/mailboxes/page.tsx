"use client";

/** Mailboxes: how many emails a week the plan and the mailboxes allow, whose
 *  names to send from, and what new or pre-warmed mailboxes cost
 *  (docs/features/mailbox-planner.md). Saving charges nothing. */
import { useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Mails } from "lucide-react";

import {
  countKinds, mailboxPlanApi, type MailboxKind, type PlannedMailbox,
} from "@/lib/api/mailboxPlan";
import { listSmtpAccounts } from "@/lib/api/smtpAccounts";
import { formatPrice } from "@/lib/pricing";
import { SmtpAccountsCard } from "@/components/settings/SmtpAccountsCard";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label } from "@/components/ui/input";
import { AsyncState } from "@/components/ui/skeleton";

const SELECT =
  "h-10 w-full rounded border border-border bg-card px-3 text-sm text-card-foreground";
const BLANK: PlannedMailbox = { name: "", kind: "fresh", email: null };
const num = (n: number) => n.toLocaleString("en-US");

export default function MailboxesPage() {
  const qc = useQueryClient();
  // Shares the settings card's cache: connecting a mailbox below refreshes
  // the figures above.
  const { data: smtp } = useQuery({
    queryKey: ["smtp-accounts"],
    queryFn: () => listSmtpAccounts({ includeInactive: true }),
  });
  const sending = (smtp ?? []).filter((a) => a.is_active)
    .map((a) => `${a.id}:${a.daily_limit}`).join();
  const { data, isLoading, error } = useQuery({
    queryKey: ["mailbox-plan", sending],
    queryFn: mailboxPlanApi.get,
    placeholderData: (previous) => previous,
  });

  const [rows, setRows] = useState<PlannedMailbox[] | null>(null);
  const [domain, setDomain] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  // The saved plan fills the form once, when it first arrives.
  if (data && rows === null) {
    setRows(data.saved?.mailboxes ?? []);
    setDomain(data.saved?.domain ?? "");
  }

  const list = rows ?? [];
  const counts = countKinds(list, data?.connected ?? []);
  const { data: quote } = useQuery({
    queryKey: ["mailbox-plan", sending, "quote", counts],
    queryFn: () => mailboxPlanApi.quote(counts),
    enabled: rows !== null,
    placeholderData: (previous) => previous,
  });

  const save = useMutation({
    mutationFn: () => mailboxPlanApi.save({
      mailboxes: list.map((r) => ({
        name: r.name.trim(), kind: r.kind,
        email: r.kind === "existing" ? (r.email ?? "").trim() : null,
      })),
      domain: domain.trim().toLowerCase() || null,
      names_confirmed: confirmed,
    }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["mailbox-plan"] }),
  });

  function edit(next: PlannedMailbox[]) {
    save.reset();
    setRows(next);
  }
  function resize(count: number) {
    if (!Number.isFinite(count)) return;
    const size = Math.max(0, Math.min(data?.max_mailboxes ?? 50, Math.floor(count)));
    edit(size <= list.length ? list.slice(0, size)
      : [...list, ...Array.from({ length: size - list.length }, () => ({ ...BLANK }))]);
  }
  const change = (index: number, patch: Partial<PlannedMailbox>) =>
    edit(list.map((row, i) => (i === index ? { ...row, ...patch } : row)));

  const needsNew = list.some((r) => r.kind !== "existing");
  const wantsExisting = list.some((r) => r.kind === "existing");
  const incomplete = list.some((r) => !r.name.trim()
    || (r.kind === "existing" && !(r.email ?? "").trim()));

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-semibold">
          <Mails size={20} aria-hidden="true" /> Mailboxes
        </h1>
        <p className="mt-1 text-sm text-muted-foreground">
          See how many emails you can send in a week, then choose the mailboxes to send from.
        </p>
      </div>

      <AsyncState isLoading={isLoading} error={error}>
        {data && !data.plan.can_send_email && (
          <Card><CardContent className="pt-gutter text-sm">
            Your {data.plan.name} plan does not include sending email.{" "}
            <Link href="/pricing" className="underline">Compare plans</Link>
          </CardContent></Card>
        )}
        {data && data.plan.can_send_email && (
          <>
            <Card>
              <CardHeader><CardTitle>Emails a week</CardTitle></CardHeader>
              <CardContent className="space-y-3 text-sm">
                <p aria-live="polite">
                  <span className="text-3xl font-semibold">
                    {num((quote ?? data.quote).weekly_emails)}
                  </span>{" "}
                  a week with {data.connected.length} connected
                  {list.length > 0 && ` and ${list.length} planned`}
                </p>
                {data.plan.weekly_emails !== null ? (
                  <p>
                    Your {data.plan.name} plan is sized for about {num(data.plan.weekly_emails)}{" "}
                    emails a week. That takes {data.plan.recommended_mailboxes} warm mailboxes at{" "}
                    {data.warm_daily} emails a day, {data.sending_days} days a week. It is a guide:
                    Vectorae does not stop you at that number.
                  </p>
                ) : (
                  <p>
                    Your {data.plan.name} plan has no weekly email figure. Your mailboxes set the
                    limit, at {data.warm_daily} emails a day each once warm.
                  </p>
                )}
                {(quote ?? data.quote).limited_by_plan && (
                  <p>These mailboxes can send more than your plan is sized for.</p>
                )}
                {(quote ?? data.quote).replaces_connected && (
                  <p role="note" className="font-medium">
                    Once you connect another mailbox, Vectorae stops sending from{" "}
                    {data.connected[0]?.email}.
                  </p>
                )}
                <table className="w-full max-w-md text-left">
                  <caption className="pb-1 text-left text-muted-foreground">
                    What the mailboxes can carry while new ones warm up
                  </caption>
                  <thead><tr>
                    {(quote ?? data.quote).capacity_by_week.map((_, i) => (
                      <th key={i} scope="col" className="font-medium">
                        Week {i + 1}
                      </th>))}
                  </tr></thead>
                  <tbody><tr>
                    {(quote ?? data.quote).capacity_by_week.map((n, i) => <td key={i}>{num(n)}</td>)}
                  </tr></tbody>
                </table>
              </CardContent>
            </Card>

            <Card>
              <CardHeader><CardTitle>Choose your mailboxes</CardTitle></CardHeader>
              <CardContent className="space-y-5 text-sm">
                <div className="max-w-xs space-y-1">
                  <Label htmlFor="mailbox-count">How many more mailboxes do you want?</Label>
                  <Input id="mailbox-count" type="number" min={0} max={data.max_mailboxes}
                         value={list.length} onChange={(e) => resize(e.target.valueAsNumber)} />
                </div>

                <ul className="space-y-3">
                  {list.map((row, i) => (
                    <li key={i} className="grid gap-2 sm:grid-cols-3">
                      <div className="space-y-1">
                        <Label htmlFor={`name-${i}`}>Name on mailbox {i + 1}</Label>
                        <Input id={`name-${i}`} value={row.name} maxLength={80}
                               placeholder="Jane Smith"
                               onChange={(e) => change(i, { name: e.target.value })} />
                      </div>
                      <div className="space-y-1">
                        <Label htmlFor={`kind-${i}`}>Type</Label>
                        <select id={`kind-${i}`} className={SELECT} value={row.kind}
                                onChange={(e) => change(i, { kind: e.target.value as MailboxKind })}>
                          {data.options.map((o) => (
                            <option key={o.kind} value={o.kind}>
                              {o.monthly_price_cents
                                ? `${formatPrice(o.monthly_price_cents)}/month` : "Free"} · {o.label}
                            </option>
                          ))}
                        </select>
                      </div>
                      {row.kind === "existing" && (
                        <div className="space-y-1">
                          <Label htmlFor={`email-${i}`}>Its email address</Label>
                          <Input id={`email-${i}`} type="email" value={row.email ?? ""}
                                 onChange={(e) => change(i, { email: e.target.value })} />
                        </div>
                      )}
                    </li>
                  ))}
                </ul>

                <div>
                  <h3 className="font-medium">New or pre-warmed?</h3>
                  <ul className="mt-1 list-disc space-y-1 pl-5">
                    {data.options.map((o) => (
                      <li key={o.kind}>
                        <span className="font-medium">{o.label}</span>
                        {o.monthly_price_cents > 0
                          && `, ${formatPrice(o.monthly_price_cents)} a month`}. {o.note}
                      </li>
                    ))}
                  </ul>
                  <p className="mt-2">
                    Vectorae does not warm up a mailbox or raise its daily limit for you. Set a low
                    limit when you connect it and raise it each week.
                  </p>
                </div>

                {needsNew && (
                  <div className="max-w-sm space-y-1">
                    <Label htmlFor="mailbox-domain">Domain you would like (optional)</Label>
                    <Input id="mailbox-domain" value={domain} placeholder="try-yourcompany.com"
                           onChange={(e) => { save.reset(); setDomain(e.target.value); }} />
                    <p className="text-muted-foreground">
                      Use a separate domain, not your main one. Each carries up to{" "}
                      {data.mailboxes_per_domain} mailboxes.
                    </p>
                  </div>
                )}

                {quote && quote.monthly_price_cents > 0 && (
                  <p className="text-base">
                    <span className="font-semibold">
                      {formatPrice(quote.monthly_price_cents)} a month
                    </span>{" "}
                    plus {formatPrice(quote.domain_price_cents)} a year for {quote.domains}{" "}
                    {quote.domains === 1 ? "domain" : "domains"}. This is on top of your plan.
                  </p>
                )}

                {list.length > 0 && (
                  <label className="flex items-start gap-2">
                    <input type="checkbox" className="mt-1" checked={confirmed}
                           onChange={(e) => setConfirmed(e.target.checked)} />
                    Every name is a real person who agreed to it, or my business.
                  </label>
                )}

                <div className="space-y-2">
                  <Button onClick={() => save.mutate()}
                          disabled={save.isPending || incomplete || (list.length > 0 && !confirmed)}>
                    {save.isPending ? "Saving…" : "Save mailbox plan"}
                  </Button>
                  <p className="text-muted-foreground">
                    Saving charges nothing. We email you and the Vectorae team a summary, and
                    contact you before we set up or bill any mailbox.
                  </p>
                  {save.isSuccess && (
                    <p role="status">
                      {save.data.changed ? "Saved. A summary is on its way to your inbox."
                        : "Nothing has changed since you last saved."}
                    </p>
                  )}
                  {save.isError && (
                    <p role="alert" className="text-[rgb(var(--destructive))]">
                      {save.error instanceof Error ? save.error.message : "The plan was not saved."}
                    </p>
                  )}
                </div>
              </CardContent>
            </Card>

            <section aria-labelledby="connect-existing" className="space-y-2">
              <h2 id="connect-existing" className="font-semibold">Connect a mailbox you have</h2>
              <p className="text-sm text-muted-foreground">
                {wantsExisting ? "Connect each existing mailbox you listed above. " : ""}
                Add it here with its SMTP details, or connect Gmail or Microsoft 365 in{" "}
                <Link href="/settings?tab=integrations" className="underline">Settings</Link>.
              </p>
              <SmtpAccountsCard />
            </section>
          </>
        )}
      </AsyncState>
    </div>
  );
}
