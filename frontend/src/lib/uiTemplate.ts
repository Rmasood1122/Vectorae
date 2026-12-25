/**
 * Which interface template this person uses (docs/features/ui-templates.md).
 *
 * "classic" is the original interface and the default, so nobody's screen
 * changes until they choose. The choice belongs to the person: it is saved on
 * their account (PUT /me/theme/template) and copied to this browser, so the
 * app opens in it before the server has answered.
 *
 * Every storage call is wrapped: localStorage throws in some private windows,
 * and a look must never be the reason somebody cannot open the app.
 */

import { getTheme, saveUiTemplate } from "@/lib/api/themes";
import { SESSION_ENDED_EVENT } from "@/lib/sessionEvents";

/** The same names as UI_TEMPLATES in app/api/auth.py. */
export const UI_TEMPLATES = ["classic", "a", "b", "c", "d", "e", "f", "g", "h"] as const;
export type UiTemplate = (typeof UI_TEMPLATES)[number];
export type NewTemplate = Exclude<UiTemplate, "classic">;

export const DEFAULT_UI_TEMPLATE: UiTemplate = "classic";

export const UI_TEMPLATE_OPTIONS: ReadonlyArray<{ value: UiTemplate; label: string; description: string }> = [
  { value: "classic", label: "Classic", description: "The original interface. Uses your own colors, font and navigation layout." },
  { value: "a", label: "One at a time", description: "Home is the next decision. Answer it and the next one appears." },
  { value: "b", label: "The route", description: "The path from your offer to a meeting is the menu." },
  { value: "c", label: "Your week", description: "Home is a calendar of your calls, with what needs you beside it." },
  { value: "d", label: "Aurora", description: "Blue, violet and pink. Swipe through what needs you." },
  { value: "e", label: "Orbit", description: "Dark. Every page circles the logo." },
  { value: "f", label: "Layers", description: "Mint and blue. Five layers, from your offer to your meetings." },
  { value: "g", label: "Live map", description: "Electric blue. What needs you beside a map of where your US leads are." },
  { value: "h", label: "Ask", description: "Peach and pink. Tap a question and get the answer with its button." },
];

const KEY = "vectorae.ui_template";
export const UI_TEMPLATE_EVENT = "vectorae:ui-template";

export function isUiTemplate(value: unknown): value is UiTemplate {
  return typeof value === "string" && (UI_TEMPLATES as readonly string[]).includes(value);
}

/** The template this browser shows. Never throws. */
export function uiTemplate(): UiTemplate {
  try {
    const raw = window.localStorage.getItem(KEY);
    return isUiTemplate(raw) ? raw : DEFAULT_UI_TEMPLATE;
  } catch {
    return DEFAULT_UI_TEMPLATE;
  }
}

/** Counts changes, so a slow answer from the server never undoes a newer choice. */
let changes = 0;

export function showUiTemplate(template: UiTemplate): void {
  changes += 1;
  try {
    window.localStorage.setItem(KEY, template);
  } catch {
    /* blocked storage: the account still remembers the choice */
  }
  window.dispatchEvent(new CustomEvent(UI_TEMPLATE_EVENT, { detail: template }));
}

/** Show it now and save it to the account. Rejects when the save failed, with
 *  the screen put back to what the account still says. */
export async function chooseUiTemplate(template: UiTemplate): Promise<void> {
  const before = uiTemplate();
  showUiTemplate(template);
  const mine = changes;
  try {
    await saveUiTemplate(template);
  } catch (err) {
    if (mine === changes) showUiTemplate(before);
    throw err;
  }
}

/** Follow the account: a choice made on another device shows here too. */
export async function syncUiTemplate(): Promise<void> {
  const asked = changes;
  try {
    const saved = (await getTheme()).ui_template;
    const next = isUiTemplate(saved) ? saved : DEFAULT_UI_TEMPLATE;
    if (asked === changes && next !== uiTemplate()) showUiTemplate(next);
  } catch {
    /* offline or signed out: this browser's copy stands */
  }
}

/** The next person to sign in on this browser starts from their own choice. */
if (typeof window !== "undefined") {
  window.addEventListener(SESSION_ENDED_EVENT, () => {
    changes += 1;
    try {
      window.localStorage.removeItem(KEY);
    } catch {
      /* nothing stored */
    }
  });
}
