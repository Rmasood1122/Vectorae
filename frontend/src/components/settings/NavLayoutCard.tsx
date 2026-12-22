"use client";

/**
 * Choose how the app's navigation is laid out (Settings > Appearance).
 *
 * Native radio buttons in a fieldset: a screen reader announces the group
 * name and each option, and the arrow keys move between them, with no extra
 * dependency.
 */

import { useEffect, useId, useState } from "react";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  DEFAULT_NAV_LAYOUT,
  NAV_LAYOUT_OPTIONS,
  type NavLayout,
  navLayout,
  setNavLayout,
} from "@/lib/navLayout";

export function NavLayoutCard() {
  const groupId = useId();
  // Starts on the default and is read after mount: localStorage does not exist
  // during the server render, and reading it in the first client render is a
  // hydration mismatch.
  const [layout, setLayout] = useState<NavLayout>(DEFAULT_NAV_LAYOUT);

  useEffect(() => { setLayout(navLayout()); }, []);

  const choose = (next: NavLayout) => {
    setLayout(next);
    setNavLayout(next);
  };

  return (
    <Card aria-label="Navigation layout">
      <CardHeader>
        <CardTitle className="text-sm">Navigation layout</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-xs text-muted-foreground">
          Choose how the pages are shown on your screen. This applies to this
          browser only, and changes nothing else. On a phone the bottom tab bar
          is always shown.
        </p>
        <fieldset className="space-y-2" aria-labelledby={`${groupId}-legend`}>
          <legend id={`${groupId}-legend`} className="sr-only">Navigation layout</legend>
          {NAV_LAYOUT_OPTIONS.map((option) => {
            const id = `${groupId}-${option.value}`;
            const selected = layout === option.value;
            return (
              <label
                key={option.value}
                htmlFor={id}
                className={`flex cursor-pointer gap-3 rounded border px-3 py-2 ${
                  selected ? "border-primary bg-muted" : "border-border hover:bg-muted"
                }`}
              >
                <input
                  id={id}
                  type="radio"
                  name={groupId}
                  value={option.value}
                  checked={selected}
                  onChange={() => { choose(option.value); }}
                  className="mt-1 h-4 w-4 shrink-0"
                />
                <span className="space-y-0.5">
                  <span className="block text-sm font-medium">{option.label}</span>
                  <span className="block text-xs text-muted-foreground">{option.description}</span>
                </span>
              </label>
            );
          })}
        </fieldset>
      </CardContent>
    </Card>
  );
}
