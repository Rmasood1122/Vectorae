"use client";

/** F, Layers: five layers from the offer to the meetings; lift one to work on it. */

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { motionPaused, setPose } from "../fx";
import { LOOKS } from "../looks";
import { BigLogo, Gradient } from "../Moving";
import { NEED_POSE, OFFER, TABS, type Pose } from "../pages";
import { needsTitle, useNeeds } from "../useNeeds";
import { AllClear, DecisionCard, MeetingList, useFacts, useUpcoming } from "./parts";

/** Bottom layer first, which is also the order the work happens in. */
const LAYERS: { pose: Pose; color: string }[] = [
  { pose: "research", color: "#c3fbd9" }, { pose: "people", color: "#7df0c4" }, { pose: "emails", color: "#6fe6e6" },
  { pose: "replies", color: "#7fd4ff" }, { pose: "meetings", color: "#8fb6ff" },
];
const pageOf = (pose: Pose) => (pose === "research" ? OFFER : TABS.find((t) => t.pose === pose)!);

export default function HomeF() {
  const { items, total, postpone } = useNeeds();
  const facts = useFacts();
  const { meetings } = useUpcoming();
  const [chosen, setChosen] = useState<Pose | null>(null);
  // Until a layer is chosen, the first thing that needs you decides.
  const pose = chosen ?? (items[0] ? NEED_POSE[items[0].category] : "emails");
  const page = pageOf(pose);
  const here = items.filter((n) => NEED_POSE[n.category] === pose);
  useEffect(() => { setPose(pose); return () => setPose("home"); }, [pose]);

  const stack = useRef<HTMLDivElement>(null);
  const tilt = (e: React.PointerEvent) => {
    if (e.pointerType !== "mouse" || motionPaused()) return;
    stack.current?.style.setProperty("--turn", `${((e.clientX / window.innerWidth - 0.5) * 20).toFixed(1)}deg`);
    stack.current?.style.setProperty("--tip", `${((e.clientY / window.innerHeight - 0.5) * -10).toFixed(1)}deg`);
  };
  return (
    <section className="tp-hero" onPointerMove={tilt}><Gradient look={LOOKS.f!} />
      <div className="tp-wrap tp-layers">
        <div className="tp-scene" role="group" aria-label="Layers of your outreach">
          <div ref={stack}>
            {LAYERS.map(({ pose: p, color }, i) => {
              const waiting = items.filter((n) => NEED_POSE[n.category] === p).length;
              return (
                <button key={p} type="button" aria-pressed={p === pose} onClick={() => setChosen(p)}
                        style={{ "--i": i, "--c": color } as React.CSSProperties}>
                  <span>{pageOf(p).label}{facts[p] && <small>{facts[p]}</small>}</span>
                  {waiting > 0 && <em>{waiting} for you</em>}
                </button>
              );
            })}
          </div>
        </div>
        <div className="tp-pane">
          <header>
            <div><h1>{page.label}</h1>
              <p>{total === 0 ? "Nothing is waiting for you." : here.length ? needsTitle(total) + " in all." : `Nothing waiting here. ${needsTitle(total)} on other layers.`}</p></div>
            <BigLogo look={LOOKS.f!} />
          </header>
          {here[0] ? <DecisionCard key={here[0].id} item={here[0]} onLater={here.length > 1 ? () => postpone(here[0].id) : undefined} />
            : pose === "meetings" ? <MeetingList meetings={meetings} />
              : total === 0 && <AllClear />}
          <div className="tp-acts">
            <Link className="tp-btn" href={page.href}>Open {page.label.toLowerCase()}</Link>
            {total > 0 && !here.length && items[0] &&
              <button type="button" className="tp-btn tp-pri" onClick={() => setChosen(NEED_POSE[items[0].category])}>Show what needs me</button>}
          </div>
        </div>
      </div>
    </section>
  );
}
