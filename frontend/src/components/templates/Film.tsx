"use client";

/** The 18 second film: whole on the home screen, one part on each page. */

import { useEffect, useRef, useState } from "react";
import { Play, X } from "lucide-react";

import type { NewTemplate } from "@/lib/uiTemplate";
import { useMotionPaused } from "./Moving";
import type { Pose } from "./pages";

/** Three seconds each, in this order. Keep in step with the film itself. */
export const CHAPTERS: { pose: Pose | "approve"; text: string }[] = [
  { pose: "research", text: "Say what you sell" },
  { pose: "people", text: "It finds the right people" },
  { pose: "emails", text: "It writes each email" },
  { pose: "approve", text: "You decide what goes out" },
  { pose: "replies", text: "Replies come to you" },
  { pose: "meetings", text: "Calls land on your calendar" },
];
const SECONDS = 3;
const src = (t: NewTemplate) => `/templates/film-${t}`;
const play = (v: HTMLVideoElement) => { void v.play()?.catch(() => undefined); };

export function FilmSection({ template }: { template: NewTemplate }) {
  const video = useRef<HTMLVideoElement>(null);
  const still = useMotionPaused();
  const [part, setPart] = useState(0);
  const [playing, setPlaying] = useState(false);

  // Plays by itself once, when it is first in view, unless motion is off.
  useEffect(() => {
    const v = video.current;
    if (!v || still || typeof IntersectionObserver === "undefined") return undefined;
    const seen = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      seen.disconnect();
      play(v);
    }, { threshold: 0.6 });
    seen.observe(v);
    return () => seen.disconnect();
  }, [still]);
  useEffect(() => { if (still) video.current?.pause(); }, [still]);

  const toggle = () => {
    const v = video.current;
    if (!v) return;
    if (v.paused) play(v); else v.pause();
  };
  return (
    <section className="tp-film tp-wrap" aria-labelledby="tp-film-title">
      <div>
        <h2 id="tp-film-title">How it works, in 18 seconds</h2>
        <p>No sound.<span> Pick any part to jump to it.</span></p>
        <ol>
          {CHAPTERS.map((c, i) => (
            <li key={c.pose}>
              <button type="button" className={i === part ? "on" : undefined} onClick={() => {
                const v = video.current;
                if (!v) return;
                v.currentTime = i * SECONDS + 0.05;
                play(v);
              }}><i aria-hidden="true" />{c.text}</button>
            </li>
          ))}
        </ol>
        <button type="button" className="tp-btn" onClick={toggle}>{playing ? "Pause the film" : "Play the film"}</button>
      </div>
      <video ref={video} src={`${src(template)}.mp4`} poster={`${src(template)}.jpg`} muted playsInline preload="none"
             aria-label={`Animated film: ${CHAPTERS.map((c) => c.text).join(". ")}`}
             onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)}
             onTimeUpdate={(e) => setPart(Math.min(CHAPTERS.length - 1, Math.floor(e.currentTarget.currentTime / SECONDS)))} />
    </section>
  );
}

/** One page's part of the film, in a dialog. */
export function FilmClip({ template, pose }: { template: NewTemplate; pose: Pose }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const video = useRef<HTMLVideoElement>(null);
  const [open, setOpen] = useState(false);
  const index = CHAPTERS.findIndex((c) => c.pose === pose);
  if (index < 0) return null;
  const start = index * SECONDS + 0.05;
  const run = () => {
    const v = video.current;
    if (!v) return;
    v.currentTime = start;
    play(v);
  };
  return (
    <>
      <button type="button" className="tp-clip" onClick={() => {
        setOpen(true);
        dialog.current?.showModal();
      }}><Play size={16} fill="currentColor" aria-hidden="true" />Watch the short film</button>
      <dialog ref={dialog} className="tp-dialog" aria-label={CHAPTERS[index].text}
              onClose={() => { video.current?.pause(); setOpen(false); }}
              onClick={(e) => { if (e.target === e.currentTarget) e.currentTarget.close(); }}>
        {open && (
          <video ref={video} src={`${src(template)}.mp4`} poster={`${src(template)}.jpg`} muted playsInline
                 onLoadedMetadata={run}
                 onTimeUpdate={(e) => { if (e.currentTarget.currentTime >= start + 2.7) e.currentTarget.pause(); }} />
        )}
        <div>
          <span>{CHAPTERS[index].text}</span>
          <button type="button" className="tp-btn" onClick={run}>Play again</button>
          <button type="button" className="tp-round" aria-label="Close film" onClick={() => dialog.current?.close()}>
            <X size={20} aria-hidden="true" />
          </button>
        </div>
      </dialog>
    </>
  );
}
