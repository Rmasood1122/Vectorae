import {
  CalendarDays, Mail, MessageSquare, Route, Sun, Users2, type LucideIcon,
} from "lucide-react";

import { NAV, type NavItem } from "@/components/shell/nav";
import type { PendingCategory } from "@/lib/api/pending";

/** The shapes the logo can take (fx.ts POSES). */
export type Pose = "home" | "people" | "emails" | "replies" | "meetings" | "research";

export interface MainPage {
  pose: Pose;
  href: string;
  label: string;
  icon: LucideIcon;
  /** The heading and the line under it at the top of the page. */
  title: string;
  line: string;
}

/** The five places in every template's menu. Each is an existing page. */
export const TABS: MainPage[] = [
  { pose: "home", href: "/hub", label: "Today", icon: Sun, title: "Today", line: "" },
  { pose: "people", href: "/leads", label: "People", icon: Users2, title: "People",
    line: "Everyone found for you, and where each one is now." },
  { pose: "emails", href: "/campaigns", label: "Emails", icon: Mail, title: "Emails",
    line: "Every campaign, what it says, and what is about to send." },
  { pose: "replies", href: "/inbox", label: "Replies", icon: MessageSquare, title: "Replies",
    line: "Everyone who wrote back, on every channel." },
  { pose: "meetings", href: "/meetings", label: "Meetings", icon: CalendarDays, title: "Meetings",
    line: "Your calls, upcoming and past." },
];

export const OFFER: MainPage = {
  pose: "research", href: "/strategies", label: "Your offer", icon: Route, title: "Your offer",
  line: "What you sell, and the research behind it.",
};

export const MAIN_PAGES: MainPage[] = [...TABS, OFFER];

const clean = (path: string) => path.replace(/\/+$/, "") || "/";

/** The main page at exactly this address (not a detail page under it). */
export function mainPageAt(pathname: string): MainPage | undefined {
  return MAIN_PAGES.find((p) => p.href === clean(pathname));
}

/** The main page this address belongs to, for the menu and the logo. */
export function sectionOf(pathname: string): MainPage | undefined {
  const path = clean(pathname);
  return MAIN_PAGES.find((p) => path === p.href || path.startsWith(`${p.href}/`));
}

/** Everything that is not one of the five, grouped. A page added to nav.ts and
 *  not placed here still appears, under "Other". */
const GROUPS: { title: string; hrefs: string[] }[] = [
  { title: "Your outreach", hrefs: ["/strategies", "/pending", "/mailboxes", "/pipeline", "/crm", "/calendar", "/network"] },
  { title: "Results", hrefs: ["/analytics", "/why", "/interrupted", "/overdue", "/commissions"] },
  { title: "Your account", hrefs: ["/team", "/clients", "/usage", "/profile", "/settings"] },
  { title: "Help", hrefs: ["/learn", "/doctor"] },
];

export function moreGroups(nav: readonly NavItem[] = NAV): { title: string; items: NavItem[] }[] {
  const tabs = new Set(TABS.map((t) => t.href));
  const rest = nav.filter((n) => !tabs.has(n.href));
  const placed = new Set(GROUPS.flatMap((g) => g.hrefs));
  return [
    ...GROUPS.map((g) => ({
      title: g.title,
      items: g.hrefs.flatMap((href) => rest.filter((n) => n.href === href)),
    })),
    { title: "Other", items: rest.filter((n) => !placed.has(n.href)) },
  ].filter((g) => g.items.length > 0);
}

/** Which main page each kind of waiting item belongs to. */
export const NEED_POSE: Record<PendingCategory, Pose> = {
  send_approval: "emails",
  send_review: "emails",
  copy_guard_hold: "emails",
  held_message: "emails",
  sequence_approval: "emails",
  mailbox_inactive: "emails",
  flagged_lead: "people",
  linkedin_task: "people",
  reply_draft: "replies",
  inbox_reply: "replies",
  autopilot_hold: "research",
};
