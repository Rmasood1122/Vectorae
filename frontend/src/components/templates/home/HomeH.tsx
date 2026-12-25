"use client";

/** H, Ask: tap or type a question, get the answer with its button. */

import Link from "next/link";
import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { listInbox } from "@/lib/api/inbox";
import { listAllLeads } from "@/lib/api/leads";
import { relativeTime, threadName } from "@/lib/inbox";
import type { LeadOut } from "@/lib/api/types";
import { kickLogo, setPose } from "../fx";
import { LOOKS } from "../looks";
import { BigLogo, Gradient } from "../Moving";
import type { Pose } from "../pages";
import { needsTitle, useNeeds } from "../useNeeds";
import { QUESTIONS, readQuestion, type Answer } from "./ask";
import { AllClear, DecisionCard, MeetingList, useSending, useUpcoming } from "./parts";

const POSE: Record<Answer["kind"], Pose> = {
  needs: "home", replies: "replies", meetings: "meetings", sending: "emails", people: "people", find: "people",
};

const Waiting = () => <p className="tp-quiet">Looking…</p>;
const Failed = () => <p role="alert" className="tp-alert">That could not be loaded. Try again in a moment.</p>;

function People({ leads }: { leads: LeadOut[] }) {
  return (
    <ul className="tp-rows">
      {leads.map((l) => (
        <li key={l.id}><Link href={`/leads/detail?id=${l.id}`}>
          <b>{l.full_name ?? l.email ?? "Unnamed"}</b><span>{[l.title, l.company].filter(Boolean).join(" at ")}</span>
        </Link></li>
      ))}
    </ul>
  );
}

function Needs() {
  const { items, total, postpone } = useNeeds();
  if (!items[0]) return <AllClear />;
  return (
    <><p>{total === 1 ? "One last thing." : `Start with this one. ${total - 1} more after it.`}</p>
      <DecisionCard key={items[0].id} item={items[0]} onLater={items.length > 1 ? () => postpone(items[0].id) : undefined} /></>
  );
}

function Replies() {
  const { data, isLoading, error } = useQuery({ queryKey: ["ui-home", "replies"], queryFn: () => listInbox({ filter: "needs_reply", limit: 5 }), refetchInterval: 60_000 });
  if (isLoading) return <Waiting />;
  if (error || !data) return <Failed />;
  if (!data.items.length) return <p>Nobody is waiting for an answer. New replies show up here.</p>;
  return (
    <><p>{data.needs_reply_total === 1 ? "One person is" : `${data.needs_reply_total} people are`} waiting to hear from you.</p>
      <ul className="tp-rows">{data.items.slice(0, 5).map((t) => (
        <li key={t.lead.id}><Link href={`/inbox?lead=${t.lead.id}`}><b>{threadName(t)}</b><span>{t.latest?.preview || relativeTime(t.last_inbound_at)}</span></Link></li>
      ))}</ul></>
  );
}

function Meetings() {
  const { meetings, isLoading, error } = useUpcoming();
  if (isLoading) return <Waiting />;
  if (error) return <Failed />;
  return <>{meetings.length > 0 && <p>You have {meetings.length} {meetings.length === 1 ? "call" : "calls"} coming up.</p>}<MeetingList meetings={meetings} /></>;
}

function Sending() {
  const now = useSending();
  if (!now) return <Waiting />;
  const sent = now.campaigns.reduce((n, c) => n + c.sent_today, 0);
  return (
    <><p>{sent ? `${sent} sent today.` : "Nothing has been sent today."} Open a campaign to pause or resume it.</p>
      <ul className="tp-rows">{now.campaigns.slice(0, 6).map((c) => (
        <li key={c.strategy_id}><Link href={`/campaigns?strategy=${c.strategy_id}`}><b>{c.name}</b><span>{c.state.replaceAll("_", " ")}</span></Link></li>
      ))}</ul></>
  );
}

function Found({ text }: { text?: string }) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["ui-home", "find", text ?? ""],
    queryFn: () => listAllLeads({ search: text, limit: 6, sort: text ? undefined : "created" }),
  });
  if (isLoading) return <Waiting />;
  if (error || !data) return <Failed />;
  if (!data.total) return <p>{text ? `Nobody matches “${text}”. Try a name or a company, or pick a question above.` : "Nobody has been found yet."}</p>;
  return (
    <><p>{text ? `${data.total} ${data.total === 1 ? "person matches" : "people match"} “${text}”.` : `${data.total.toLocaleString()} people so far. These are the newest.`}</p>
      <People leads={data.items} />
      <div className="tp-acts"><Link className="tp-btn" href="/leads">See everyone</Link></div></>
  );
}

export default function HomeH() {
  const { total } = useNeeds();
  const [answer, setAnswer] = useState<Answer>({ kind: "needs" });
  const [text, setText] = useState("");
  const pose = POSE[answer.kind];
  useEffect(() => { setPose(pose); return () => setPose("home"); }, [pose]);
  const ask = (next: Answer | null) => {
    if (!next) return;
    setAnswer(next);
    kickLogo();
  };
  return (
    <section className="tp-hero"><Gradient look={LOOKS.h!} />
      <div className="tp-ask">
        <BigLogo look={LOOKS.h!} />
        <h1>{needsTitle(total)}</h1>
        <form onSubmit={(e) => { e.preventDefault(); ask(readQuestion(text)); }}>
          <label htmlFor="tp-ask" className="sr-only">Ask a question or type a name</label>
          <input id="tp-ask" value={text} maxLength={200} autoComplete="off" onChange={(e) => setText(e.target.value)}
                 placeholder="Ask “who replied?” or type a name" />
          <button type="submit" className="tp-btn tp-pri">Ask</button>
        </form>
        <div className="tp-chips" role="group" aria-label="Common questions">
          {QUESTIONS.map((q) => (
            <button key={q.text} type="button" aria-pressed={q.answer.kind === answer.kind}
                    onClick={() => { setText(q.text); ask(q.answer); }}>{q.text}</button>
          ))}
        </div>
        <div className="tp-sheet" aria-live="polite" key={answer.kind + (answer.kind === "find" ? answer.text : "")}>
          {answer.kind === "needs" && <Needs />}
          {answer.kind === "replies" && <Replies />}
          {answer.kind === "meetings" && <Meetings />}
          {answer.kind === "sending" && <Sending />}
          {answer.kind === "people" && <Found />}
          {answer.kind === "find" && <Found text={answer.text} />}
        </div>
      </div>
    </section>
  );
}
