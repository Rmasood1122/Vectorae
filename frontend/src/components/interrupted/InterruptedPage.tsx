"use client";

/** Emails that stopped part-way. Nobody but the owner can know whether one left:
 *  they look in the mailbox's Sent folder and say so here. Nothing is sent again
 *  by itself (docs/features/interrupted-emails.md). */

import { useState } from "react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { MailQuestion } from "lucide-react";

import { Button } from "@/components/ui/button";
import { ConfirmAction, QueryState, TAP, num, whenText } from "@/components/why/parts";
import { interruptedApi, type InterruptedSend } from "@/lib/api/interruptedSends";

type Answer = "went-out" | "send-again";

const nameOf = (m: InterruptedSend) => m.lead_name || m.lead_email || m.company || "this person";
const sentFolder = (m: InterruptedSend) =>
  (m.mailbox ? `the Sent folder of ${m.mailbox}` : "the Sent folder of the mailbox it was sent from");

function Confirm({ mail, answer, onClose }: { mail: InterruptedSend; answer: Answer; onClose: () => void }) {
  const client = useQueryClient();
  const run = async () => {
    await (answer === "went-out" ? interruptedApi.wentOut : interruptedApi.sendAgain)(mail.message_id);
    // It moves between the numbers of all of these.
    await Promise.all(["interrupted-sends", "doctor", "why", "analytics", "send-diagnostics"].map(
      (key) => client.invalidateQueries({ queryKey: [key] })));
  };
  if (answer === "went-out") {
    return (
      <ConfirmAction title="It went out?" label="It went out" run={run} onClose={onClose}>
        <p>Say yes only if you saw this email to {nameOf(mail)} in {sentFolder(mail)}.</p>
        <p>It is recorded as sent, and the next email of the sequence is planned.</p>
      </ConfirmAction>
    );
  }
  return (
    <ConfirmAction title="Send it again?" label="Send again" run={run} onClose={onClose}>
      {mail.may_have_gone_out ? (
        <p>
          <strong>Look in {sentFolder(mail)} first.</strong> If the email is there, {nameOf(mail)} would
          get it twice. Close this and press &ldquo;It went out&rdquo;.
        </p>
      ) : <p>The mail service refused it each time, so {nameOf(mail)} does not have it.</p>}
      <p>
        It goes back in the queue with the same text. Every check runs again, so it can still wait for
        the sending hours or for your approval.
      </p>
    </ConfirmAction>
  );
}

function Mail({ mail, onAnswer }: { mail: InterruptedSend; onAnswer: (answer: Answer) => void }) {
  return (
    <li className="space-y-3 rounded border border-border bg-card p-4 text-sm text-card-foreground [overflow-wrap:anywhere]">
      <div className="space-y-1">
        <p>
          <Link href={`/leads/detail?id=${mail.lead_id}`} className="font-medium underline underline-offset-2">
            {nameOf(mail)}
          </Link>
          {mail.company && mail.lead_name && `, ${mail.company}`}
        </p>
        {mail.subject && <p>Subject: {mail.subject}</p>}
        <p>Step {mail.step_no}{mail.sequence_name && ` of ${mail.sequence_name}`}</p>
        {mail.mailbox && <p>Sent from {mail.mailbox}</p>}
        <p className="text-muted-foreground">Stopped {whenText(mail.stopped_at)}</p>
      </div>
      <p>{mail.explanation}</p>
      {mail.detail && <p className="text-xs text-muted-foreground">Recorded: {mail.detail}</p>}
      <div className="flex flex-wrap gap-2">
        {mail.can_mark_went_out && (
          <Button type="button" className={TAP} aria-label={`It went out: ${nameOf(mail)}`}
                  onClick={() => onAnswer("went-out")}>It went out</Button>
        )}
        {mail.can_send_again && (
          <Button type="button" variant="outline" className={TAP} aria-label={`Send again: ${nameOf(mail)}`}
                  onClick={() => onAnswer("send-again")}>Send again</Button>
        )}
      </div>
    </li>
  );
}

export function InterruptedPage() {
  const query = useQuery({ queryKey: ["interrupted-sends"], queryFn: () => interruptedApi.list() });
  const [asked, setAsked] = useState<{ mail: InterruptedSend; answer: Answer } | null>(null);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-semibold">
          <MailQuestion size={20} aria-hidden="true" /> Interrupted emails
        </h1>
        <p className="mt-1 max-w-prose text-sm text-muted-foreground">
          Sending stopped part-way, so Vectorae cannot know whether these went out. It never sends them
          again by itself. Look in the mailbox&apos;s Sent folder and say which it was.
        </p>
      </div>
      <QueryState query={query}>
        {({ items, total, limit }) => (items.length === 0
          ? <p className="text-sm">No email was interrupted. There is nothing to decide.</p>
          : (
            <>
              {total >= limit && <p className="text-sm">The newest {num(limit)} are shown. More appear as you answer.</p>}
              <ul aria-label="Interrupted emails" className="grid gap-3 lg:grid-cols-2">
                {items.map((mail) => (
                  <Mail key={mail.message_id} mail={mail} onAnswer={(answer) => setAsked({ mail, answer })} />
                ))}
              </ul>
            </>
          ))}
      </QueryState>
      {asked && <Confirm {...asked} onClose={() => setAsked(null)} />}
    </div>
  );
}
