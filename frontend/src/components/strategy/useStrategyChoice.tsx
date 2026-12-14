"use client";

/** "Ask which strategy, then act on the one chosen" (run-pipeline-v2 P1.3).
 *
 *  The owner's requirement, verbatim: "I want this workflow in every Run
 *  Pipeline Button: when I click on Run Pipeline ask to select a strategy".
 *
 *  Every Run Pipeline button in the web app goes through this one hook, so
 *  the asking cannot drift from surface to surface: the button calls `ask`,
 *  which only opens the chooser, and `onChosen` is the single path from a
 *  click to an action. It receives the strategy the person pressed a button
 *  for and nothing else — there is no default, and a preselected strategy
 *  is marked, never chosen on the person's behalf.
 *
 *  Render `picker` somewhere in the component: it is null while closed, like
 *  every other dialog here (a <dialog> left mounted keeps its contents in the
 *  DOM after close). */

import { useState } from "react";
import { StrategyPicker, type StrategyRequirement } from "@/components/strategy/StrategyPicker";
import type { StrategyOut } from "@/lib/api/types";

export function useStrategyChoice({
  onChosen,
  preselectedId,
  title,
  description,
  requirement,
}: {
  onChosen: (strategy: StrategyOut) => void;
  /** The strategy this surface is already about (its own page, its own
   *  card). Marked in the list; still has to be confirmed. */
  preselectedId?: string;
  title?: string;
  description?: string;
  /** Which rows may be chosen, when it is not "the pipeline can run". */
  requirement?: StrategyRequirement;
}) {
  const [asking, setAsking] = useState(false);
  const picker = asking ? (
    <StrategyPicker
      open
      preselectedId={preselectedId}
      title={title}
      description={description}
      requirement={requirement}
      onClose={() => setAsking(false)}
      onChoose={(strategy) => {
        // Closed first: what the action did is reported by the surface, and
        // the chooser must not sit over it.
        setAsking(false);
        if (!strategy?.id) return;
        onChosen(strategy);
      }}
    />
  ) : null;
  return { ask: () => setAsking(true), asking, picker };
}
