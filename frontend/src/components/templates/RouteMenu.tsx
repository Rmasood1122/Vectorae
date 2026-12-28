"use client";

/** Template B's menu: the path from the offer to a meeting, as the logo's curve. */

import Link from "next/link";

import { NEED_POSE, OFFER, TABS, type Pose } from "./pages";
import { useNeeds } from "./useNeeds";

const PATH = "M90,96 C150,236 330,262 500,196 S790,72 910,66";
/** Where each stop sits on the curve, in percent (measured from PATH). */
const STOPS: { pose: Pose; x: number; y: number; up: boolean; color: string }[] = [
  { pose: "research", x: 9, y: 32, up: true, color: "#1fd6ff" },
  { pose: "people", x: 29.5, y: 76.4, up: true, color: "#2f9bff" },
  { pose: "emails", x: 50, y: 65.3, up: true, color: "#3f6dff" },
  { pose: "replies", x: 70.5, y: 38.4, up: false, color: "#6a4dff" },
  { pose: "meetings", x: 91, y: 22, up: false, color: "#a05bff" },
];
const page = (pose: Pose) => (pose === "research" ? OFFER : TABS.find((t) => t.pose === pose)!);

export function RouteMenu({ at, hidden }: { at?: Pose; hidden: ReadonlySet<string> }) {
  const { items } = useNeeds();
  const here = STOPS.findIndex((s) => s.pose === at);
  const lit = here < 0 ? 100 : STOPS[here].x;
  return (
    <nav className="tp-line" aria-label="Main navigation">
      <svg viewBox="0 0 1000 300" preserveAspectRatio="none" aria-hidden="true"><path d={PATH} stroke="#2a3180" /></svg>
      <svg viewBox="0 0 1000 300" preserveAspectRatio="none" aria-hidden="true" className="tp-lit"
           style={{ clipPath: `inset(-60px ${100 - lit}% -60px -40px)` }}>
        <defs>
          <linearGradient id="tp-route" gradientUnits="userSpaceOnUse" x1="90" x2="910" y1="0" y2="0">
            <stop stopColor="#1fd6ff" /><stop offset=".5" stopColor="#3f6dff" /><stop offset="1" stopColor="#a05bff" />
          </linearGradient>
        </defs>
        <path d={PATH} stroke="url(#tp-route)" />
      </svg>
      {STOPS.filter((s) => !hidden.has(page(s.pose).href)).map((s) => {
        const waiting = items.filter((n) => NEED_POSE[n.category] === s.pose).length;
        const passed = here < 0 || STOPS.indexOf(s) < here;
        return (
          <Link key={s.pose} href={page(s.pose).href} aria-current={s.pose === at ? "page" : undefined}
                className={`tp-stop ${s.up ? "up" : "down"}${passed ? " past" : ""}`}
                style={{ left: `${s.x}%`, "--y": `${s.y}%`, "--stop": s.color } as React.CSSProperties}>
            <i aria-hidden="true" />
            <span><b>{s.pose === "research" ? "Offer" : page(s.pose).label}</b>
              {waiting > 0 && <em>{waiting}<span> need{waiting === 1 ? "s" : ""} you</span></em>}</span>
          </Link>
        );
      })}
    </nav>
  );
}
