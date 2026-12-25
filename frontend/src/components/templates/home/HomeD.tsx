"use client";

/** D, Aurora: swipe through what needs you. */

import { useRef } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";

import { motionPaused } from "../fx";
import { LOOKS } from "../looks";
import { BigLogo, Gradient } from "../Moving";
import { needsTitle, useNeeds } from "../useNeeds";
import { AllClear, DecisionCard } from "./parts";

export default function HomeD() {
  const { items, total } = useNeeds();
  const reel = useRef<HTMLDivElement>(null);
  const slide = (by: number) => {
    const el = reel.current;
    const step = (el?.firstElementChild as HTMLElement | null)?.offsetWidth ?? 0;
    el?.scrollBy({ left: by * (step + 22), behavior: motionPaused() ? "auto" : "smooth" });
  };
  return (
    <>
      <section className="tp-hero"><Gradient look={LOOKS.d!} />
        <BigLogo look={LOOKS.d!} />
        <h1>{needsTitle(total)}</h1>
        <p>{total ? "Swipe through them and decide." : "Nothing is waiting for your decision."}</p>
      </section>
      <div ref={reel} className="tp-reel" tabIndex={0} role="group" aria-label="Waiting for you">
        {items.length ? items.map((n) => <DecisionCard key={n.id} item={n} />) : <AllClear />}
      </div>
      {items.length > 1 && (
        <div className="tp-arrows">
          <button type="button" className="tp-round" aria-label="Previous" onClick={() => slide(-1)}><ChevronLeft size={22} aria-hidden="true" /></button>
          <span>{total} waiting</span>
          <button type="button" className="tp-round" aria-label="Next" onClick={() => slide(1)}><ChevronRight size={22} aria-hidden="true" /></button>
        </div>
      )}
    </>
  );
}
