import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/components/home/HomeVideo", () => ({ HomeVideo: () => null }));

import { HubPage } from "@/components/hub/HubPage";

describe("HubPage", () => {
  it("shows the hero and keeps the page list closed until Menu is opened", () => {
    render(<HubPage />);
    expect(screen.getByRole("heading", { level: 1 })).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "App pages" })).toBeNull();
    expect(screen.getByRole("button", { name: /menu/i }).getAttribute("aria-expanded")).toBe("false");
  });

  it("lists every app page once Menu opens, linked to its route", () => {
    render(<HubPage />);
    fireEvent.click(screen.getByRole("button", { name: /menu/i }));
    const nav = screen.getByRole("navigation", { name: "App pages" });
    expect(nav.querySelector('a[href="/pipeline"]')).not.toBeNull();
    expect(nav.querySelector('a[href="/analytics"]')).not.toBeNull();
    expect(nav.querySelector('a[href="/settings"]')).not.toBeNull();
  });

  it("closes the menu on Escape", () => {
    render(<HubPage />);
    fireEvent.click(screen.getByRole("button", { name: /menu/i }));
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("navigation", { name: "App pages" })).toBeNull();
  });
});
