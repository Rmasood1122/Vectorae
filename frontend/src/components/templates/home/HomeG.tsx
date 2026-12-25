"use client";

/** G, Live map: what needs you, beside a map of where your newest US leads are.
 *  The moving lights are decoration; the circles and numbers are data. */

import Link from "next/link";
import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { listAllLeads } from "@/lib/api/leads";
import type { LeadOut } from "@/lib/api/types";
import { fit, rampCss, type Painter } from "../fx";
import { LOOKS } from "../looks";
import { BigLogo, Gradient, Painted } from "../Moving";
import { needsTitle, useNeeds } from "../useNeeds";
import { US_DOTS, US_STATES } from "../usMap";
import { Accordion } from "./HomeB";
import { AllClear } from "./parts";
import { leadState } from "./states";

const LOOK = LOOKS.g!;
/** The most rows one request may return (GET /leads). */
const NEWEST = 200;

function mapPainter(places: { x: number; y: number }[]): Painter {
  const home = { x: 4, y: 96 };
  return (g, { width: w, height: h, t }) => {
    fit(g, w, h);
    const k = w / 160;
    for (let i = 0; i < US_DOTS.length; i += 2) {
      const x = US_DOTS[i];
      const y = US_DOTS[i + 1];
      g.fillStyle = `rgba(175,205,255,${0.3 + 0.4 * Math.max(0, Math.sin(Math.hypot(x - home.x, y - home.y) * 0.11 - t * 1.6))})`;
      g.beginPath();
      g.arc(x * k, y * k, k * 0.62, 0, 7);
      g.fill();
    }
    places.forEach((p, i) => {
      const mid = { x: (home.x + p.x) / 2, y: Math.min(home.y, p.y) - 8 - i };
      const at = (v: number) => {
        const q = 1 - v;
        return [(q * q * home.x + 2 * q * v * mid.x + v * v * p.x) * k, (q * q * home.y + 2 * q * v * mid.y + v * v * p.y) * k];
      };
      const u = (t * 0.22 + i * 0.29) % 1.5;
      for (let s = 0; u < 1 && s < 16; s += 1) {
        const [x, y] = at(Math.max(0, u - s * 0.012));
        g.fillStyle = rampCss(LOOK.pal, i / Math.max(1, places.length), 1 - s / 16);
        g.beginPath();
        g.arc(x, y, 3.6 - s * 0.18, 0, 7);
        g.fill();
      }
    });
  };
}

export default function HomeG() {
  const { items, total } = useNeeds();
  const [open, setOpen] = useState<string | null>(null);
  const [picked, setPicked] = useState<string | null>(null);
  const leads = useQuery({ queryKey: ["ui-home", "newest-leads"], queryFn: () => listAllLeads({ limit: NEWEST, sort: "created" }), staleTime: 5 * 60_000 });
  const { places, painter, unplaced, count } = useMemo(() => {
    const rows = leads.data?.items ?? [];
    const by = new Map<string, LeadOut[]>();
    for (const lead of rows) {
      const code = leadState(lead);
      if (code) by.set(code, [...(by.get(code) ?? []), lead]);
    }
    const onMap = US_STATES.filter((s) => by.has(s.code) && s.code !== "AK" && s.code !== "HI")
      .map((s) => ({ ...s, leads: by.get(s.code)! })).sort((a, b) => b.leads.length - a.leads.length);
    const drawn = onMap.reduce((n, s) => n + s.leads.length, 0);
    return { places: onMap, painter: mapPainter(onMap.slice(0, 12)), unplaced: rows.length - drawn, count: rows.length };
  }, [leads.data]);
  const most = places[0]?.leads.length ?? 1;
  const state = places.find((p) => p.code === picked);

  return (
    <section className="tp-hero"><Gradient look={LOOK} />
      <div className="tp-geo">
        <div>
          <div className="tp-hello"><BigLogo look={LOOK} /><h1>{needsTitle(total)}</h1></div>
          <div className="tp-sheet">
            {items.length ? <Accordion items={items} open={open} onOpen={setOpen} max={6} /> : <AllClear />}
            {total > items.length || items.length > 6 ? <Link href="/pending" className="tp-link">See all {total}</Link> : null}
          </div>
        </div>
        <div>
          <div className="tp-map">
            <Painted painter={painter} />
            {places.map((p) => (
              <button key={p.code} type="button" aria-pressed={p.code === picked}
                      aria-label={`${p.name}: ${p.leads.length} ${p.leads.length === 1 ? "person" : "people"}`}
                      onClick={() => setPicked(p.code === picked ? null : p.code)}
                      style={{ left: `${(p.x / 160) * 100}%`, top: `${p.y}%`, "--size": `${26 + 22 * Math.sqrt(p.leads.length / most)}px` } as React.CSSProperties}>
                <span>{p.leads.length}</span>
              </button>
            ))}
          </div>
          <div className="tp-sheet tp-place" aria-live="polite">
            {state ? (
              <><h2>{state.name}</h2>
                <ul className="tp-rows">{state.leads.slice(0, 5).map((l) => (
                  <li key={l.id}><Link href={`/leads/detail?id=${l.id}`}><b>{l.full_name ?? l.email ?? "Unnamed"}</b><span>{[l.title, l.company].filter(Boolean).join(" at ")}</span></Link></li>
                ))}</ul>
                {state.leads.length > 5 && <p>and {state.leads.length - 5} more</p>}</>
            ) : <p>{leads.isLoading ? "Loading your people…" : leads.error ? "Your people could not be loaded for the map."
              : places.length ? `Where your newest ${count} people are. Pick a state to see who.${unplaced ? ` ${unplaced} have no mainland US state on record.` : ""}`
                : "The map fills in when your leads have a US state on record."}</p>}
          </div>
        </div>
      </div>
    </section>
  );
}
