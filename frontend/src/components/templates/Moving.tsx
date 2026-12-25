"use client";

/** The moving parts of templates D to H: gradient, logo, pause button. */

import { useEffect, useRef, useSyncExternalStore } from "react";
import { Pause, Play } from "lucide-react";

import { useBranding } from "@/lib/branding";
import { MOTION_EVENT, gradientPainter, kickLogo, logoPainter, motionPaused, paint, setMotionPaused, type Painter } from "./fx";
import type { Look } from "./looks";
import type { Pose } from "./pages";

/** A canvas the engine keeps painted. Decorative: always hidden from readers. */
export function Painted({ painter, className }: { painter: Painter; className?: string }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => (ref.current ? paint(ref.current, painter) : undefined), [painter]);
  return <canvas ref={ref} aria-hidden="true" className={className} />;
}

export function Gradient({ look }: { look: Look }) {
  const ref = useRef<Painter>();
  ref.current ??= gradientPainter(look.gradient, look.base);
  return <Painted painter={ref.current} className="tp-gradient" />;
}

export function LiveLogo({ look, pose, onWhite }: { look: Look; pose?: Pose; onWhite?: boolean }) {
  const key = `${look.style}${pose ?? ""}${onWhite ? "w" : ""}`;
  const ref = useRef<{ key: string; painter: Painter }>();
  if (ref.current?.key !== key) {
    ref.current = { key, painter: logoPainter(look.style, (onWhite && look.onWhite) || look.pal, pose) };
  }
  return <Painted painter={ref.current.painter} className="tp-logo-canvas" />;
}

/** The large logo you can play with. A white-label brand shows its own. */
export function BigLogo({ look }: { look: Look }) {
  const brand = useBranding();
  if (brand.white_label) {
    return brand.logo_url
      ? <span className="tp-big tp-disc"><img src={brand.logo_url} alt="" /></span>
      : null;
  }
  return (
    <button type="button" className={`tp-big${look.disc ? " tp-disc" : ""}`} onClick={kickLogo}
            aria-label="Play with the logo">
      <LiveLogo look={look} />
    </button>
  );
}

const subscribe = (onChange: () => void) => {
  window.addEventListener(MOTION_EVENT, onChange);
  return () => window.removeEventListener(MOTION_EVENT, onChange);
};

export const useMotionPaused = () => useSyncExternalStore(subscribe, motionPaused, () => false);

export function MotionButton() {
  const off = useMotionPaused();
  return (
    <button type="button" className="tp-round" onClick={() => setMotionPaused(!off)}
            aria-label={off ? "Play motion" : "Pause motion"}>
      {off ? <Play size={20} aria-hidden="true" /> : <Pause size={20} aria-hidden="true" />}
    </button>
  );
}
