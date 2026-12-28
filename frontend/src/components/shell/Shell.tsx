"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { LogOut, Menu, X } from "lucide-react";
import { NAV } from "./nav";
import { NavLabel } from "./NavLabel";
import { NAV_VISIBILITY_EVENT, visibleNav } from "@/lib/navPreferences";
import { NAV_LAYOUT_EVENT, navLayout, type NavLayout } from "@/lib/navLayout";
import { cn } from "@/lib/utils";
import { restoreSession } from "@/lib/api/client";
import { isUnverifiedError, logout, me } from "@/lib/api/auth";
import { Button } from "@/components/ui/button";
import { LogoMark } from "@/components/ui/Logo";
import { ChatWidget } from "@/components/support/ChatWidget";
import { useBranding } from "@/lib/branding";
import { isPhoneDeferred, needsVerification } from "@/lib/identity";
import { WorkspaceSwitcher } from "./WorkspaceSwitcher";
import { InboxBadge } from "./InboxBadge";
import { SendApprovalBanner } from "@/components/campaigns/SendApprovalBanner";
import { LiveCallBanner } from "@/components/calls/LiveCallBanner";
import { currentPath, rememberReturnTo } from "@/lib/returnTo";
import { hardNavigate } from "@/lib/hardNavigate";
import { SESSION_ENDED_EVENT } from "@/lib/sessionEvents";
import { planGateRedirect } from "@/lib/post-login";
import { TemplateShell } from "@/components/templates/TemplateShell";
import { syncUiTemplate } from "@/lib/uiTemplate";
import { useUiTemplate } from "@/lib/useUiTemplate";

/** Responsive app shell: collapsible sidebar on >=md, bottom-tab bar on
 *  mobile (the M7 Capacitor wrapper ships THIS layout). Also the protected
 *  gate: no session (after a silent restore attempt) -> /login, unverified
 *  email -> /check-email, no purchased plan -> /pricing (planGateRedirect in
 *  lib/post-login.ts; the server enforces the same rule). */
/**
 * The nav this browser wants to see. Starts as the FULL list so the server
 * render and the first client render agree (localStorage does not exist on
 * the server, and a mismatch is a hydration error); the hidden pages are
 * applied in an effect right after mount, and again whenever the Settings
 * switches fire NAV_VISIBILITY_EVENT, so a change shows at once rather than
 * on the next reload.
 */
function useVisibleNav() {
  const [nav, setNav] = useState(NAV);
  useEffect(() => {
    const apply = () => { setNav(visibleNav(NAV)); };
    apply();
    window.addEventListener(NAV_VISIBILITY_EVENT, apply);
    // Another tab changing the preference.
    window.addEventListener("storage", apply);
    return () => {
      window.removeEventListener(NAV_VISIBILITY_EVENT, apply);
      window.removeEventListener("storage", apply);
    };
  }, []);
  return nav;
}

/**
 * The layout this browser chose in Settings > Appearance (lib/navLayout.ts).
 * Starts on the default for the same hydration reason as useVisibleNav, then
 * follows the setting at once and across tabs.
 */
function useNavLayout(): NavLayout {
  const [layout, setLayout] = useState<NavLayout>("sidebar");
  useEffect(() => {
    const apply = () => { setLayout(navLayout()); };
    apply();
    window.addEventListener(NAV_LAYOUT_EVENT, apply);
    window.addEventListener("storage", apply);
    return () => {
      window.removeEventListener(NAV_LAYOUT_EVENT, apply);
      window.removeEventListener("storage", apply);
    };
  }, []);
  return layout;
}

export function Shell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const nav = useVisibleNav();
  const layout = useNavLayout();
  const router = useRouter();
  const [collapsed, setCollapsed] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [ready, setReady] = useState(false);
  // Settings > Appearance: this browser's copy at once, then the account's.
  const template = useUiTemplate();
  useEffect(() => { if (ready) void syncUiTemplate(); }, [ready]);
  // The sidebar exists in two layouts. "rail" is always icons only; "sidebar"
  // follows the existing collapse toggle.
  const hasSidebar = layout === "sidebar" || layout === "rail";
  const iconsOnly = layout === "rail" || (layout === "sidebar" && collapsed);
  const currentHref = nav.find((n) => pathname.startsWith(n.href))?.href ?? "";

  // The hidden menu closes on Escape (and when a page in it is chosen).
  useEffect(() => {
    if (!menuOpen) return undefined;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setMenuOpen(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [menuOpen]);
  // Feature Group 8: a white-labelled host shows its own name and logo.
  const brand = useBranding();
  const mark = brand.white_label && brand.logo_url
    ? <img src={brand.logo_url} alt="" className="h-[22px] w-auto max-w-[88px] object-contain" />
    : <LogoMark size={22} />;

  useEffect(() => {
    let mounted = true;
    // A session is not the same as a usable account. Someone can arrive here
    // with valid tokens and an unverified address -- a bookmarked /pipeline, a
    // second tab, a restored mobile session -- and every data fetch on the
    // page would then fail with 403 EMAIL_NOT_VERIFIED, rendering a dashboard
    // full of errors with nothing explaining why.
    //
    // GET /auth/me is the cheapest request that goes through the same
    // get_current_user dependency as everything else, so it gives the same
    // answer the rest of the page would get, once, before anything renders.
    restoreSession()
      .then((signedIn) => {
        if (!signedIn) {
          if (mounted) {
            // Back to this page after sign-in (lib/returnTo.ts).
            rememberReturnTo(currentPath());
            router.replace("/login");
          }
          return null;
        }
        return me();
      })
      .then((user) => {
        if (!user) return;
        if (!mounted) return;
        if (user.email_verified === false) {
          router.replace(`/check-email?email=${encodeURIComponent(user.email)}`);
          return;
        }
        // Migration 0039: accounts created since then answer the identity
        // questions and verify a phone before the dashboard. Pre-0039
        // accounts carry identity_required=false and never land here.
        if (!pathname.startsWith("/onboarding/verify")
            && needsVerification(user, isPhoneDeferred())) {
          router.replace("/onboarding/verify");
          setReady(true);
          return;
        }
        // Paywall: no purchased plan -> pricing, on every app load, not only
        // straight after sign-in. The server refuses the data anyway (402
        // SUBSCRIPTION_REQUIRED); this keeps the person off a page of errors.
        const gate = planGateRedirect(user, pathname, window.location.search);
        if (gate) {
          router.replace(gate);
          return;
        }
        setReady(true);
      })
      .catch((err) => {
        if (!mounted) return;
        if (isUnverifiedError(err)) {
          router.replace("/check-email");
          return;
        }
        // Anything else -- expired refresh token, backend down -- is the
        // pre-existing behaviour: render, and let the page's own queries
        // surface the failure. Blocking on it would white-screen the app
        // every time the API hiccups.
        setReady(true);
      });
    return () => {
      mounted = false;
    };
    // pathname is read once per mount on purpose: re-running /auth/me on
    // every navigation would add a request to every page change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [router]);

  // One handler for both controls: the sidebar's (md and up) and the top
  // bar's (below md, where the sidebar is not rendered at all).
  // A session that ends while the app is open -- the refresh credential is
  // refused (signed out elsewhere, password changed), the account deleted --
  // has already had its caches dropped (SESSION_ENDED_EVENT). Leave for
  // /login with a full page load rather than sit on a page of errors.
  // Listening only once `ready`: before that the gate above is still deciding
  // and sends a signed-out visitor to /login itself, remembering the page.
  useEffect(() => {
    if (!ready) return undefined;
    const leave = () => hardNavigate("/login");
    window.addEventListener(SESSION_ENDED_EVENT, leave);
    return () => window.removeEventListener(SESSION_ENDED_EVENT, leave);
  }, [ready]);

  // logout() clears the tokens, the selected workspace and (through
  // SESSION_ENDED_EVENT) every cached query; the full page load then drops
  // whatever else this tab holds in memory, so the next account to sign in
  // here starts from nothing of this one's.
  const signOut = () => {
    void logout().then(() => hardNavigate("/login"));
  };

  if (!ready) return null;

  if (template !== "classic") {
    return (
      <TemplateShell template={template} nav={nav} mark={mark} onSignOut={signOut}>
        {children}
      </TemplateShell>
    );
  }

  return (
    <div className="flex min-h-dvh">
      {/* Sidebar (tablet/desktop). Only in the sidebar and icons-only layouts. */}
      {hasSidebar && (
      <aside
        className={cn(
          "no-print sticky top-0 hidden h-dvh flex-col border-r border-border bg-card md:flex",
          iconsOnly ? "w-16" : "w-56",
        )}
        aria-label="Main navigation"
      >
        <div className="flex items-center gap-2 p-4">
          {layout === "sidebar" && (
            <button
              onClick={() => setCollapsed((c) => !c)}
              aria-label="Toggle sidebar"
              className="rounded p-1 hover:bg-muted"
            >
              <Menu size={18} />
            </button>
          )}
          {/* Mark stays visible when collapsed (w-16) — the rail keeps its
              brand anchor; only the wordmark text is dropped. */}
          {mark}
          {!iconsOnly && <span className="font-semibold">{brand.brand_name}</span>}
        </div>
        <nav className="min-h-0 flex-1 space-y-1 overflow-y-auto px-2">
          {nav.map(({ href, label, icon: Icon, hint }) => (
            <Link
              key={href}
              href={href}
              title={iconsOnly ? label : undefined}
              aria-current={pathname.startsWith(href) ? "page" : undefined}
              className={cn(
                "flex items-center gap-3 rounded px-3 py-2 text-sm",
                pathname.startsWith(href)
                  ? "bg-primary text-primary-foreground"
                  : "hover:bg-muted",
              )}
            >
              <Icon size={18} aria-hidden="true" />
              {iconsOnly ? <span className="sr-only">{label}</span> : <NavLabel label={label} hint={hint} />}
              {!iconsOnly && href === "/inbox" && <InboxBadge />}
            </Link>
          ))}
        </nav>
        <div className="shrink-0 p-2">
          <Button
            variant="ghost"
            className="w-full justify-start gap-3"
            onClick={signOut}
          >
            <LogOut size={18} aria-hidden="true" />
            {!collapsed && "Log out"}
          </Button>
        </div>
      </aside>
      )}

      {/* Hidden menu: a panel of every page, opened from the top bar. */}
      {layout === "hidden" && menuOpen && (
        <div className="no-print fixed inset-0 z-30 flex">
          {/* Click target only: the X button is the named control, so the
              backdrop is hidden from assistive technology rather than read
              as a second "Close menu". */}
          <div
            aria-hidden="true"
            className="absolute inset-0 bg-black/50"
            onClick={() => { setMenuOpen(false); }}
          />
          <nav
            aria-label="All pages"
            className="relative flex h-dvh w-64 flex-col space-y-1 overflow-y-auto border-r border-border bg-card p-3"
          >
            <div className="mb-2 flex items-center justify-between">
              <span className="font-semibold">{brand.brand_name}</span>
              <button
                type="button"
                aria-label="Close menu"
                onClick={() => { setMenuOpen(false); }}
                className="rounded p-1 hover:bg-muted"
              >
                <X size={18} aria-hidden="true" />
              </button>
            </div>
            {nav.map(({ href, label, icon: Icon, hint }) => (
              <Link
                key={href}
                href={href}
                onClick={() => { setMenuOpen(false); }}
                aria-current={pathname.startsWith(href) ? "page" : undefined}
                className={cn(
                  "flex items-center gap-3 rounded px-3 py-2 text-sm",
                  pathname.startsWith(href)
                    ? "bg-primary text-primary-foreground"
                    : "hover:bg-muted",
                )}
              >
                <Icon size={18} aria-hidden="true" />
                <NavLabel label={label} hint={hint} />
              </Link>
            ))}
          </nav>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        {/* Top bar */}
        <header className="no-print sticky top-0 z-10 flex h-14 items-center justify-between border-b border-border bg-card px-4">
          <div className="flex items-center gap-2">
            {layout === "hidden" && (
              <Button
                variant="ghost"
                className="h-11 w-11 p-0"
                aria-label="Open menu"
                aria-expanded={menuOpen}
                onClick={() => { setMenuOpen(true); }}
              >
                <Menu size={20} aria-hidden="true" />
              </Button>
            )}
            <span
              className={cn(
                "flex items-center gap-2 font-semibold",
                hasSidebar && "md:hidden",
              )}
            >
              {mark}
              {brand.brand_name}
            </span>
          </div>
          <span className="hidden text-sm text-muted-foreground md:block">
            {NAV.find((n) => pathname.startsWith(n.href))?.label ?? ""}
          </span>
          <div className="flex items-center gap-1">
            {layout === "dropdown" && (
              <label className="flex items-center gap-2 text-xs text-muted-foreground">
                <span className="hidden sm:inline">Page</span>
                <select
                  aria-label="Go to page"
                  className="max-w-[12rem] rounded border border-border bg-card px-2 py-1 text-sm text-foreground"
                  value={currentHref}
                  onChange={(e) => { if (e.target.value) router.push(e.target.value); }}
                >
                  {!currentHref && <option value="">Choose a page</option>}
                  {nav.map(({ href, label }) => (
                    <option key={href} value={href}>{label}</option>
                  ))}
                </select>
              </label>
            )}
            <WorkspaceSwitcher />
            {/* The sidebar is hidden below md and the bottom bar is all
                destinations, so without this a phone -- and the Capacitor
                wrapper -- has no way to sign out. Kept out of the scrolling
                tab bar so it is always on screen, and at the far edge of
                the header so it is not next to anything tapped often. */}
            <Button
              variant="ghost"
              className="h-11 w-11 p-0 md:hidden"
              aria-label="Log out"
              onClick={signOut}
            >
              <LogOut size={20} aria-hidden="true" />
            </Button>
          </div>
        </header>
        <main className="flex-1 p-gutter pb-20 md:pb-gutter">
          {/* Daily send approval: shown on every page while today's automatic
              sending is waiting for a decision (mounted once, like the chat). */}
          <SendApprovalBanner />
          <LiveCallBanner />
          {children}
        </main>
      </div>

      {/* AI support chat (Feature 3).
          Mounted HERE, once, rather than per page: the widget has to be
          reachable from every dashboard screen, and eight pages each
          remembering to render it is eight chances to forget. It sits outside
          <main> so page content cannot scroll it away, and it is only ever
          rendered past the auth + verification gate above -- an unverified
          user hitting /support/chat would just collect 403s. */}
      <ChatWidget />

      {/* Bottom tabs (mobile).

          HORIZONTALLY SCROLLABLE since the Engagement Hub added Calendar and
          Meetings. With `flex-1` and nine items a 360px phone gives each tab
          40px, which is below the 44px minimum touch target on every platform
          guideline and puts two labels on top of each other. Each tab now has
          a 4.5rem basis and does not shrink, so on a narrow phone the bar
          scrolls and every tab stays tappable, while on a wider one they grow
          to fill the width exactly as before.

          Scrolling was chosen over dropping items into an overflow menu:
          every entry here is a top-level destination, and hiding two of them
          behind a "more" button on the platform where the product is most
          often opened is a worse answer than a bar you can swipe. */}
      <nav
        aria-label="Main navigation"
        className="no-print fixed inset-x-0 bottom-0 z-10 flex overflow-x-auto border-t border-border bg-card md:hidden"
      >
        {nav.map(({ href, label, icon: Icon }) => (
          <Link
            key={href}
            href={href}
            aria-current={pathname.startsWith(href) ? "page" : undefined}
            className={cn(
              "flex flex-1 shrink-0 basis-[4.5rem] flex-col items-center gap-0.5 py-2 text-[10px]",
              pathname.startsWith(href)
                ? "text-[rgb(var(--primary))]"
                : "text-muted-foreground",
            )}
          >
            <span className="relative">
              <Icon size={20} aria-hidden="true" />
              {href === "/inbox" && (
                <span className="absolute -right-3 -top-1"><InboxBadge /></span>
              )}
            </span>
            {label}
          </Link>
        ))}
      </nav>
    </div>
  );
}
