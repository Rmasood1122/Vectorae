"use client";

/** The home screen (/hub) of the chosen template. Each one is its own chunk,
 *  so a person downloads only the template they use. */

import dynamic from "next/dynamic";
import Link from "next/link";
import type { ComponentType } from "react";

import { SendApprovalBanner } from "@/components/campaigns/SendApprovalBanner";
import { useBranding } from "@/lib/branding";
import type { NewTemplate } from "@/lib/uiTemplate";
import { FilmSection } from "../Film";
import { LOOKS } from "../looks";
import { useNeeds } from "../useNeeds";

const HOMES: Record<NewTemplate, ComponentType> = {
  a: dynamic(() => import("./HomeA")),
  b: dynamic(() => import("./HomeB")),
  c: dynamic(() => import("./HomeC")),
  d: dynamic(() => import("./HomeD")),
  e: dynamic(() => import("./HomeE")),
  f: dynamic(() => import("./HomeF")),
  g: dynamic(() => import("./HomeG")),
  h: dynamic(() => import("./HomeH")),
};

export function TemplateHome({ template }: { template: NewTemplate }) {
  const { items, isLoading, error } = useNeeds();
  const { white_label: branded } = useBranding();
  // "All clear" must be something the server said, never a guess while the
  // list is loading or after it failed.
  if (isLoading) return <p className="tp-wrap tp-note" role="status">Loading what needs you…</p>;
  if (error) {
    return (
      <div className="tp-wrap tp-note" role="alert">
        <h1>What needs you could not be loaded</h1>
        <p>{error instanceof Error ? error.message : "Try again in a moment."}</p>
        <Link className="tp-btn" href="/pending">Open Needs approval</Link>
      </div>
    );
  }
  const Home = HOMES[template];
  return (
    <>
      <Home />
      {/* Today's approval is one of the cards above. If the list has no card
          for it, the usual banner still says so. */}
      {!items.some((n) => n.category === "send_approval") && <div className="tp-wrap"><SendApprovalBanner /></div>}
      {LOOKS[template] && !branded && <FilmSection template={template} />}
    </>
  );
}

