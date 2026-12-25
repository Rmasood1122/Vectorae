"use client";

import { useEffect, useState } from "react";

import { DEFAULT_UI_TEMPLATE, UI_TEMPLATE_EVENT, isUiTemplate, uiTemplate, type UiTemplate } from "@/lib/uiTemplate";

/** The template on screen, kept in step with Settings and other tabs. Starts
 *  on the default: localStorage does not exist during the static render. */
export function useUiTemplate(): UiTemplate {
  const [template, setTemplate] = useState<UiTemplate>(DEFAULT_UI_TEMPLATE);
  useEffect(() => {
    // The event carries the choice, so it applies even where storage is blocked.
    const apply = (e?: Event) => {
      const chosen: unknown = e instanceof CustomEvent ? e.detail : null;
      setTemplate(isUiTemplate(chosen) ? chosen : uiTemplate());
    };
    apply();
    window.addEventListener(UI_TEMPLATE_EVENT, apply);
    window.addEventListener("storage", apply);
    return () => {
      window.removeEventListener(UI_TEMPLATE_EVENT, apply);
      window.removeEventListener("storage", apply);
    };
  }, []);
  return template;
}
