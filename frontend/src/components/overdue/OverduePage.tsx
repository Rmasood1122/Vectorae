"use client";

/** Emails whose time has passed. Pick some or all of them, pick a start, and
 *  they are queued again from there. Only the time changes: every sending check
 *  still runs, so nothing here says that an email will go out. */

import { useState } from "react";
import Link from "next/link";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { AlarmClock } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { PAGE_SIZE, QueryState, TAP, count, num, whenText } from "@/components/why/parts";
import {
  MAX_RESCHEDULE, overdueApi, type OverdueMessage, type RescheduleResult,
} from "@/lib/api/overdueMessages";
import { ReschedulePanel, ResultLine } from "./ReschedulePanel";

const LINK = "rounded underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent";
const nameOf = (m: OverdueMessage) => m.lead_name || m.lead_email || m.company || "No name recorded";

function Mail({ mail, ticked, onTick }: { mail: OverdueMessage; ticked: boolean; onTick: () => void }) {
  const where = [mail.strategy_name, mail.sequence_name].filter(Boolean).join(", ");
  return (
    <li className="flex items-start gap-1 py-2">
      <label className="-ml-2 flex min-h-11 min-w-11 items-center justify-center">
        <Checkbox className="h-5 w-5" checked={ticked} onCheckedChange={onTick}
                  aria-label={`Select the email to ${nameOf(mail)}, step ${mail.step_no}`} />
      </label>
      <div className="min-w-0 flex-1 space-y-0.5 py-2.5 text-sm [overflow-wrap:anywhere]">
        <p>
          <Link href={`/leads/detail?id=${mail.lead_id}`} className={`font-medium ${LINK}`}>{nameOf(mail)}</Link>
          {mail.company && nameOf(mail) !== mail.company && `, ${mail.company}`}
        </p>
        {mail.subject && <p>Subject: {mail.subject}</p>}
        <p className="text-muted-foreground">
          Step {mail.step_no}{where && ` of ${where}`}{mail.channel !== "email" && ` (${mail.channel})`}
        </p>
        <p className="font-medium text-destructive">Was due {whenText(mail.scheduled_at)}</p>
      </div>
    </li>
  );
}

export function OverduePage({ strategyId }: { strategyId?: string }) {
  const [wanted, setOffset] = useState(0);
  const [ids, setIds] = useState<ReadonlySet<string>>(new Set());
  // Every late email, on this page or not: the server finds them.
  const [all, setAll] = useState(false);
  const [result, setResult] = useState<RescheduleResult | null>(null);

  const query = useQuery({
    queryKey: ["overdue-messages", strategyId ?? "", wanted],
    queryFn: async () => {
      const page = (offset: number) => overdueApi.list({ strategyId, limit: PAGE_SIZE, offset });
      const got = await page(wanted);
      // The emails of the last page were just moved: show the page before.
      if (got.items.length > 0 || got.total === 0 || wanted === 0) return got;
      return page(Math.floor((got.total - 1) / PAGE_SIZE) * PAGE_SIZE);
    },
    placeholderData: keepPreviousData,
  });

  const clear = () => { setIds(new Set()); setAll(false); };
  const done = (r: RescheduleResult) => { clear(); setOffset(0); setResult(r); };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-semibold">
          <AlarmClock size={20} aria-hidden="true" /> Late emails
        </h1>
        <p className="mt-1 max-w-prose text-sm text-muted-foreground">
          These emails were due and have not gone out. Select the ones to move, then pick a new start time.
        </p>
      </div>
      {strategyId && (
        <p className="text-sm">
          Only {query.data?.items[0]?.strategy_name ?? "one campaign"} is shown.{" "}
          <Link href="/overdue" className={`inline-block py-1 font-medium ${LINK}`}>Show all campaigns</Link>
        </p>
      )}
      <div role="status">{result && <ResultLine result={result} />}</div>
      <QueryState query={query}>
        {({ items, total, offset, next_sweep_at }) => {
          if (total === 0) {
            return <p className="text-sm">No late emails. {strategyId ? "Nothing in this campaign is" : "Nothing is"} past its time.</p>;
          }
          const here = items.map((m) => m.message_id);
          const ticked = (id: string) => all || ids.has(id);
          const pageTicked = here.length > 0 && here.every(ticked);
          const room = MAX_RESCHEDULE - ids.size;
          const set = (which: string[], on: boolean) => {
            // Taking one out of "all" leaves the rest of this page.
            const next = new Set(all ? here : ids);
            for (const id of which) {
              if (!on) next.delete(id);
              else if (next.size < MAX_RESCHEDULE) next.add(id);
            }
            setAll(false);
            setIds(next);
          };
          const selected = all ? total : ids.size;
          return (
            <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
              <section aria-label="Choose emails" className="min-w-0 space-y-2">
                {next_sweep_at && (
                  <p className="text-sm text-muted-foreground">
                    Vectorae tries late emails again in every sending round. Next round: {whenText(next_sweep_at)}.
                  </p>
                )}
                <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
                  <label className="flex min-h-11 items-center gap-3 text-sm font-medium">
                    <Checkbox className="h-5 w-5" checked={pageTicked} onCheckedChange={(on) => set(here, on)} />
                    Select all {num(here.length)} on this page
                  </label>
                  {!all && total > here.length && (
                    <Button type="button" variant="outline" className={TAP}
                            onClick={() => { setIds(new Set()); setAll(true); }}>
                      Select all {num(total)} late emails
                    </Button>
                  )}
                  {selected > 0 && (
                    <Button type="button" variant="ghost" className={TAP} onClick={clear}>Clear selection</Button>
                  )}
                </div>
                <p aria-live="polite" className="text-sm font-medium">
                  {selected === 0 ? "Nothing selected" : `${num(selected)} selected`}
                  {!all && room <= 0 && `. That is the most you can pick by hand. To move more, select all ${num(total)}.`}
                </p>
                {selected > 0 && (
                  <a href="#new-time" className={`inline-block py-2 text-sm font-medium lg:hidden ${LINK}`}>Go to the new time</a>
                )}
                <ul aria-label="Late emails" aria-busy={query.isPlaceholderData}
                    className="divide-y divide-border border-y border-border">
                  {items.map((mail) => (
                    <Mail key={mail.message_id} mail={mail} ticked={ticked(mail.message_id)}
                          onTick={() => set([mail.message_id], !ticked(mail.message_id))} />
                  ))}
                </ul>
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <p aria-live="polite" className="mr-auto">
                    {num(offset + 1)} to {num(offset + items.length)} of {count(total, "late email")}
                  </p>
                  {total > PAGE_SIZE && (
                    <>
                      <Button type="button" variant="outline" className={TAP} aria-label="Back: late emails"
                              disabled={offset === 0 || query.isFetching}
                              onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>Back</Button>
                      <Button type="button" variant="outline" className={TAP} aria-label="Next: late emails"
                              disabled={offset + items.length >= total || query.isFetching}
                              onClick={() => setOffset(offset + PAGE_SIZE)}>Next</Button>
                    </>
                  )}
                </div>
              </section>
              <ReschedulePanel ids={ids} all={all} total={total} strategyId={strategyId} onDone={done} />
            </div>
          );
        }}
      </QueryState>
    </div>
  );
}
