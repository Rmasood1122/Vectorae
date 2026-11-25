/**
 * Which pages a person wants in their own sidebar.
 *
 * Not everyone uses every page. Someone who never pays commission should not
 * have to look at a Commission tab every day. This lets each person hide the
 * pages they do not use and bring them back whenever they want.
 *
 * WHERE IT IS STORED, AND THE HONEST LIMIT
 * In this browser (localStorage), not on the server. That means it is instant
 * and needs no migration, and it also means it does NOT follow you to another
 * browser or another computer -- open Vectorae on your phone and you see
 * every page again. Moving it to the account is a server change (a column, an
 * endpoint); everything outside this file reads `hiddenPages()` and
 * `setPageHidden()`, so that move touches this file only.
 *
 * Every read and write is wrapped: localStorage throws in a private window
 * and in some embedded browsers, and a thrown preference must never be the
 * reason a person cannot see their own app. On any failure we fall back to
 * "show everything", which is the safe direction -- a page wrongly shown is a
 * small annoyance, a page wrongly hidden looks like data loss.
 */

import type { NavItem } from "@/components/shell/nav";

const KEY = "vectorae.hidden_pages";

/**
 * Fired after a change so the sidebar updates at once.
 *
 * The browser's own "storage" event only reaches OTHER tabs, never the tab
 * that made the change -- so without this, hiding a page in Settings would
 * do nothing visible until a reload, and read as broken.
 */
export const NAV_VISIBILITY_EVENT = "vectorae:nav-visibility";

function announce(): void {
  try {
    window.dispatchEvent(new Event(NAV_VISIBILITY_EVENT));
  } catch {
    /* no window (server render) — nothing is listening anyway */
  }
}

/**
 * Pages that can never be hidden.
 *
 * Settings is where the switches live. Hiding it would take away the only way
 * back, and the person would have to clear their browser storage to recover
 * their own app. A preference must not be able to lock someone out.
 */
export const ALWAYS_VISIBLE: ReadonlySet<string> = new Set(["/settings"]);

/** True when this page is allowed to be hidden. */
export function canHide(href: string): boolean {
  return !ALWAYS_VISIBLE.has(href);
}

/** The hrefs this browser has hidden. Never throws. */
export function hiddenPages(): string[] {
  try {
    const raw = window.localStorage.getItem(KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    // A page that may not be hidden is dropped on READ as well as on write,
    // so a stored value from an older build (or a hand-edited one) cannot
    // hide Settings.
    return parsed.filter(
      (h): h is string => typeof h === "string" && canHide(h),
    );
  } catch {
    return [];
  }
}

/** Hide or show one page. Returns the new hidden list. Never throws. */
export function setPageHidden(href: string, hidden: boolean): string[] {
  const current = new Set(hiddenPages());
  if (hidden && canHide(href)) current.add(href);
  if (!hidden) current.delete(href);
  const next = [...current];
  try {
    window.localStorage.setItem(KEY, JSON.stringify(next));
  } catch {
    // Storage is full or blocked. The sidebar still updates for this view;
    // the choice just will not survive a reload. Better than crashing.
  }
  announce();
  return next;
}

/** Show every page again. */
export function showAllPages(): void {
  try {
    window.localStorage.removeItem(KEY);
  } catch {
    /* see setPageHidden */
  }
  announce();
}

/** The nav to render: the full list minus what this browser has hidden. */
export function visibleNav(nav: readonly NavItem[]): NavItem[] {
  const hidden = new Set(hiddenPages());
  return nav.filter((item) => !hidden.has(item.href));
}
