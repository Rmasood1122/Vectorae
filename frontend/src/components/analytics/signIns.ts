/** Counting helpers for the sign-in charts. No React, no recharts, no
 *  fetching: they turn rows the caller already holds into chart props.
 *
 *  They count exactly the rows given. If those rows are one page of a longer
 *  history, pass `partial` to the chart so it says so (MEMORY M-97). */

import type { SignInDay } from "./SignInsPerDayChart";
import type { SignInDevice } from "./SignInsByDeviceDonut";

/** The calendar day of an instant in `timeZone`, as YYYY-MM-DD. */
export function dayInZone(iso: string, timeZone = "UTC"): string | null {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone, year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(date);
  const pick = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return `${pick("year")}-${pick("month")}-${pick("day")}`;
}

/** One entry per day that has at least one sign-in, oldest first. Days with
 *  none are not invented: the caller knows which range its rows cover. */
export function signInsPerDay(instants: (string | null | undefined)[], timeZone = "UTC"): SignInDay[] {
  const counts = new Map<string, number>();
  for (const iso of instants) {
    const day = iso ? dayInZone(iso, timeZone) : null;
    if (day) counts.set(day, (counts.get(day) ?? 0) + 1);
  }
  return [...counts.entries()].sort(([a], [b]) => a.localeCompare(b))
    .map(([date, count]) => ({ date, count }));
}

/** Sign-ins per device label, most used first. A missing label is counted
 *  under "Unknown device", the API's own wording for it. */
export function signInsByDevice(devices: (string | null | undefined)[]): SignInDevice[] {
  const counts = new Map<string, number>();
  for (const device of devices) {
    const label = device || "Unknown device";
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .map(([device, count]) => ({ device, count }));
}
