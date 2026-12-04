"use client";

/** Sign-ins by device type, as a donut. PRESENTATIONAL: it takes counts the
 *  caller already has and fetches nothing (built for the Security page).
 *  `device` is the label the API already returns ("Chrome on Windows",
 *  "Unknown device"); nothing here parses a user agent.
 *
 *  Importing this file pulls in recharts; see ./signInCharts.lazy. */

import { ShareChart } from "./overview/ShareChart";
import { partialText, type PartialNote } from "./SignInsPerDayChart";

export interface SignInDevice {
  device: string;
  count: number;
}

export function SignInsByDeviceDonut({
  devices, partial,
}: { devices: SignInDevice[]; partial?: PartialNote }) {
  return (
    <ShareChart
      title="Sign-ins by device"
      description={partialText(partial) ?? undefined}
      variant="donut"
      unit="sign-ins"
      emptyHint="No sign-in recorded yet."
      parts={devices.map((d) => ({ key: d.device, label: d.device, count: d.count }))}
    />
  );
}
