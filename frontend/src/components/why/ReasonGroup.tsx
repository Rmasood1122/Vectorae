"use client";

/** One group of the report: its total, then every reason with its count, what
 *  it means, what to do, and the emails or people behind it. */

import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  canExplain, whyApi, type NoticeSelection, type WhyDays, type WhyGroup, type WhyGroupKey, type WhyItem, type WhyReason,
} from "@/lib/api/why";
import { useToast } from "@/components/ui/toast";
import { ConfirmAction, RowList, TAP, count, num, rowName, useRefreshWhy, useTicks } from "./parts";
import { NoticeDialog } from "./NoticeDialog";

interface GroupText {
  title: string;
  about: string;
  noun: [string, string];
  /** Its emails can go in a delivery notice. */
  notices?: true;
}

export const GROUP_TEXT: Record<WhyGroupKey, GroupText> = {
  bounced: {
    title: "Bounced", noun: ["email", "emails"], notices: true,
    about: "Emails that were sent and returned. Emails you explained in a notice are counted under Notices instead.",
  },
  unsent: {
    title: "Not sent", noun: ["message", "messages"], notices: true,
    about: "Messages that ended without going out, and messages stuck now. Stuck ones are always counted, "
      + "whatever period you choose. A notice can only cover an email that failed or was refused, not one that is "
      + "still waiting or was cancelled.",
  },
  dropped: {
    title: "Dropped leads", noun: ["lead", "leads"],
    about: "Leads that will not be contacted. The day a lead was dropped is not kept, so the period uses the "
      + "day it last changed.",
  },
  unsubscribed: {
    title: "Unsubscribed", noun: ["person", "people"],
    about: "People who opted out, and how sure we are that a person asked. Every one of them stays unsubscribed.",
  },
  unsubscribe_attempts: {
    title: "Blocked AI and bot attempts", noun: ["person", "people"],
    about: "A program tried to unsubscribe these people, and nobody else did. They are still subscribed.",
  },
};

/** Who asked, at a glance. Reasons not named here are the rest, so the figures
 *  always add up to the group's total. */
const WHO: { label: string; codes: string[] }[] = [
  { label: "A person, on the page", codes: ["human", "click_confirm", "no_script"] },
  { label: "Mail app button", codes: ["mail_app"] },
  { label: "In a reply", codes: ["reply"] },
  { label: "Suspected AI or bot", codes: ["automation_suspected"] },
  { label: "From before checks existed", codes: ["unverified", "unverified_scanner"] },
];

function WhoAsked({ group }: { group: WhyGroup }) {
  const sum = (match: (code: string) => boolean) =>
    group.reasons.reduce((n, r) => n + (match(r.code) ? r.count : 0), 0);
  const named = new Set(WHO.flatMap((w) => w.codes));
  const other = sum((code) => !named.has(code));
  const rows = WHO.map((w) => ({ label: w.label, n: sum((code) => w.codes.includes(code)) }));
  if (other > 0) rows.push({ label: "On a call, by your team, or another way", n: other });
  return (
    <dl aria-label="Who unsubscribed" className="grid grid-cols-2 gap-x-6 gap-y-3 border-y border-border py-3 sm:grid-cols-3">
      {rows.map(({ label, n }) => (
        <div key={label} className="flex flex-col-reverse justify-end">
          <dt className="text-sm">{label}</dt>
          <dd className="text-2xl font-semibold tabular-nums">{num(n)}</dd>
        </div>
      ))}
    </dl>
  );
}

function Reason({ group, reason, days }: { group: WhyGroupKey; reason: WhyReason; days: WhyDays }) {
  const panel = useId();
  const toast = useToast();
  const refresh = useRefreshWhy();
  const ticks = useTicks();
  const [open, setOpen] = useState(false);
  const [notice, setNotice] = useState<{ selection: NoticeSelection; what: string } | null>(null);
  const [honour, setHonour] = useState<WhyItem | null>(null);
  const { noun, notices } = GROUP_TEXT[group];

  const action = (row: WhyItem) => {
    if (group === "unsubscribe_attempts") {
      return (
        <Button type="button" variant="outline" className={TAP} onClick={() => setHonour(row)}
                aria-label={`Unsubscribe this person: ${rowName(row)}`}>
          Unsubscribe this person
        </Button>
      );
    }
    if (!notices) return null;
    if (!row.message_id) return <p className="max-w-[14rem] py-1 text-sm">The return notice did not say which email this was.</p>;
    if (!canExplain(row)) return null;
    return (
      <Button type="button" variant="outline" className={TAP} aria-label={`Add a notice for the email to ${rowName(row)}`}
              onClick={() => setNotice({
                selection: { message_ids: [row.message_id] },
                what: `the email to ${rowName(row)}${row.subject ? `: ${row.subject}` : ""}`,
              })}>
        Add a notice
      </Button>
    );
  };

  return (
    <li className="space-y-2 py-4">
      <div className="flex items-baseline justify-between gap-4">
        <h3 className="font-semibold">{reason.title}</h3>
        <p className="text-lg font-semibold tabular-nums">{num(reason.count)}</p>
      </div>
      <p className="max-w-prose text-sm">{reason.explanation}</p>
      <p className="max-w-prose text-sm">
        <span className="font-medium">What to do:</span> {reason.fix ?? "We have no step to suggest for this one."}
      </p>
      <Button type="button" variant="outline" className={TAP} aria-expanded={open} aria-controls={panel}
              aria-label={`${open ? "Hide" : "Show"} ${count(reason.count, ...noun)}: ${reason.title}`}
              onClick={() => setOpen(!open)}>
        {open ? "Hide" : "Show"} {count(reason.count, ...noun)}
      </Button>
      <div id={panel}>
        {open && (
          <>
            {ticks.ids.size > 0 && (
              <div className="flex flex-wrap items-center gap-2 py-2 text-sm">
                <p role="status">{count(ticks.ids.size, "email")} ticked</p>
                <Button type="button" className={TAP}
                        onClick={() => setNotice({ selection: { message_ids: [...ticks.ids] },
                          what: count(ticks.ids.size, "ticked email") })}>
                  Add a notice for {ticks.ids.size === 1 ? "it" : "them"}
                </Button>
                <Button type="button" variant="ghost" className={TAP} onClick={ticks.clear}>Untick all</Button>
              </div>
            )}
            <RowList
              queryKey={["why", "items", group, reason.code, days]}
              load={(limit, offset) => whyApi.items({ group, reason: reason.code, days }, limit, offset)}
              label={reason.title} noun={noun} empty="Nothing is left here."
              ticks={notices ? ticks : undefined}
              extra={(row) => row.detail && <p>Recorded: {row.detail}</p>}
              action={action}
            />
          </>
        )}
      </div>
      {notice && (
        <NoticeDialog target={notice} onClose={() => setNotice(null)} onSaved={ticks.clear} />
      )}
      {honour && (
        <ConfirmAction
          title="Unsubscribe this person?" label="Unsubscribe" onClose={() => setHonour(null)}
          run={async () => {
            const done = await whyApi.honour(honour.lead_id);
            toast(done.already_unsubscribed ? "They were already unsubscribed." : `${rowName(honour)} is unsubscribed.`,
              "success");
            void refresh();
          }}
        >
          <p className="font-medium">{rowName(honour)}{honour.email && honour.name ? `, ${honour.email}` : ""}</p>
          <p>Do this if you think the person meant it. They get no more messages from you, and this page cannot undo it.</p>
        </ConfirmAction>
      )}
    </li>
  );
}

export function ReasonGroup({ group, days, period }: { group: WhyGroup; days: WhyDays; period: string }) {
  const { title, about, noun } = GROUP_TEXT[group.key];
  return (
    <section id={`why-${group.key}`} aria-labelledby={`why-${group.key}-title`} className="scroll-mt-20">
      <Card>
        <CardContent className="space-y-3 pt-gutter">
          <div className="flex items-baseline justify-between gap-4">
            <h2 id={`why-${group.key}-title`} className="text-lg font-semibold">{title}</h2>
            <p className="text-2xl font-semibold tabular-nums">{num(group.total)}<span className="sr-only"> {group.total === 1 ? noun[0] : noun[1]}</span></p>
          </div>
          <p className="max-w-prose text-sm">{about}</p>
          {group.key === "unsubscribed" && <WhoAsked group={group} />}
          {group.total === 0 ? <p className="text-sm font-medium">None {period}.</p> : (
            <ul className="divide-y divide-border">
              {group.reasons.map((reason) => (
                <Reason key={reason.code} group={group.key} reason={reason} days={days} />
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </section>
  );
}
