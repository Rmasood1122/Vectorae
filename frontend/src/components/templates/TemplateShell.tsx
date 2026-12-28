"use client";

/**
 * The app's frame in templates A to H. Shell.tsx has already checked the
 * session, the email, the plan and the identity questions; this only draws.
 *
 * Everything the classic frame carries is here too: every page (five in the
 * menu, the rest under More, minus the ones this person hid), the workspace
 * switcher, log out, today's send approval, live calls and the support chat.
 */

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Ellipsis, LogOut } from "lucide-react";

import { SendApprovalBanner } from "@/components/campaigns/SendApprovalBanner";
import { LiveCallBanner } from "@/components/calls/LiveCallBanner";
import { InboxBadge } from "@/components/shell/InboxBadge";
import { NAV, type NavItem } from "@/components/shell/nav";
import { NavLabel } from "@/components/shell/NavLabel";
import { WorkspaceSwitcher } from "@/components/shell/WorkspaceSwitcher";
import { ChatWidget } from "@/components/support/ChatWidget";
import { useBranding } from "@/lib/branding";
import type { NewTemplate } from "@/lib/uiTemplate";
import { setPose } from "./fx";
import { LOOKS } from "./looks";
import { LiveLogo, MotionButton } from "./Moving";
import { PageBanner } from "./PageBanner";
import { TABS, mainPageAt, moreGroups, sectionOf } from "./pages";
import { RouteMenu } from "./RouteMenu";

interface Props {
  template: NewTemplate;
  /** The pages this person has not hidden (Settings > Appearance). */
  nav: NavItem[];
  mark: ReactNode;
  onSignOut: () => void;
  children: ReactNode;
}

function MoreMenu({ nav, onSignOut, label }: { nav: NavItem[]; onSignOut: () => void; label?: boolean }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const pathname = usePathname();
  useEffect(() => { setOpen(false); }, [pathname]);
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setOpen(false);
      button.current?.focus();
    };
    const onDown = (e: PointerEvent) => {
      if (!root.current?.contains(e.target as Node)) setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onDown);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onDown);
    };
  }, [open]);
  return (
    <div ref={root} className="tp-more">
      <button ref={button} type="button" className={label ? "tp-tab" : "tp-round"} aria-expanded={open}
              aria-label="More pages" onClick={() => setOpen((v) => !v)}>
        <Ellipsis size={22} aria-hidden="true" />{label && <span>More</span>}
      </button>
      {open && (
        <nav aria-label="More pages" className="tp-panel">
          <WorkspaceSwitcher />
          {moreGroups(nav).map((group) => (
            <div key={group.title}>
              <p>{group.title}</p>
              {group.items.map(({ href, label: name, icon: Icon, hint }) => (
                <Link key={href} href={href} aria-current={pathname.startsWith(href) ? "page" : undefined}>
                  <Icon size={18} aria-hidden="true" />
                  <NavLabel label={name} hint={hint} />
                </Link>
              ))}
            </div>
          ))}
          <button type="button" onClick={onSignOut}><LogOut size={18} aria-hidden="true" />Log out</button>
        </nav>
      )}
    </div>
  );
}

export function TemplateShell({ template, nav, mark, onSignOut, children }: Props) {
  const pathname = usePathname();
  const brand = useBranding();
  const look = LOOKS[template];
  const section = sectionOf(pathname);
  const page = mainPageAt(pathname);
  const home = page?.pose === "home";

  // On <html>, not on a wrapper: dialogs and menus render outside the wrapper
  // and need the template's colors too. Removed when the shell unmounts, so
  // the public pages and sign-in never wear it.
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.dataset.ui = template;
    if (brand.white_label && brand.primary_color) root.dataset.uiBrand = "1";
    return () => {
      delete root.dataset.ui;
      delete root.dataset.uiBrand;
    };
  }, [template, brand.white_label, brand.primary_color]);
  const pose = section?.pose ?? "home";
  useEffect(() => { setPose(pose); }, [pose]);

  const shown = new Set(nav.map((n) => n.href));
  const hidden = new Set(NAV.filter((n) => !shown.has(n.href)).map((n) => n.href));
  const logo = look && !brand.white_label
    ? <span className="tp-nav-logo"><LiveLogo look={look} onWhite={!home} /></span>
    : mark;
  const more = <MoreMenu nav={nav} onSignOut={onSignOut} label={template === "c"} />;
  const tabs = (
    <nav className="tp-tabs" aria-label="Main navigation">
      {TABS.filter((t) => !hidden.has(t.href)).map(({ href, label, icon: Icon, pose: p }) => (
        <Link key={href} href={href} className="tp-tab" aria-current={section?.href === href ? "page" : undefined}>
          <Icon size={21} aria-hidden="true" />
          <span>{template === "c" && p === "home" ? "Week" : label}</span>
          {p === "replies" && <InboxBadge />}
        </Link>
      ))}
    </nav>
  );

  return (
    <div className="tp" data-home={home ? "" : undefined}>
      <a className="tp-skip" href="#tp-main">Skip to content</a>
      <LiveCallBanner />
      <header className="tp-top no-print">
        <div className="tp-bar">
          <Link href="/hub" className="tp-brand" aria-label={`${brand.brand_name}, home`}>
            {logo}<span>{brand.brand_name}</span>
          </Link>
          {template !== "b" && tabs}
          {look && <MotionButton />}
          {more}
        </div>
        {template === "b" && <RouteMenu at={section?.pose} hidden={hidden} />}
      </header>
      <main id="tp-main" className={home ? "tp-home" : "tp-page"}>
        {/* The home screen shows today's approval as one of its own items. */}
        {!home && <SendApprovalBanner />}
        {page && !home && <PageBanner template={template} page={page} />}
        <div className={page && !home ? "tp-content tp-titled" : "tp-content"}>{children}</div>
      </main>
      <ChatWidget />
    </div>
  );
}
