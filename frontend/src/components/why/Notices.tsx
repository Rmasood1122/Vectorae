"use client";

/** Delivery notices: the owner's own explanation for emails that did not
 *  arrive. Counted apart from the reasons, never on top of them. */

import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input, Label } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import { useToast } from "@/components/ui/toast";
import { useQuery, keepPreviousData } from "@tanstack/react-query";
import {
  NOTICE_CAUSES, NOTICE_STATUSES, whyApi, type DeliveryNotice, type NoticeFilter, type NoticeSelection,
  type NoticeStatus, type WhyItem, type WhyReport,
} from "@/lib/api/why";
import { NOTICE_EFFECT, NoticeDialog } from "./NoticeDialog";
import {
  Alert, ConfirmAction, QueryState, RowList, TAP, count, num, rowName, useRefreshWhy, useTicks,
} from "./parts";

const NOTICES_PAGE = 10;
const STATUSES = Object.keys(NOTICE_STATUSES) as NoticeStatus[];

const MAILBOXES = [
  { value: "any", label: "Any mailbox" },
  { value: "microsoft", label: "Microsoft 365 or Outlook" },
  { value: "google", label: "Google or Gmail" },
  { value: "domain", label: "Mailboxes on one domain" },
  { value: "host", label: "One mail server" },
] as const;
type MailboxChoice = (typeof MAILBOXES)[number]["value"];

/** 2026-12-01, in this browser's own day. */
function day(offset = 0): string {
  const d = new Date();
  d.setDate(d.getDate() + offset);
  return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map((n) => String(n).padStart(2, "0")).join("-");
}

function FindEmails({ onDone }: { onDone: () => void }) {
  const id = useId();
  const ticks = useTicks();
  const [mailbox, setMailbox] = useState<MailboxChoice>("any");
  const [name, setName] = useState("");
  const [from, setFrom] = useState(() => day(-30));
  const [to, setTo] = useState(() => day());
  const [statuses, setStatuses] = useState<NoticeStatus[]>(["bounced", "rejected_downstream", "failed"]);
  const [problem, setProblem] = useState<string | null>(null);
  const [filter, setFilter] = useState<NoticeFilter | null>(null);
  const [notice, setNotice] = useState<{ selection: NoticeSelection; what: string } | null>(null);
  const named = mailbox === "domain" || mailbox === "host";

  /** The list always shows what the fields say: changing one hides it. */
  const changed = <V,>(set: (value: V) => void) => (value: V) => {
    set(value);
    setFilter(null);
    setProblem(null);
    ticks.clear();
  };
  const show = () => {
    const wrong = named && name.trim().length < 3
      ? (mailbox === "domain" ? "Write the domain, like example.com." : "Write at least 3 letters of the mail server.")
      : !from || !to ? "Choose both dates." : from > to ? "The first date is after the last date."
        : statuses.length === 0 ? "Tick at least one state." : null;
    setProblem(wrong);
    if (wrong) return;
    setFilter({
      sending_host_contains: mailbox === "host" ? name.trim()
        : mailbox === "microsoft" || mailbox === "google" ? mailbox : undefined,
      mailbox_domain: mailbox === "domain" ? name.trim() : undefined,
      sent_from: from, sent_to: to, statuses,
    });
  };

  return (
    <div className="space-y-4 rounded border border-border p-gutter">
      <form className="space-y-4" noValidate onSubmit={(e) => { e.preventDefault(); show(); }}>
        <h3 className="font-semibold">Which emails?</h3>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1">
            <Label htmlFor={`${id}-mailbox`}>Sent from</Label>
            <NativeSelect id={`${id}-mailbox`} className="h-11" value={mailbox}
                          onChange={(e) => changed(setMailbox)(e.target.value as MailboxChoice)}>
              {MAILBOXES.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
            </NativeSelect>
          </div>
          {named && (
            <div className="space-y-1">
              <Label htmlFor={`${id}-name`}>{mailbox === "domain" ? "Domain" : "Mail server"}</Label>
              <Input id={`${id}-name`} className="h-11" value={name} maxLength={255} autoCapitalize="none"
                     placeholder={mailbox === "domain" ? "example.com" : "mail.example.com"}
                     onChange={(e) => changed(setName)(e.target.value)} />
            </div>
          )}
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1">
            <Label htmlFor={`${id}-from`}>First day</Label>
            <Input id={`${id}-from`} type="date" className="h-11" value={from}
                   onChange={(e) => changed(setFrom)(e.target.value)} />
          </div>
          <div className="space-y-1">
            <Label htmlFor={`${id}-to`}>Last day</Label>
            <Input id={`${id}-to`} type="date" className="h-11" value={to}
                   onChange={(e) => changed(setTo)(e.target.value)} />
          </div>
        </div>
        <fieldset>
          <legend className="text-sm font-medium">State</legend>
          <div className="grid sm:grid-cols-2">
            {STATUSES.map((status) => (
              <label key={status} className="flex min-h-11 items-center gap-3 text-sm">
                <Checkbox className="h-5 w-5" checked={statuses.includes(status)}
                          onCheckedChange={(on) => changed(setStatuses)(
                            STATUSES.filter((s) => (s === status ? on : statuses.includes(s))))} />
                {NOTICE_STATUSES[status]}
              </label>
            ))}
          </div>
          <p className="max-w-prose text-sm">
            A provider such as Microsoft can accept an email and refuse it later, so a refused email is often marked
            as sent. Tick that state to include them, and choose the days carefully: other emails marked as sent did arrive.
          </p>
        </fieldset>
        {problem && <Alert>{problem}</Alert>}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" className={TAP}>Show emails</Button>
          <Button type="button" variant="ghost" className={TAP} onClick={onDone}>Close</Button>
        </div>
      </form>

      {filter && (
        <RowList
          key={JSON.stringify(filter)}
          queryKey={["delivery-notices", "candidates", filter]}
          load={(limit, offset) => whyApi.candidates(filter, limit, offset)}
          label="Emails that match" noun={["email", "emails"]} empty="No emails match."
          ticks={ticks}
          extra={(row) => (
            <p>
              {NOTICE_STATUSES[row.status]}, from {row.mailbox.label}
              {row.notice_id && ". Already in a notice"}
            </p>
          )}
          note={(total) => total > 0 && (
            <div className="space-y-2">
              <p className="font-semibold" role="status">
                {count(total, "email matches", "emails match")}{ticks.ids.size > 0 && `, ${num(ticks.ids.size)} ticked`}
              </p>
              <div className="flex flex-wrap gap-2">
                {ticks.ids.size > 0 && (
                  <Button type="button" className={TAP}
                          onClick={() => setNotice({ selection: { message_ids: [...ticks.ids] },
                            what: count(ticks.ids.size, "ticked email") })}>
                    Add a notice for {count(ticks.ids.size, "ticked email")}
                  </Button>
                )}
                <Button type="button" variant={ticks.ids.size > 0 ? "outline" : "default"} className={TAP}
                        onClick={() => setNotice({ selection: { filter }, what: "every email that matches your choices" })}>
                  Add a notice for every match
                </Button>
              </div>
            </div>
          )}
        />
      )}
      {notice && <NoticeDialog target={notice} onClose={() => setNotice(null)} onSaved={onDone} />}
    </div>
  );
}

function Notice({ notice, inPeriod, period }: { notice: DeliveryNotice; inPeriod: number; period: string }) {
  const panel = useId();
  const toast = useToast();
  const refresh = useRefreshWhy();
  const [open, setOpen] = useState(false);
  const [dialog, setDialog] = useState<"edit" | "delete" | WhyItem | null>(null);
  const label = (verb: string) => `${verb}: ${notice.title}`;
  return (
    <li className="space-y-2 py-4 [overflow-wrap:anywhere]">
      <div className="flex items-baseline justify-between gap-4">
        <h3 className="font-semibold">{notice.title}</h3>
        <p className="shrink-0 font-semibold tabular-nums">{count(notice.count, "email")}</p>
      </div>
      <p className="text-sm font-medium">
        {NOTICE_CAUSES[notice.cause] ?? notice.cause}
        {inPeriod !== notice.count && `. ${num(inPeriod)} of them ${period}`}
      </p>
      <p className="max-w-prose whitespace-pre-line text-sm">{notice.note}</p>
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" className={TAP} aria-expanded={open} aria-controls={panel}
                aria-label={label(open ? "Hide emails" : "Show emails")} onClick={() => setOpen(!open)}>
          {open ? "Hide emails" : "Show emails"}
        </Button>
        <Button type="button" variant="outline" className={TAP} aria-label={label("Edit")}
                onClick={() => setDialog("edit")}>Edit</Button>
        <Button type="button" variant="outline" className={TAP} aria-label={label("Delete")}
                onClick={() => setDialog("delete")}>Delete</Button>
      </div>
      <div id={panel}>
        {open && (
          <RowList
            queryKey={["why", "items", "notice", notice.id]}
            load={(limit, offset) => whyApi.items({ notice_id: notice.id, days: "all" }, limit, offset)}
            label={`Emails in ${notice.title}`} noun={["email", "emails"]} empty="No emails are in this notice."
            note={(total) => total < notice.count && (
              <p className="text-sm">
                {count(notice.count - total, "more email")} in this notice {notice.count - total === 1 ? "is" : "are"}{" "}
                waiting to be sent again, so {notice.count - total === 1 ? "it is" : "they are"} counted under Not sent.
              </p>
            )}
            extra={(row) => row.detail && <p>Recorded: {row.detail}</p>}
            action={(row) => row.message_id && (
              <Button type="button" variant="outline" className={TAP} onClick={() => setDialog(row)}
                      aria-label={`Remove the email to ${rowName(row)} from this notice`}>
                Remove
              </Button>
            )}
          />
        )}
      </div>
      {dialog === "edit" && <NoticeDialog target={{ notice }} onClose={() => setDialog(null)} />}
      {dialog === "delete" && (
        <ConfirmAction title="Delete this notice?" label="Delete notice" onClose={() => setDialog(null)}
                       run={async () => {
                         await whyApi.deleteNotice(notice.id);
                         toast("Notice deleted.", "success");
                         void refresh();
                       }}>
          <p className="font-medium">{notice.title}</p>
          <p>Your title and note are lost. Its {count(notice.count, "email")} will be counted under their own reasons again.</p>
        </ConfirmAction>
      )}
      {dialog && typeof dialog === "object" && (
        <ConfirmAction title="Remove this email?" label="Remove email" onClose={() => setDialog(null)}
                       run={async () => {
                         await whyApi.removeFromNotice(notice.id, dialog.message_id!);
                         toast("Email removed from the notice.", "success");
                         void refresh();
                       }}>
          <p className="font-medium">{rowName(dialog)}{dialog.subject ? `: ${dialog.subject}` : ""}</p>
          <p>It leaves this notice and is counted under its own reason again.</p>
        </ConfirmAction>
      )}
    </li>
  );
}

export function Notices({ report, period }: { report: WhyReport; period: string }) {
  const [adding, setAdding] = useState(false);
  const [offset, setOffset] = useState(0);
  const query = useQuery({
    queryKey: ["delivery-notices", "list", offset],
    queryFn: () => whyApi.notices(NOTICES_PAGE, offset),
    placeholderData: keepPreviousData,
  });
  const inPeriod = new Map(report.notices.map((n) => [n.id, n.count]));
  const explained = report.notices.reduce((sum, n) => sum + n.count, 0);
  return (
    <section id="why-notices" aria-labelledby="why-notices-title" className="scroll-mt-20">
      <Card>
        <CardContent className="space-y-3 pt-gutter">
          <div className="flex items-baseline justify-between gap-4">
            <h2 id="why-notices-title" className="text-lg font-semibold">Notices</h2>
            <p className="text-2xl font-semibold tabular-nums">{num(explained)}<span className="sr-only"> explained {explained === 1 ? "email" : "emails"}</span></p>
          </div>
          <p className="max-w-prose text-sm">
            Emails you have explained yourself. They are counted here and in no group above. {NOTICE_EFFECT}
          </p>
          {adding ? <FindEmails onDone={() => setAdding(false)} /> : (
            <Button type="button" className={TAP} onClick={() => setAdding(true)}>Add a notice</Button>
          )}
          <QueryState query={query}>
            {({ total, items }) => (total === 0 ? <p className="text-sm">You have no notices yet.</p> : (
              <>
                <ul aria-label="Your notices" className="divide-y divide-border">
                  {items.map((notice) => (
                    <Notice key={notice.id} notice={notice} inPeriod={inPeriod.get(notice.id) ?? 0} period={period} />
                  ))}
                </ul>
                {(total > NOTICES_PAGE || offset > 0) && (
                  <div className="flex flex-wrap items-center gap-2 text-sm">
                    <p className="mr-auto">{count(total, "notice")}</p>
                    <Button type="button" variant="outline" className={TAP} disabled={offset === 0}
                            onClick={() => setOffset(Math.max(0, offset - NOTICES_PAGE))}>Newer notices</Button>
                    <Button type="button" variant="outline" className={TAP} disabled={offset + items.length >= total}
                            onClick={() => setOffset(offset + NOTICES_PAGE)}>Older notices</Button>
                  </div>
                )}
              </>
            ))}
          </QueryState>
        </CardContent>
      </Card>
    </section>
  );
}
