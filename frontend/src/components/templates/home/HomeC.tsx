"use client";

/** C, Your week: calls on a calendar, what needs you beside it. */

import Link from "next/link";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight } from "lucide-react";

import { listMeetings, type Meeting } from "@/lib/api/meetings";
import { needsTitle, useNeeds } from "../useNeeds";
import { Accordion } from "./HomeB";
import { AllClear, meetingName, useSending, useUpcoming } from "./parts";

const dayKey = (d: Date) => `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;

/** Monday to Friday of the week `offset` weeks from now, plus a weekend day
 *  only when something is booked on it. */
export function weekDays(now: Date, offset: number, meetings: Pick<Meeting, "start_at">[]): Date[] {
  const monday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - ((now.getDay() + 6) % 7) + offset * 7);
  const booked = new Set(meetings.map((m) => dayKey(new Date(m.start_at))));
  return Array.from({ length: 7 }, (_, i) => new Date(monday.getFullYear(), monday.getMonth(), monday.getDate() + i))
    .filter((d, i) => i < 5 || booked.has(dayKey(d)));
}

/** 9 to 5, stretched to fit any call outside it. */
export function hoursFor(meetings: Pick<Meeting, "start_at">[]): number[] {
  const starts = meetings.map((m) => new Date(m.start_at).getHours());
  const first = Math.min(9, ...starts);
  const last = Math.max(16, ...starts);
  return Array.from({ length: last - first + 1 }, (_, i) => first + i);
}

const hourText = (h: number) => `${h % 12 || 12} ${h < 12 ? "AM" : "PM"}`;

export default function HomeC() {
  const { items, total } = useNeeds();
  const { meetings: upcoming } = useUpcoming();
  const past = useQuery({ queryKey: ["meetings", "past"], queryFn: () => listMeetings({ upcoming: false }), refetchInterval: 60_000 });
  const sending = useSending();
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<string | null>(null);
  const now = new Date();
  const [picked, setPicked] = useState(dayKey(now));

  const all = [...upcoming, ...(past.data ?? []).filter((m) => m.status !== "cancelled")];
  const days = weekDays(now, offset, all);
  const inWeek = all.filter((m) => days.some((d) => dayKey(d) === dayKey(new Date(m.start_at))));
  const hours = hoursFor(inWeek);
  const sentToday = sending?.campaigns.reduce((n, c) => n + c.sent_today, 0);
  // On a phone one day is shown at a time.
  const phoneDay = days.some((d) => dayKey(d) === picked) ? picked : dayKey(days[0]);

  return (
    <div className="tp-week">
      <section>
        <header>
          <div>
            <h1>{inWeek.length === 0 ? "No calls" : inWeek.length === 1 ? "One call" : `${inWeek.length} calls`} {offset === 0 ? "this week" : offset === 1 ? "next week" : `the week of ${days[0].toLocaleDateString([], { month: "short", day: "numeric" })}`}</h1>
            <p>{inWeek.length ? "Pick a call to open it." : "Calls appear here as people book."}</p>
          </div>
          <div className="tp-acts">
            <button type="button" className="tp-round" aria-label="Previous week" onClick={() => setOffset((v) => v - 1)}><ChevronLeft size={20} aria-hidden="true" /></button>
            {offset !== 0 && <button type="button" className="tp-btn" onClick={() => setOffset(0)}>This week</button>}
            <button type="button" className="tp-round" aria-label="Next week" onClick={() => setOffset((v) => v + 1)}><ChevronRight size={20} aria-hidden="true" /></button>
          </div>
        </header>
        <div className="tp-days" role="group" aria-label="Day">
          {days.map((d) => (
            <button key={dayKey(d)} type="button" aria-pressed={dayKey(d) === phoneDay} onClick={() => setPicked(dayKey(d))}>
              {d.toLocaleDateString([], { weekday: "short" })}
            </button>
          ))}
        </div>
        <div className="tp-cal" style={{ "--days": days.length } as React.CSSProperties}>
          <div aria-hidden="true" className="tp-hours">{hours.map((h) => <span key={h}>{hourText(h)}</span>)}</div>
          {days.map((d) => {
            const key = dayKey(d);
            const today = key === dayKey(now);
            const calls = inWeek.filter((m) => dayKey(new Date(m.start_at)) === key);
            return (
              <section key={key} className={`${today ? "today" : ""}${key === phoneDay ? " picked" : ""}`}
                       aria-label={d.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" })}>
                <h2>{today ? "Today" : d.toLocaleDateString([], { weekday: "short", day: "numeric" })}</h2>
                <div style={{ gridTemplateRows: `repeat(${hours.length}, 72px)` }}>
                  {today && sentToday !== undefined && sentToday > 0 && !calls.some((m) => new Date(m.start_at).getHours() === hours[0]) &&
                    <p>{sentToday} sent today</p>}
                  {hours.map((h, row) => {
                    const here = calls.filter((m) => new Date(m.start_at).getHours() === h);
                    return here.length > 0 && (
                      <div key={h} style={{ gridRow: row + 1 }}>
                        {here.map((m) => (
                          <Link key={m.id} href={`/meetings/detail?id=${m.id}`}>
                            <b>{meetingName(m)}</b>
                            <span>{new Date(m.start_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</span>
                          </Link>
                        ))}
                      </div>
                    );
                  })}
                </div>
              </section>
            );
          })}
        </div>
      </section>
      <aside aria-label="Waiting for you">
        <h2>{needsTitle(total)}</h2>
        {items.length ? <Accordion items={items} open={open} onOpen={setOpen} /> : <AllClear />}
        {total > items.length && <Link href="/pending" className="tp-link">See all {total}</Link>}
      </aside>
    </div>
  );
}
