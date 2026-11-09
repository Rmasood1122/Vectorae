import { describe, expect, it } from "vitest";
import { pct, toCents, usd } from "@/lib/api/commissions";
import { NAV } from "@/components/shell/nav";

describe("commission money helpers", () => {
  it("parses typed bank-transfer amounts into cents", () => {
    expect(toCents("6000")).toBe(600000);
    expect(toCents("1,250.50")).toBe(125050);
    expect(toCents("$99.99")).toBe(9999);
  });

  it("refuses amounts that are not positive numbers", () => {
    expect(toCents("")).toBeNull();
    expect(toCents("0")).toBeNull();
    expect(toCents("-5")).toBeNull();
    expect(toCents("abc")).toBeNull();
  });

  it("formats cents as dollars and basis points as percent", () => {
    expect(usd(600000)).toBe("$6,000");
    expect(usd(4995)).toBe("$49.95");
    expect(usd(45680)).toBe("$456.80");
    expect(pct(1000)).toBe("10%");
    expect(pct(1250)).toBe("12.50%");
  });

  it("is reachable from the navigation", () => {
    expect(NAV.some((n) => n.href === "/commissions")).toBe(true);
  });
});
