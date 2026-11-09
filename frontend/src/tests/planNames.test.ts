/**
 * The pricing page's static plan names (src/content/plan-names.json, rendered
 * for crawlers that do not run JavaScript) must be exactly the names the
 * backend sells (app/core/billing_catalog.py), in the same order.
 */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import planNames from "@/content/plan-names.json";

describe("static plan names match the billing catalog", () => {
  it("lists every tier a new checkout may buy, in catalog order", () => {
    const source = readFileSync("../app/core/billing_catalog.py", "utf8");
    // MONTHLY_TIERS only: not the legacy tiers (still billed, no longer sold)
    // and not pay per meeting (closed to new accounts).
    const start = source.indexOf("MONTHLY_TIERS: list");
    const end = source.indexOf("LEGACY_TIERS: list", start);
    expect(start).toBeGreaterThan(-1);
    expect(end).toBeGreaterThan(start);
    const catalog = source.slice(start, end);
    const names = [...catalog.matchAll(/^\s+"name": "([^"]+)",$/gm)].map((m) => m[1]);
    expect(names.length).toBeGreaterThan(0);
    expect(planNames.monthly_tiers).toEqual(names);
    expect(planNames).not.toHaveProperty("pay_per_meeting");
  });
});
