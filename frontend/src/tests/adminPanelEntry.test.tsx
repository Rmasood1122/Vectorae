/** The admin panel had no entry point. It has its own sidebar once you are
 *  inside it, but nothing in the app shell -- or on any page -- linked to
 *  /admin (`grep -rn 'href="/admin"' frontend/src` outside the admin route
 *  group returned nothing), so every operator control was reachable only by
 *  typing the URL. That includes Admin > System Settings, which holds the
 *  switches that release held mail, and it is why "just flip the setting"
 *  was not a thing anyone could do. */
import { describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, within } from "@testing-library/react";

vi.mock("next/navigation", () => ({
  usePathname: () => "/pipeline",
  useRouter: () => ({ replace: vi.fn() }),
}));
vi.mock("@/lib/api/client", () => ({ restoreSession: vi.fn(async () => true) }));
vi.mock("@/lib/hardNavigate", () => ({ hardNavigate: vi.fn() }));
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

// The link reads the SAME store the admin layout gates on, so the two cannot
// disagree about who is an admin.
const authUser = vi.hoisted(() => ({ current: null as Record<string, unknown> | null }));
vi.mock("@/lib/stores/authStore", () => ({
  useAuthStore: () => ({ user: authUser.current, isLoading: false }),
}));

import { Shell } from "@/components/shell/Shell";
import { NAV } from "@/components/shell/nav";

async function sidebar(user: Record<string, unknown> | null) {
  authUser.current = user;
  render(<Shell><p>page</p></Shell>);
  // The aside carries the label; the link sits in its footer, beside Log out,
  // outside the scrolling <nav> list on purpose.
  return await screen.findByRole("complementary", { name: "Main navigation" });
}

describe("the admin panel can be reached from the app", () => {
  it("an admin gets a link to it", async () => {
    const nav = await sidebar({ id: "1", email: "a@b.example", plan: "scale", is_admin: true });
    const link = within(nav).getByRole("link", { name: "Admin panel" });
    expect(link).toHaveAttribute("href", "/admin/users");
  });

  it("a non-admin does not", async () => {
    const nav = await sidebar({ id: "1", email: "a@b.example", plan: "scale", is_admin: false });
    expect(within(nav).queryByRole("link", { name: "Admin panel" })).toBeNull();
  });

  it("a signed-out render does not", async () => {
    const nav = await sidebar(null);
    expect(within(nav).queryByRole("link", { name: "Admin panel" })).toBeNull();
  });

  it("it is NOT in NAV, so it cannot be hidden by the nav switches or land in the mobile bar", () => {
    // `NAV` drives both the per-browser visibility switches (lib/navPreferences)
    // and the phone's bottom tab bar. An operator entry belongs in neither:
    // hideable means a support call, and a bottom tab means a non-admin sees
    // a door that will not open.
    expect(NAV.some((n) => n.href.startsWith("/admin"))).toBe(false);
  });
});
