"use client";

/** E, Orbit: every page circles the logo; the next decision is beside it. */

import Link from "next/link";

import { useBranding } from "@/lib/branding";
import { fit, rampCss, setPose, type Painter } from "../fx";
import { LOOKS } from "../looks";
import { BigLogo, Gradient, LiveLogo, Painted } from "../Moving";
import { NEED_POSE, OFFER, TABS, type Pose } from "../pages";
import { needsTitle, useNeeds } from "../useNeeds";
import { AllClear, DecisionCard, useFacts } from "./parts";

const LOOK = LOOKS.e!;
const NODES: { pose: Pose; angle: number }[] = [
  { pose: "research", angle: -118 }, { pose: "people", angle: -28 }, { pose: "emails", angle: 30 },
  { pose: "replies", angle: 112 }, { pose: "meetings", angle: -172 },
];
const spot = (angle: number) => {
  const r = (angle * Math.PI) / 180;
  return { left: `${50 + Math.cos(r) * 40}%`, top: `${50 + Math.sin(r) * 39}%` };
};

/** Rings and the comets on them: [radius x, radius y, speed, comets]. */
const RINGS = [[0.29, 0.28, 0.5, 3], [0.4, 0.39, -0.22, 5], [0.485, 0.475, 0.14, 7]];
const rings: Painter = (g, { width: w, height: h, t }) => {
  fit(g, w, h);
  RINGS.forEach(([a, b, speed, count], r) => {
    g.strokeStyle = `rgba(255,150,215,${r === 1 ? 0.38 : 0.2})`;
    g.lineWidth = r === 1 ? 1.6 : 1;
    g.beginPath();
    g.ellipse(w / 2, h / 2, w * a, h * b, 0, 0, 7);
    g.stroke();
    for (let i = 0; i < count; i += 1) {
      for (let q = 0; q < 9; q += 1) {
        const at = t * speed + (i * 6.283) / count - q * 0.035 * Math.sign(speed);
        g.fillStyle = rampCss(LOOK.pal, i / count, 1 - q / 9);
        g.beginPath();
        g.arc(w / 2 + Math.cos(at) * w * a, h / 2 + Math.sin(at) * h * b, 4 - q * 0.35, 0, 7);
        g.fill();
      }
    }
  });
};

export default function HomeE() {
  const { items, total, postpone } = useNeeds();
  const facts = useFacts();
  const { white_label: branded } = useBranding();
  const first = items[0];
  return (
    <section className="tp-hero"><Gradient look={LOOK} />
      <div className="tp-orbit">
        <nav aria-label="Your outreach">
          <Painted painter={rings} className="tp-rings" />
          <BigLogo look={LOOK} />
          {NODES.map(({ pose, angle }) => {
            const page = pose === "research" ? OFFER : TABS.find((t) => t.pose === pose)!;
            const waiting = items.filter((n) => NEED_POSE[n.category] === pose).length;
            const Icon = page.icon;
            return (
              <Link key={pose} href={page.href} style={spot(angle)} className="tp-node"
                    onPointerEnter={() => setPose(pose)} onPointerLeave={() => setPose("home")}
                    onFocus={() => setPose(pose)} onBlur={() => setPose("home")}>
                {branded ? <Icon size={40} aria-hidden="true" /> : <LiveLogo look={LOOK} pose={pose} />}
                <b>{page.label}</b>
                {waiting > 0 ? <em>{waiting} need{waiting === 1 ? "s" : ""} you</em> : facts[pose] && <span>{facts[pose]}</span>}
              </Link>
            );
          })}
        </nav>
        <div>
          <h1>{needsTitle(total)}</h1>
          {first ? <DecisionCard key={first.id} item={first} onLater={items.length > 1 ? () => postpone(first.id) : undefined} /> : <AllClear />}
          {total > 1 && <Link href="/pending" className="tp-link">See all {total}</Link>}
        </div>
      </div>
    </section>
  );
}
