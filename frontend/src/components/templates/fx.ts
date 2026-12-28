/**
 * The motion engine for templates D to H: one logo that changes shape for each
 * page, drawn in five styles, and slow moving gradients.
 *
 * One animation frame loop serves every canvas on the page and stops when none
 * is mounted. With motion off (the system's reduced-motion setting, or the
 * pause button) each canvas is drawn once, still.
 */

import type { Pose } from "./pages";

export type LogoStyle = "flow" | "dust" | "deep" | "led" | "string";
type Pt = [number, number];
type Dot = [number, number, number];
interface Shape { s: [Pt[], Pt[], Pt[]]; d: [Dot, Dot]; w: number }
interface Particle { x: number; y: number; vx: number; vy: number; a: number; r: number; u: number; j: number }
export interface Memory { count: number; dust?: Particle[] }

const N = 48;
const box = (y: number, b: number) =>
  `M18 ${y} H82 Q90 ${y} 90 ${y + 8} V${b - 8} Q90 ${b} 82 ${b} H18 Q10 ${b} 10 ${b - 8} V${y + 8} Q10 ${y} 18 ${y}`;

/** Left arm, right arm, swoosh, two dots, line width; in a 100 by 100 box. */
const RAW: Record<Pose, [string, string, string, [Dot, Dot], number]> = {
  home: ["M20 20 L48 76", "M82 16 L52 76", "M12 60 C8 90 56 84 88 44", [[90, 36, 6.5], [50, 80, 0]], 13],
  people: ["M8 88 C8 58 58 58 58 88", "M66 60 C82 58 92 68 92 84", "M58 88 C58 58 8 58 8 88", [[33, 38, 15], [68, 33, 11]], 9.5],
  emails: ["M15 31 L50 57", "M85 31 L50 57", box(24, 78), [[89, 23, 8], [50, 57, 0]], 8.5],
  replies: ["M35 32 L50 56", "M67 30 L50 56", "M20 14 H80 Q90 14 90 24 V62 Q90 72 80 72 H48 L28 90 V72 H20 Q10 72 10 62 V24 Q10 14 20 14", [[50, 56, 0], [50, 56, 0]], 8.5],
  meetings: ["M32 56 L46 70", "M71 43 L46 70", box(20, 86), [[32, 19, 6], [68, 19, 6]], 8.5],
  research: ["M64 64 L90 90", "M31 38 C34 30 42 26 50 28", "M44 12 A31 31 0 1 1 43.9 12", [[44, 44, 7], [44, 44, 0]], 9],
};

const mix = (a: number, b: number, t: number) => a + (b - a) * t;
const clamp = (t: number) => Math.max(0, Math.min(1, t));
const ease = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);

let shapes: Record<Pose, Shape> | null = null;
function poses(): Record<Pose, Shape> {
  if (shapes) return shapes;
  const el = document.createElementNS("http://www.w3.org/2000/svg", "path");
  const sample = (d: string): Pt[] => {
    el.setAttribute("d", d);
    const length = el.getTotalLength();
    return Array.from({ length: N }, (_, i) => {
      const p = el.getPointAtLength((length * i) / (N - 1));
      return [p.x, p.y] as Pt;
    });
  };
  shapes = Object.fromEntries(
    Object.entries(RAW).map(([k, [a, b, c, d, w]]) => [k, { s: [sample(a), sample(b), sample(c)], d, w }]),
  ) as Record<Pose, Shape>;
  return shapes;
}

/** The far end of a stroke follows a little later than the near end. */
function blend(a: Shape, b: Shape, t: number): Shape {
  if (t >= 1) return b;
  return {
    s: a.s.map((stroke, j) => stroke.map((p, i) => {
      const u = ease(clamp(t * 1.35 - (0.35 * i) / N));
      const q = b.s[j][i];
      return [mix(p[0], q[0], u), mix(p[1], q[1], u)] as Pt;
    })) as Shape["s"],
    d: a.d.map((p, i) => p.map((v, k) => mix(v, b.d[i][k], ease(t)))) as Shape["d"],
    w: mix(a.w, b.w, ease(t)),
  };
}

const hex = (h: string) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
const rgba = (c: number[], a = 1) => `rgba(${c.map(Math.round).join(",")},${a})`;
export function ramp(pal: string[], t: number): number[] {
  const at = clamp(t) * (pal.length - 1);
  const i = Math.min(pal.length - 2, Math.floor(at));
  const b = hex(pal[i + 1]);
  return hex(pal[i]).map((v, k) => mix(v, b[k], at - i));
}
export const rampCss = (pal: string[], t: number, alpha = 1) => rgba(ramp(pal, t), alpha);

const rnd = (i: number) => {
  const v = Math.sin(i * 127.1 + 3) * 43758.5453;
  return v - Math.floor(v);
};

function trace(g: CanvasRenderingContext2D, points: Pt[]) {
  g.beginPath();
  points.forEach((q, i) => (i ? g.lineTo(q[0], q[1]) : g.moveTo(q[0], q[1])));
}
function dot(g: CanvasRenderingContext2D, x: number, y: number, r: number) {
  g.beginPath();
  g.arc(x, y, Math.max(0, r), 0, 7);
  g.fill();
}

/** Draw a shape into a 100 by 100 box. `m` is the pointer in that box. */
function drawLogo(
  g: CanvasRenderingContext2D, o: Shape, style: LogoStyle, pal: string[], t: number,
  m: Pt | null, memory: Memory, kick: number,
) {
  g.save();
  g.lineCap = "round";
  g.lineJoin = "round";
  const lean = (v: number) => Math.max(-1.4, Math.min(1.4, v));
  const k = lean(m ? (m[0] - 50) / 50 : Math.sin(t * 0.7) * 0.25);
  const l = lean(m ? (m[1] - 50) / 50 : Math.cos(t * 0.6) * 0.2);
  g.translate(50, 50);
  g.rotate(kick * Math.sin(t * 16) * 0.16 + k * 0.05);
  g.scale(1 + kick * 0.12, 1 + kick * 0.12);
  g.translate(-50 + k * 2.5, -50 + l * 2.5);
  const across = (a: string, b: string, dx: number) => {
    const q = g.createLinearGradient(20 + dx, 10, 80 + dx, 95);
    q.addColorStop(0, a);
    q.addColorStop(1, b);
    return q;
  };
  const sway = Math.sin(t * 0.9) * 22;
  const paint = [across(pal[0], pal[1], sway), across(pal[3], pal[2], -sway), across(pal[1], pal[3], sway)];

  if (style === "flow") {
    o.s.forEach((p, j) => {
      g.lineWidth = o.w * (j === 2 ? 0.62 : 1);
      g.strokeStyle = paint[j];
      trace(g, p);
      g.stroke();
    });
    o.d.forEach((d, i) => {
      if (d[2] <= 0.2) return;
      g.fillStyle = i ? pal[0] : pal[3];
      dot(g, d[0] + k * 2, d[1] + l * 2, d[2] * (1 + Math.sin(t * 2 + i) * 0.05));
    });
  } else if (style === "deep") {
    for (let z = 11; z >= 0; z -= 1) {
      g.save();
      g.translate(-k * z * 0.75 - z * 0.25, z * 0.7 - l * z * 0.3);
      o.s.forEach((p, j) => {
        g.lineWidth = o.w * (j === 2 ? 0.72 : 1);
        g.strokeStyle = z ? rgba(ramp(pal, j * 0.33 + 0.1).map((v) => v * (0.42 + 0.02 * (11 - z)))) : paint[j];
        trace(g, p);
        g.stroke();
      });
      o.d.forEach((d, i) => {
        if (d[2] <= 0.2) return;
        g.fillStyle = z ? rgba(hex(pal[i ? 0 : 2]).map((v) => v * 0.5)) : pal[i ? 0 : 3];
        dot(g, d[0], d[1], d[2]);
      });
      g.restore();
    }
  } else if (style === "dust") {
    const count = memory.count;
    memory.dust ??= Array.from({ length: count }, (_, i) => ({
      x: 50 + Math.cos(i) * 60, y: 50 + Math.sin(i * 1.7) * 60, vx: 0, vy: 0,
      a: rnd(i) * 6.283, r: rnd(i + 0.37), u: rnd(i + 0.71), j: rnd(i + 0.13),
    }));
    memory.dust.forEach((q, i) => {
      const dd = o.d[i % 2];
      let tx: number;
      let ty: number;
      if (i % (dd[2] > 9 ? 3 : 9) === 0 && dd[2] > 0.5) {
        const r = dd[2] * Math.sqrt(q.r);
        tx = dd[0] + Math.cos(q.a) * r;
        ty = dd[1] + Math.sin(q.a) * r;
      } else {
        const j = q.j < 0.27 ? 0 : q.j < 0.54 ? 1 : 2;
        const at = q.u * (N - 1);
        const a = o.s[j][Math.floor(at)];
        const b = o.s[j][Math.ceil(at)];
        const r = o.w * 0.5 * (j === 2 ? 0.6 : 1) * Math.sqrt(q.r);
        tx = mix(a[0], b[0], at % 1) + Math.cos(q.a) * r;
        ty = mix(a[1], b[1], at % 1) + Math.sin(q.a) * r;
      }
      q.vx += (tx + Math.sin(t * 1.6 + i) * 0.5 - q.x) * 0.05;
      q.vy += (ty + Math.cos(t * 1.4 + i) * 0.5 - q.y) * 0.05;
      if (m) {
        const ex = q.x - m[0];
        const ey = q.y - m[1];
        const e = ex * ex + ey * ey;
        if (e < 240) {
          const f = (((240 - e) / 240) * 0.75) / (Math.sqrt(e) + 1);
          q.vx += ex * f;
          q.vy += ey * f;
        }
      }
      if (kick > 0.9) {
        q.vx += Math.cos(q.a) * 2.4;
        q.vy += Math.sin(q.a) * 2.4;
      }
      q.vx *= 0.82;
      q.vy *= 0.82;
      q.x += q.vx;
      q.y += q.vy;
      g.fillStyle = rgba(ramp(pal, (q.x + q.y) / 200));
      dot(g, q.x, q.y, (0.55 + q.j * 0.8) * (count < 900 ? 1.55 : 1));
    });
  } else if (style === "led") {
    const G = 27;
    const W = 100 / G;
    const lamps: Dot[] = o.s.flatMap((p, j) => p.map((q) => [q[0], q[1], o.w * (j === 2 ? 0.42 : 0.55)] as Dot));
    o.d.forEach((d) => { if (d[2] > 0.2) lamps.push(d); });
    for (let y = 0; y < G; y += 1) {
      for (let x = 0; x < G; x += 1) {
        const cx = (x + 0.5) * W;
        const cy = (y + 0.5) * W;
        let v = 0;
        for (const q of lamps) {
          const e = Math.hypot(q[0] - cx, q[1] - cy);
          if (e < q[2] + 2.4) v = Math.max(v, 1 - Math.max(0, e - q[2]) / 2.4);
        }
        const near = m ? Math.max(0, 1 - Math.hypot(m[0] - cx, m[1] - cy) / 20) * 0.5 : 0;
        const wave = 0.82 + 0.18 * Math.sin(t * 3 - (x + y) * 0.35);
        g.fillStyle = v > 0.05
          ? rgba(ramp(pal, (x + y) / (2 * G)), Math.min(1, v * wave + 0.1))
          : `rgba(255,255,255,${0.07 + near})`;
        dot(g, cx, cy, W * (0.2 + 0.2 * v + near * 0.2));
      }
    }
  } else {
    const strands = 7;
    for (let h = 0; h < strands; h += 1) {
      o.s.forEach((p, j) => {
        const off = ((h - (strands - 1) / 2) * o.w * (j === 2 ? 0.75 : 1.05)) / (strands - 1);
        g.lineWidth = 1.15;
        g.strokeStyle = rgba(ramp(pal, (h / (strands - 1)) * 0.55 + j * 0.22 + 0.08 * Math.sin(t + j)));
        g.beginPath();
        p.forEach((q, i) => {
          const a = p[Math.max(0, i - 1)];
          const b = p[Math.min(N - 1, i + 1)];
          const length = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
          const pluck = 1 + kick * 5 + (m ? Math.max(0, 1 - Math.hypot(q[0] - m[0], q[1] - m[1]) / 26) * 4 : 0);
          const shift = off + Math.sin(t * 2.6 + i * 0.28 + h * 0.5) * pluck * 0.5;
          const x = q[0] - ((b[1] - a[1]) / length) * shift;
          const y = q[1] + ((b[0] - a[0]) / length) * shift;
          if (i) g.lineTo(x, y); else g.moveTo(x, y);
        });
        g.stroke();
      });
    }
    o.d.forEach((d, i) => {
      for (let r = d[2]; r > 0.6; r -= 2.1) {
        g.lineWidth = 1.15;
        g.strokeStyle = rgba(ramp(pal, i * 0.6 + r / 30));
        g.beginPath();
        g.arc(d[0], d[1], r, 0, 7);
        g.stroke();
      }
    });
  }
  g.restore();
}

/** Slow colour, drawn small and scaled up by the browser. */
export function drawGradient(
  g: CanvasRenderingContext2D, w: number, h: number, pal: string[], base: string, t: number, m: Pt | null,
) {
  g.fillStyle = base;
  g.fillRect(0, 0, w, h);
  pal.forEach((c, i) => {
    const a = i * 1.7;
    const side = i % 2 ? 1 : -1;
    const x = w * (0.5 + 0.46 * Math.sin(t * 0.16 * (1 + i * 0.13) + a)) + (m ? (m[0] - 0.5) * w * 0.16 * side : 0);
    const y = h * (0.5 + 0.5 * Math.cos(t * 0.13 * (1 + i * 0.17) + a * 1.3)) + (m ? (m[1] - 0.5) * h * 0.2 * side : 0);
    const r = Math.max(w, h) * (0.52 - 0.04 * i);
    const q = g.createRadialGradient(x, y, 0, x, y, r);
    const v = hex(c);
    q.addColorStop(0, rgba(v, 0.95));
    q.addColorStop(0.45, rgba(v, 0.5));
    q.addColorStop(1, rgba(v, 0));
    g.fillStyle = q;
    g.fillRect(0, 0, w, h);
  });
}

// ---------------------------------------------------------------- the loop --

/** Draws one canvas. `t` is seconds of motion, `still` = draw the resting state. */
export type Painter = (g: CanvasRenderingContext2D, info: {
  width: number; height: number; t: number; still: boolean; pointer: Pt | null;
}) => void;

const clients = new Map<HTMLCanvasElement, Painter>();
let running = 0;
let last = 0;
let clock = 0;
let kick = 0;
let pointer: Pt | null = null;
let from: Pose = "home";
let to: Pose = "home";
let turned = -9;

const PAUSE_KEY = "vectorae.motion_paused";
export const MOTION_EVENT = "vectorae:motion";
let paused: boolean | null = null;

/** True when nothing should move. The person's own pause button wins over the
 *  system setting, in both directions. Never throws. */
export function motionPaused(): boolean {
  if (paused !== null) return paused;
  try {
    const saved = window.localStorage.getItem(PAUSE_KEY);
    if (saved !== null) return saved === "1";
  } catch {
    /* blocked storage: fall through to the system setting */
  }
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
}

export function setMotionPaused(value: boolean): void {
  paused = value;
  try {
    window.localStorage.setItem(PAUSE_KEY, value ? "1" : "0");
  } catch {
    /* applies until the page is closed */
  }
  kick = 0;
  turned = clock - 9;
  wake();
  window.dispatchEvent(new Event(MOTION_EVENT));
}

function paintOne(canvas: HTMLCanvasElement, painter: Painter, still: boolean) {
  const rect = canvas.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  if (!still && (rect.bottom < 0 || rect.top > window.innerHeight)) return;
  const g = canvas.getContext("2d");
  if (!g) return;
  painter(g, {
    width: rect.width, height: rect.height, t: clock, still,
    pointer: pointer && !still ? [pointer[0] - rect.left, pointer[1] - rect.top] : null,
  });
}

function frame(now: number) {
  running = 0;
  if (!clients.size) return;
  const still = motionPaused();
  if (!still) {
    clock += Math.min(0.05, (now - last) / 1000);
    kick *= 0.93;
  }
  last = now;
  clients.forEach((painter, canvas) => paintOne(canvas, painter, still));
  if (!still) running = requestAnimationFrame(frame);
}

function wake() {
  if (!running && clients.size) running = requestAnimationFrame(frame);
}

function onPointer(e: PointerEvent) { pointer = [e.clientX, e.clientY]; }
function onLeave() { pointer = null; }

/** Keep a canvas painted until the returned function is called. */
export function paint(canvas: HTMLCanvasElement, painter: Painter): () => void {
  if (!clients.size) {
    window.addEventListener("pointermove", onPointer, { passive: true });
    document.addEventListener("pointerleave", onLeave);
    window.addEventListener("resize", wake);
  }
  clients.set(canvas, painter);
  wake();
  return () => {
    clients.delete(canvas);
    if (clients.size) return;
    cancelAnimationFrame(running);
    running = 0;
    window.removeEventListener("pointermove", onPointer);
    document.removeEventListener("pointerleave", onLeave);
    window.removeEventListener("resize", wake);
  };
}

/** Turn every logo that follows the page into this page's shape. */
export function setPose(pose: Pose): void {
  if (pose === to) return;
  from = to;
  to = pose;
  turned = motionPaused() ? clock - 9 : clock;
  wake();
}

export function kickLogo(): void {
  if (!motionPaused()) kick = 1;
}

/** Size the drawing buffer to the screen and scale to CSS pixels. */
export function fit(g: CanvasRenderingContext2D, width: number, height: number): void {
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const w = Math.round(width * dpr);
  const h = Math.round(height * dpr);
  if (g.canvas.width !== w) g.canvas.width = w;
  if (g.canvas.height !== h) g.canvas.height = h;
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, width, height);
}

/** A painter for one logo. `fixed` keeps one shape; otherwise it follows the page. */
export function logoPainter(style: LogoStyle, pal: string[], fixed?: Pose): Painter {
  const memory: Memory = { count: 0 };
  return (g, { width, t, still, pointer: p }) => {
    const all = poses();
    const shape = fixed ? all[fixed] : blend(all[from], all[to], clamp((clock - turned) / 0.75));
    memory.count ||= width < 120 ? 420 : 900;
    const scale = width / 116;
    const m: Pt | null = p ? [p[0] / scale - 8, p[1] / scale - 8] : null;
    const near = m && Math.hypot(m[0] - 50, m[1] - 50) < 320 ? m : null;
    // Particles start scattered: with motion off, settle them before showing.
    for (let i = 0; still && style === "dust" && i < 60; i += 1) {
      g.setTransform(0, 0, 0, 0, 0, 0);
      drawLogo(g, shape, style, pal, t, null, memory, 0);
    }
    fit(g, width, width);
    g.scale(scale, scale);
    g.translate(8, 8);
    drawLogo(g, shape, style, pal, t, near, memory, kick);
  };
}

export function gradientPainter(pal: string[], base: string): Painter {
  return (g, { width, height, t, pointer: p }) => {
    if (g.canvas.width !== 192) { g.canvas.width = 192; g.canvas.height = 120; }
    drawGradient(g, 192, 120, pal, base, t + 3, p ? [p[0] / width, p[1] / height] : null);
  };
}
