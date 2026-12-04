/** Counting helpers behind the Security page's sign-in charts. */
import { describe, expect, it } from "vitest";
import { dayInZone, signInsByDevice, signInsPerDay } from "@/components/analytics/signIns";

describe("signInsPerDay", () => {
  it("counts by calendar day in the named zone, oldest first", () => {
    const rows = ["2026-12-02T05:30:00+00:00", "2026-12-02T06:30:00+00:00",
                  "2026-12-01T12:00:00+00:00"];
    // 05:30 UTC on Dec 2 is still Dec 1 in Chicago.
    expect(signInsPerDay(rows, "America/Chicago")).toEqual([
      { date: "2026-12-01", count: 2 }, { date: "2026-12-02", count: 1 }]);
    expect(signInsPerDay(rows, "UTC")).toEqual([
      { date: "2026-12-01", count: 1 }, { date: "2026-12-02", count: 2 }]);
  });

  it("skips rows with no usable time and invents no empty days", () => {
    expect(signInsPerDay([null, undefined, "not a date"])).toEqual([]);
    expect(dayInZone("not a date")).toBeNull();
  });
});

describe("signInsByDevice", () => {
  it("counts per device label, most used first, unknown named as the API names it", () => {
    expect(signInsByDevice(["Chrome on Windows", "Safari on iPhone", "Chrome on Windows", null]))
      .toEqual([{ device: "Chrome on Windows", count: 2 }, { device: "Safari on iPhone", count: 1 },
                { device: "Unknown device", count: 1 }]);
  });
});
