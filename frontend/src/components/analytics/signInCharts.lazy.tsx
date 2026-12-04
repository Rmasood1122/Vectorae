"use client";

/** Lazy versions of the two sign-in charts, for a page that should not carry
 *  recharts in its own bundle (the Security page): the chart code loads as a
 *  separate chunk the first time one of them renders. Same props. */

import dynamic from "next/dynamic";

export const LazySignInsPerDayChart = dynamic(
  () => import("./SignInsPerDayChart").then((m) => m.SignInsPerDayChart),
  { ssr: false, loading: () => <p role="status" className="text-xs text-muted-foreground">Loading chart…</p> },
);

export const LazySignInsByDeviceDonut = dynamic(
  () => import("./SignInsByDeviceDonut").then((m) => m.SignInsByDeviceDonut),
  { ssr: false, loading: () => <p role="status" className="text-xs text-muted-foreground">Loading chart…</p> },
);
