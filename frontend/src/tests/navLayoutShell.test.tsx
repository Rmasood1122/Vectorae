/**
 * Each navigation layout shows the pages a different way, and every layout
 * still gives a way to reach every page.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

const push = vi.fn();
vi.mock("next/navigation", () => ({
  usePathname: () => "/pipeline",
  useRouter: () => ({ replace: vi.fn(), push }),
}));
vi.mock("@/lib/api/client", () => ({ restoreSession: vi.fn(async () => true) }));
vi.mock("@/lib/hardNavigate", () => ({ hardNavigate: vi.fn() }));
vi.mock("@/lib/api/auth", () => ({
  isUnverifiedError: () => false,
  logout: vi.fn(async () => undefined),
  me: vi.fn(async () => ({ email: "user@example.com", email_verified: true })),
}));
vi.mock("@/lib/identity", () => ({ isPhoneDeferred: () => false, needsVerification: () => false }));
vi.mock("@/lib/post-login", () => ({ planGateRedirect: () => null }));
vi.mock("@/lib/branding", () => ({
  useBranding: () => ({ white_label: false, logo_url: null, brand_name: "Vectorae" }),
}));
vi.mock("@/components/support/ChatWidget", () => ({ ChatWidget: () => null }));
vi.mock("@/components/shell/WorkspaceSwitcher", () => ({ WorkspaceSwitcher: () => null }));
vi.mock("@/components/shell/InboxBadge", () => ({ InboxBadge: () => null }));
vi.mock("@/components/campaigns/SendApprovalBanner", () => ({ SendApprovalBanner: () => null }));
vi.mock("@/components/calls/LiveCallBanner", () => ({ LiveCallBanner: () => null }));

import { setNavLayout } from "@/lib/navLayout";
import { Shell } from "@/components/shell/Shell";

async function renderIn(layout: string) {
  window.localStorage.clear();
  window.localStorage.setItem("vectorae.nav_layout", layout);
  render(<Shell><p>page</p></Shell>);
  // The shell renders nothing until the session check passes.
  return screen.findByRole("banner");
}

beforeEach(() => { push.mockClear(); });

describe("full sidebar", () => {
  it("shows the labelled sidebar with its toggle", async () => {
    await renderIn("sidebar");
    const aside = screen.getByRole("complementary", { name: "Main navigation" });
    expect(within(aside).getByRole("button", { name: "Toggle sidebar" })).toBeTruthy();
    expect(within(aside).getByText("Leads")).toBeTruthy();
  });
});

describe("icons only", () => {
  it("keeps the sidebar but hides the labels, and each icon names its page", async () => {
    await renderIn("rail");
    const aside = screen.getByRole("complementary", { name: "Main navigation" });
    expect(within(aside).queryByRole("button", { name: "Toggle sidebar" })).toBeNull();
    const leads = within(aside).getByRole("link", { name: "Leads" });
    expect(leads.getAttribute("title")).toBe("Leads");
  });
});

describe("dropdown", () => {
  it("removes the sidebar and offers a page picker in the top bar", async () => {
    const header = await renderIn("dropdown");
    expect(screen.queryByRole("complementary", { name: "Main navigation" })).toBeNull();
    const picker = within(header).getByRole("combobox", { name: "Go to page" });
    expect(within(picker).getByRole("option", { name: "Leads" })).toBeTruthy();
  });

  it("choosing a page goes to it", async () => {
    const header = await renderIn("dropdown");
    await userEvent.selectOptions(within(header).getByRole("combobox", { name: "Go to page" }), "/leads");
    expect(push).toHaveBeenCalledWith("/leads");
  });
});

describe("hidden menu", () => {
  it("removes the sidebar, and a button opens every page in a panel", async () => {
    const header = await renderIn("hidden");
    expect(screen.queryByRole("complementary", { name: "Main navigation" })).toBeNull();
    expect(screen.queryByRole("navigation", { name: "All pages" })).toBeNull();

    await userEvent.click(within(header).getByRole("button", { name: "Open menu" }));
    const panel = screen.getByRole("navigation", { name: "All pages" });
    expect(within(panel).getByRole("link", { name: /Leads/ })).toBeTruthy();
  });

  it("the panel closes with its close button", async () => {
    const header = await renderIn("hidden");
    await userEvent.click(within(header).getByRole("button", { name: "Open menu" }));
    await userEvent.click(screen.getByRole("button", { name: "Close menu" }));
    expect(screen.queryByRole("navigation", { name: "All pages" })).toBeNull();
  });
});

describe("switching layouts", () => {
  it("a change in Settings takes effect without a reload", async () => {
    await renderIn("sidebar");
    expect(screen.getByRole("complementary", { name: "Main navigation" })).toBeTruthy();
    setNavLayout("dropdown");
    expect(await screen.findByRole("combobox", { name: "Go to page" })).toBeTruthy();
    expect(screen.queryByRole("complementary", { name: "Main navigation" })).toBeNull();
  });
});
