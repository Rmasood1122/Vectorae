/** The sidebar is `hidden md:flex`, and it held the only "Log out" control,
 *  so below the md breakpoint -- every phone, and the Capacitor wrapper --
 *  there was no way to sign out. The top bar now carries one for that width. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

const replace = vi.fn();
vi.mock("next/navigation", () => ({
  usePathname: () => "/pipeline",
  useRouter: () => ({ replace }),
}));
vi.mock("@/lib/api/client", () => ({ restoreSession: vi.fn(async () => true) }));
vi.mock("@/lib/api/auth", () => ({
  isUnverifiedError: () => false,
  logout: vi.fn(async () => undefined),
  me: vi.fn(async () => ({ email: "user@example.com", email_verified: true })),
}));
vi.mock("@/lib/identity", () => ({
  isPhoneDeferred: () => false,
  needsVerification: () => false,
}));
vi.mock("@/lib/post-login", () => ({ planGateRedirect: () => null }));
vi.mock("@/lib/branding", () => ({
  useBranding: () => ({ white_label: false, logo_url: null, brand_name: "Vectorae" }),
}));
vi.mock("@/components/support/ChatWidget", () => ({ ChatWidget: () => null }));
vi.mock("@/components/shell/WorkspaceSwitcher", () => ({ WorkspaceSwitcher: () => null }));
vi.mock("@/components/shell/InboxBadge", () => ({ InboxBadge: () => null }));
vi.mock("@/components/campaigns/SendApprovalBanner", () => ({ SendApprovalBanner: () => null }));
vi.mock("@/components/calls/LiveCallBanner", () => ({ LiveCallBanner: () => null }));

import { logout } from "@/lib/api/auth";
import { Shell } from "@/components/shell/Shell";

async function mobileLogoutButton() {
  render(<Shell><p>page</p></Shell>);
  const topBar = await screen.findByRole("banner");
  return within(topBar).getByRole("button", { name: "Log out" });
}

describe("mobile log out", () => {
  beforeEach(() => {
    replace.mockClear();
    vi.mocked(logout).mockClear();
  });

  it("the top bar has a log-out button shown only below md", async () => {
    const button = await mobileLogoutButton();
    // The sidebar owns the control from md up; two visible ones would be noise.
    expect(button.className).toMatch(/\bmd:hidden\b/);
    // 44px minimum touch target.
    expect(button.className).toMatch(/\bh-11\b/);
    expect(button.className).toMatch(/\bw-11\b/);
  });

  it("signs out through the API and returns to /login", async () => {
    const button = await mobileLogoutButton();
    await userEvent.click(button);
    expect(logout).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
  });
});
