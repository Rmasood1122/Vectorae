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
// Shell now reads `useAuthStore` (for the admin-panel link), and that
// store imports SESSION_ENDED_EVENT from this module, so a mock that
// stops at restoreSession no longer satisfies the import graph.
vi.mock("@/lib/api/client", () => ({
  restoreSession: vi.fn(async () => true),
  SESSION_ENDED_EVENT: "vectorae:session-ended",
  api: vi.fn(),
}));
// Signing out is a FULL page load (lib/hardNavigate.ts), not a client-side
// route change: nothing in this tab's memory may outlive the session.
const hardNavigate = vi.hoisted(() => vi.fn());
vi.mock("@/lib/hardNavigate", () => ({ hardNavigate }));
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
import { SESSION_ENDED_EVENT } from "@/lib/sessionEvents";
import { Shell } from "@/components/shell/Shell";

async function mobileLogoutButton() {
  render(<Shell><p>page</p></Shell>);
  const topBar = await screen.findByRole("banner");
  return within(topBar).getByRole("button", { name: "Log out" });
}

describe("mobile log out", () => {
  beforeEach(() => {
    replace.mockClear();
    hardNavigate.mockClear();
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

  it("a session that ends under the app (a refused refresh) leaves for /login too", async () => {
    await mobileLogoutButton();        // the shell is up, with a session
    expect(hardNavigate).not.toHaveBeenCalled();

    // What lib/api/client.ts announces when the refresh is answered 401, a
    // password is changed or the account is deleted.
    window.dispatchEvent(new Event(SESSION_ENDED_EVENT));

    expect(hardNavigate).toHaveBeenCalledWith("/login");
    expect(logout).not.toHaveBeenCalled();
  });

  it("signs out through the API and returns to /login", async () => {
    const button = await mobileLogoutButton();
    await userEvent.click(button);
    expect(logout).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(hardNavigate).toHaveBeenCalledWith("/login"));
    // Not a client-side route change, which would keep the heap.
    expect(replace).not.toHaveBeenCalledWith("/login");
  });
});
