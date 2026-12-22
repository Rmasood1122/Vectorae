"use client";

/**
 * The app home hub: a gradient hero that moves, the product walkthrough video,
 * and a floating Menu button. Opening the menu lists every app page (the same
 * list the sidebar uses, src/components/shell/nav.ts). Motion stops for
 * visitors who ask for reduced motion (the CSS below and HomeVideo's check).
 */

import Link from "next/link";
import { useEffect, useId, useState } from "react";
import { Menu, X } from "lucide-react";

import { NAV } from "@/components/shell/nav";
import { HomeVideo } from "@/components/home/HomeVideo";

/** Keyframes and the reduced-motion rule. Plain CSS, scoped by class names
 *  that appear nowhere else in the app. */
const HUB_CSS = `
@keyframes hub-sheen{0%{background-position:0% 50%}100%{background-position:200% 50%}}
@keyframes hub-float{0%,100%{transform:translate3d(0,0,0) scale(1)}50%{transform:translate3d(24px,-18px,0) scale(1.08)}}
@keyframes hub-rise{from{opacity:0;transform:translateY(16px)}to{opacity:1;transform:none}}
@media (prefers-reduced-motion: reduce){.hub-anim{animation:none!important}}
`;

const GRADIENT =
  "linear-gradient(120deg,#4f46e5,#7c3aed,#db2777,#f59e0b,#4f46e5)";

export function HubPage() {
  const [open, setOpen] = useState(false);
  const menuId = useId();

  useEffect(() => {
    if (!open) return;
    const close = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [open]);

  return (
    <div className="relative min-h-full overflow-hidden rounded-2xl text-white">
      <style dangerouslySetInnerHTML={{ __html: HUB_CSS }} />

      <section
        className="hub-anim relative overflow-hidden rounded-2xl px-6 py-14 sm:px-12"
        style={{ background: GRADIENT, backgroundSize: "200% 200%",
                 animation: "hub-sheen 14s linear infinite" }}
      >
        <div aria-hidden className="hub-anim pointer-events-none absolute -left-16 top-8 h-64 w-64 rounded-full bg-white/20 blur-3xl"
             style={{ animation: "hub-float 9s ease-in-out infinite" }} />
        <div aria-hidden className="hub-anim pointer-events-none absolute -right-10 bottom-0 h-72 w-72 rounded-full bg-fuchsia-300/30 blur-3xl"
             style={{ animation: "hub-float 11s ease-in-out infinite reverse" }} />

        <div className="relative mx-auto max-w-4xl" style={{ animation: "hub-rise .8s ease-out both" }}>
          <p className="text-sm font-semibold uppercase tracking-widest text-white/80">Vectorae</p>
          <h1 className="mt-3 text-4xl font-extrabold leading-tight sm:text-5xl">
            From what you sell to meetings on your calendar.
          </h1>
          <p className="mt-4 max-w-2xl text-lg text-white/90">
            Pick a page from the menu, or watch how the six stages fit together.
          </p>
        </div>
      </section>

      <div className="mx-auto mt-10 max-w-4xl px-2">
        <HomeVideo />
      </div>

      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-controls={menuId}
        className="fixed bottom-6 right-6 z-50 inline-flex items-center gap-2 rounded-full px-5 py-3 font-semibold text-white shadow-xl ring-1 ring-white/30 hub-anim"
        style={{ background: GRADIENT, backgroundSize: "200% 200%",
                 animation: "hub-sheen 10s linear infinite" }}
      >
        {open ? <X aria-hidden className="h-5 w-5" /> : <Menu aria-hidden className="h-5 w-5" />}
        {open ? "Close" : "Menu"}
      </button>

      {open && (
        <nav
          id={menuId}
          aria-label="App pages"
          className="fixed bottom-24 right-6 z-50 max-h-[70vh] w-72 overflow-y-auto rounded-2xl bg-white p-2 text-[#0f172a] shadow-2xl ring-1 ring-black/5"
        >
          <ul>
            {NAV.map((item) => {
              const Icon = item.icon;
              return (
                <li key={item.href}>
                  <Link
                    href={item.href}
                    onClick={() => setOpen(false)}
                    className="flex items-center gap-3 rounded-xl px-3 py-2.5 hover:bg-[#f1f5f9]"
                  >
                    <Icon aria-hidden className="h-4 w-4 text-[#4f46e5]" />
                    {item.label}
                  </Link>
                </li>
              );
            })}
          </ul>
        </nav>
      )}
    </div>
  );
}
