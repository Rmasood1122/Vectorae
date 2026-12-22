/**
 * How the app's navigation is laid out in this browser.
 *
 * Four layouts, chosen in Settings > Appearance:
 *   sidebar   the full sidebar with labels (the original layout, the default)
 *   rail      a narrow strip of icons only; each page's name is in its tooltip
 *   dropdown  no sidebar; a page picker in the top bar, like the workspace picker
 *   hidden    no sidebar; a menu button in the top bar opens every page in a panel
 *
 * The phone's bottom tab bar is the same in all four: it is the only navigation
 * a phone has, so no preference can remove it.
 *
 * WHERE IT IS STORED, AND THE HONEST LIMIT
 * In this browser (localStorage), like the hidden-pages preference in
 * navPreferences.ts. It does not follow you to another browser or computer.
 *
 * Every read and write is wrapped: localStorage throws in a private window and
 * in some embedded browsers. On any failure the layout is the full sidebar,
 * the layout every person already had. A value this build does not recognise
 * (an older or hand-edited one) also falls back to that default.
 */

export const NAV_LAYOUTS = ["sidebar", "rail", "dropdown", "hidden"] as const;
export type NavLayout = (typeof NAV_LAYOUTS)[number];

export const DEFAULT_NAV_LAYOUT: NavLayout = "sidebar";

const KEY = "vectorae.nav_layout";

/** Fired after a change so the shell re-renders at once. The browser's own
 *  "storage" event only reaches other tabs, never the tab that made the change. */
export const NAV_LAYOUT_EVENT = "vectorae:nav-layout";

export const NAV_LAYOUT_OPTIONS: ReadonlyArray<{
  value: NavLayout;
  label: string;
  description: string;
}> = [
  {
    value: "sidebar",
    label: "Full sidebar",
    description: "Every page listed on the left, with its name. The original layout.",
  },
  {
    value: "rail",
    label: "Icons only",
    description: "A narrow strip of page icons on the left. Hover over an icon to see its name.",
  },
  {
    value: "dropdown",
    label: "Dropdown",
    description: "No sidebar. Pick a page from a menu at the top, the same way you pick a workspace.",
  },
  {
    value: "hidden",
    label: "Hidden menu",
    description: "No sidebar and no menu on screen. A button at the top opens every page in a panel.",
  },
];

export function isNavLayout(value: unknown): value is NavLayout {
  return typeof value === "string" && (NAV_LAYOUTS as readonly string[]).includes(value);
}

/** The layout this browser uses. Never throws. */
export function navLayout(): NavLayout {
  try {
    const raw = window.localStorage.getItem(KEY);
    return isNavLayout(raw) ? raw : DEFAULT_NAV_LAYOUT;
  } catch {
    return DEFAULT_NAV_LAYOUT;
  }
}

/** Save the layout and announce it. Never throws. */
export function setNavLayout(layout: NavLayout): void {
  try {
    window.localStorage.setItem(KEY, layout);
  } catch {
    // Storage is full or blocked: this view still changes, the choice just
    // does not survive a reload. Better than crashing.
  }
  try {
    window.dispatchEvent(new Event(NAV_LAYOUT_EVENT));
  } catch {
    /* no window (server render) */
  }
}
