"use client";

/** Why: every bounce, unsent email, dropped lead and unsubscribe, with the
 *  reason. GET /why does the counting; this page only shows it. */

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { CircleHelp } from "lucide-react";

import { WHY_WINDOWS, whyApi, type WhyDays, type WhyReport } from "@/lib/api/why";
import { cn } from "@/lib/utils";
import { Notices } from "./Notices";
import { GROUP_TEXT, ReasonGroup } from "./ReasonGroup";
import { QueryState, count, num } from "./parts";

const windowLabel = (days: WhyDays) => (days === "all" ? "All time" : `${days} days`);
const periodText = (days: WhyDays) => (days === "all" ? "so far" : `in the last ${days} days`);

function Summary({ report }: { report: WhyReport }) {
  const tiles = [
    ...report.groups.map((g) => ({ href: `#why-${g.key}`, n: g.total, label: GROUP_TEXT[g.key].title })),
    { href: "#why-notices", n: report.notices.reduce((sum, n) => sum + n.count, 0), label: "Explained by a notice" },
  ];
  return (
    <nav aria-label="Totals">
      <ul className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
        {tiles.map(({ href, n, label }) => (
          <li key={href}>
            <a href={href} className="flex h-full min-h-11 flex-col rounded border border-border bg-card p-3 text-card-foreground hover:bg-muted">
              <span className="text-2xl font-semibold tabular-nums">{num(n)}</span>
              <span className="text-sm">{label}</span>
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}

export function WhyPage() {
  const [days, setDays] = useState<WhyDays>(30);
  const query = useQuery({ queryKey: ["why", "report", days], queryFn: () => whyApi.report(days) });
  const period = periodText(days);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-semibold">
          <CircleHelp size={20} aria-hidden="true" /> Why
        </h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Every bounce, unsent email, dropped lead and unsubscribe, with the reason.
        </p>
      </div>

      <fieldset>
        <legend className="sr-only">Period</legend>
        <div className="grid grid-cols-4 gap-2 sm:flex">
          {WHY_WINDOWS.map((value) => (
            <label key={value} className={cn(
              "flex min-h-11 cursor-pointer items-center justify-center rounded border border-border px-1 text-sm sm:px-4 font-medium",
              "focus-within:ring-2 focus-within:ring-accent",
              value === days ? "bg-primary text-primary-foreground" : "bg-card text-card-foreground hover:bg-muted",
            )}>
              <input type="radio" name="why-window" className="sr-only" checked={value === days}
                     onChange={() => setDays(value)} />
              {windowLabel(value)}
            </label>
          ))}
        </div>
      </fieldset>

      <QueryState query={query}>
        {(report) => (
          // Keyed: an open list belongs to the period it was opened in.
          <div key={days} className="space-y-6">
            <Summary report={report} />
            {report.unexplained_total > 0 && (
              <p className="max-w-prose text-sm">
                {count(report.unexplained_total, "item has", "items have")} no plain explanation yet. They are listed
                under &ldquo;Another reason&rdquo; with what was recorded.
              </p>
            )}
            {report.groups.map((group) => (
              <ReasonGroup key={group.key} group={group} days={days} period={period} />
            ))}
            <Notices report={report} period={period} />
          </div>
        )}
      </QueryState>
    </div>
  );
}
