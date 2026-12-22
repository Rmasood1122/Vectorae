/** Settings > Appearance: choosing a navigation layout saves it at once. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { NavLayoutCard } from "@/components/settings/NavLayoutCard";
import { NAV_LAYOUT_EVENT } from "@/lib/navLayout";

beforeEach(() => { window.localStorage.clear(); });

describe("Navigation layout card", () => {
  it("offers the four layouts, with the full sidebar selected by default", async () => {
    render(<NavLayoutCard />);
    expect(screen.getByRole("radio", { name: /Full sidebar/ }).getAttribute("aria-checked")).toBeNull();
    await waitFor(() => expect((screen.getByRole("radio", { name: /Full sidebar/ }) as HTMLInputElement).checked).toBe(true));
    for (const name of [/Icons only/, /Dropdown/, /Hidden menu/]) {
      expect(screen.getByRole("radio", { name })).toBeTruthy();
    }
  });

  it("choosing one saves it and announces the change", async () => {
    render(<NavLayoutCard />);
    const heard = vi.fn();
    window.addEventListener(NAV_LAYOUT_EVENT, heard);
    await userEvent.click(screen.getByRole("radio", { name: /Dropdown/ }));
    window.removeEventListener(NAV_LAYOUT_EVENT, heard);
    expect(window.localStorage.getItem("vectorae.nav_layout")).toBe("dropdown");
    expect(heard).toHaveBeenCalled();
    expect((screen.getByRole("radio", { name: /Dropdown/ }) as HTMLInputElement).checked).toBe(true);
  });

  it("shows the layout that was already saved", async () => {
    window.localStorage.setItem("vectorae.nav_layout", "rail");
    render(<NavLayoutCard />);
    await waitFor(() => expect((screen.getByRole("radio", { name: /Icons only/ }) as HTMLInputElement).checked).toBe(true));
  });
});
