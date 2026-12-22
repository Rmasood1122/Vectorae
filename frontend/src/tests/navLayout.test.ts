/**
 * The navigation layout is a display choice. It must never be able to leave a
 * person without a way to reach their pages: an unknown or corrupt stored value,
 * and a browser that blocks storage, both fall back to the full sidebar that
 * everyone already had.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  DEFAULT_NAV_LAYOUT, NAV_LAYOUT_EVENT, NAV_LAYOUT_OPTIONS, NAV_LAYOUTS,
  isNavLayout, navLayout, setNavLayout,
} from "@/lib/navLayout";

beforeEach(() => { window.localStorage.clear(); });
afterEach(() => { vi.restoreAllMocks(); });

describe("the choice", () => {
  it("defaults to the full sidebar, the layout everyone already had", () => {
    expect(DEFAULT_NAV_LAYOUT).toBe("sidebar");
    expect(navLayout()).toBe("sidebar");
  });

  it("offers exactly four layouts, each with a label and a description", () => {
    expect(NAV_LAYOUTS).toEqual(["sidebar", "rail", "dropdown", "hidden"]);
    expect(NAV_LAYOUT_OPTIONS.map((o) => o.value)).toEqual([...NAV_LAYOUTS]);
    for (const option of NAV_LAYOUT_OPTIONS) {
      expect(option.label.length).toBeGreaterThan(0);
      expect(option.description.length).toBeGreaterThan(0);
    }
  });

  it.each(NAV_LAYOUTS)("saves and reads back %s", (layout) => {
    setNavLayout(layout);
    expect(navLayout()).toBe(layout);
  });

  it("announces a change so the shell updates at once", () => {
    const heard = vi.fn();
    window.addEventListener(NAV_LAYOUT_EVENT, heard);
    setNavLayout("dropdown");
    window.removeEventListener(NAV_LAYOUT_EVENT, heard);
    expect(heard).toHaveBeenCalledTimes(1);
  });
});

describe("a value this build does not recognise", () => {
  it("falls back to the full sidebar", () => {
    window.localStorage.setItem("vectorae.nav_layout", "carousel");
    expect(navLayout()).toBe("sidebar");
  });

  it("an empty stored value is the default too", () => {
    window.localStorage.setItem("vectorae.nav_layout", "");
    expect(navLayout()).toBe("sidebar");
  });

  it("isNavLayout accepts only the four names", () => {
    expect(isNavLayout("rail")).toBe(true);
    expect(isNavLayout("Rail")).toBe(false);
    expect(isNavLayout(null)).toBe(false);
    expect(isNavLayout(3)).toBe(false);
  });
});

describe("a browser that blocks storage", () => {
  it("reads the default instead of throwing", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
    expect(navLayout()).toBe("sidebar");
  });

  it("a failed save does not throw, and still announces the change", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("full"); });
    const heard = vi.fn();
    window.addEventListener(NAV_LAYOUT_EVENT, heard);
    expect(() => { setNavLayout("hidden"); }).not.toThrow();
    window.removeEventListener(NAV_LAYOUT_EVENT, heard);
    expect(heard).toHaveBeenCalledTimes(1);
  });
});
