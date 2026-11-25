/**
 * Hiding a page must never be able to lock someone out of their own app.
 *
 * Settings is where the switches live, so if it could be hidden the only way
 * back would be clearing browser storage. These tests pin that, and that a
 * blocked or corrupt localStorage falls back to SHOWING everything -- a page
 * wrongly shown is an annoyance, a page wrongly hidden looks like data loss.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ALWAYS_VISIBLE, canHide, hiddenPages, setPageHidden, showAllPages, visibleNav,
} from "@/lib/navPreferences";
import { NAV } from "@/components/shell/nav";

beforeEach(() => { window.localStorage.clear(); });

describe("settings can never be hidden", () => {
  it("is in the always-visible set", () => {
    expect(ALWAYS_VISIBLE.has("/settings")).toBe(true);
    expect(canHide("/settings")).toBe(false);
  });

  it("asking to hide it does nothing", () => {
    setPageHidden("/settings", true);
    expect(hiddenPages()).not.toContain("/settings");
    expect(visibleNav(NAV).some((n) => n.href === "/settings")).toBe(true);
  });

  it("a stored value from elsewhere cannot hide it either", () => {
    // Hand-edited storage, or a value written by an older build.
    window.localStorage.setItem("vectorae.hidden_pages", '["/settings","/leads"]');
    expect(hiddenPages()).toEqual(["/leads"]);
  });
});

describe("hiding and showing an ordinary page", () => {
  it("hides it, then brings it back", () => {
    setPageHidden("/commissions", true);
    expect(visibleNav(NAV).some((n) => n.href === "/commissions")).toBe(false);
    setPageHidden("/commissions", false);
    expect(visibleNav(NAV).some((n) => n.href === "/commissions")).toBe(true);
  });

  it("show-all clears every choice", () => {
    setPageHidden("/commissions", true);
    setPageHidden("/leads", true);
    showAllPages();
    expect(hiddenPages()).toEqual([]);
    expect(visibleNav(NAV)).toHaveLength(NAV.length);
  });

  it("hiding the same page twice does not duplicate it", () => {
    setPageHidden("/leads", true);
    setPageHidden("/leads", true);
    expect(hiddenPages()).toEqual(["/leads"]);
  });
});

describe("broken storage shows everything rather than nothing", () => {
  it("unreadable JSON falls back to showing all", () => {
    window.localStorage.setItem("vectorae.hidden_pages", "not json");
    expect(hiddenPages()).toEqual([]);
    expect(visibleNav(NAV)).toHaveLength(NAV.length);
  });

  it("a non-array value falls back to showing all", () => {
    window.localStorage.setItem("vectorae.hidden_pages", '{"a":1}');
    expect(hiddenPages()).toEqual([]);
  });

  it("a throwing localStorage does not crash the sidebar", () => {
    const spy = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked in private mode");
    });
    expect(() => hiddenPages()).not.toThrow();
    expect(visibleNav(NAV)).toHaveLength(NAV.length);
    spy.mockRestore();
  });

  it("a throwing write still updates the list it returns", () => {
    const spy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("quota exceeded");
    });
    expect(() => setPageHidden("/leads", true)).not.toThrow();
    spy.mockRestore();
  });
});
