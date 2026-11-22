"use client";

/**
 * Choose which pages appear in your sidebar.
 *
 * Not everyone uses every page. Someone who never pays commission should not
 * have to see a Commission tab every day. Hiding a page only hides the link —
 * it changes nothing on the server, removes no data, and stops nothing
 * running. The page is still there if you open its address directly.
 *
 * Settings itself cannot be hidden (lib/navPreferences.ALWAYS_VISIBLE): it is
 * where these switches live, so hiding it would take away the only way back.
 */

import { useEffect, useState } from "react";

import { NAV } from "@/components/shell/nav";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { canHide, hiddenPages, setPageHidden, showAllPages } from "@/lib/navPreferences";

export function PagesCard() {
  // Empty until mounted: localStorage does not exist during the server
  // render, and reading it in the first client render is a hydration
  // mismatch. Every switch simply starts "on", which is also the truth for
  // someone who has never hidden anything.
  const [hidden, setHidden] = useState<string[]>([]);

  useEffect(() => { setHidden(hiddenPages()); }, []);

  const toggle = (href: string, show: boolean) => {
    setHidden(setPageHidden(href, !show));
  };

  const hiddenCount = hidden.length;

  return (
    <Card aria-label="Pages in your sidebar">
      <CardHeader className="flex flex-row items-center justify-between gap-2">
        <CardTitle className="text-sm">Pages in your sidebar</CardTitle>
        {hiddenCount > 0 && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => { showAllPages(); setHidden([]); }}
          >
            Show all
          </Button>
        )}
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-xs text-muted-foreground">
          Turn off the pages you do not use. This only hides the link in your
          sidebar — nothing is deleted and nothing stops running. Turn it back
          on whenever you want. This applies to this browser only.
        </p>

        <ul className="divide-y divide-border rounded border border-border">
          {NAV.map(({ href, label, icon: Icon }) => {
            const locked = !canHide(href);
            const shown = !hidden.includes(href);
            return (
              <li key={href} className="flex items-center gap-3 px-3 py-2">
                <Icon className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
                <span className="flex-1 text-sm">{label}</span>
                {locked ? (
                  <span className="text-xs text-muted-foreground">
                    Always shown
                  </span>
                ) : (
                  <Checkbox
                    checked={shown}
                    onCheckedChange={(next) => { toggle(href, next); }}
                    aria-label={`Show ${label} in the sidebar`}
                  />
                )}
              </li>
            );
          })}
        </ul>
      </CardContent>
    </Card>
  );
}
