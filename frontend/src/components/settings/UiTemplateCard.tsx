"use client";

/** Choose the interface template (Settings > Appearance). Applies at once and
 *  is saved to the person's own account. Native radio buttons, as in
 *  NavLayoutCard. */

import { useId, useState } from "react";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useToast } from "@/components/ui/toast";
import { UI_TEMPLATE_OPTIONS, chooseUiTemplate, type UiTemplate } from "@/lib/uiTemplate";
import { useUiTemplate } from "@/lib/useUiTemplate";

/** Each template's own background and accents, as a small picture. */
const SWATCH: Record<UiTemplate, string> = {
  classic: "linear-gradient(90deg, #111827 26%, #f8fafc 26%)",
  a: "linear-gradient(#1a47e8 62%, #ffffff 62%)",
  b: "linear-gradient(100deg, #070b3f 38%, #1fd6ff 38% 46%, #3f6dff 46% 54%, #a05bff 54% 62%, #070b3f 62%)",
  c: "linear-gradient(90deg, #6a35d9 20%, #f4f1fb 20% 58%, #ff9a62 58% 74%, #f4f1fb 74%)",
  d: "linear-gradient(120deg, #22d3ee, #2563ff 35%, #7c3aed 65%, #ff4fb0)",
  e: "radial-gradient(circle at 50% 50%, #ffd23f 12%, #ff2e93 26%, #4a0d6e 48%, #160524 72%)",
  f: "linear-gradient(120deg, #8ff5cf, #6fe6e6 40%, #7fd4ff 70%, #8fb6ff)",
  g: "linear-gradient(120deg, #0a58c8, #1b2fd0 45%, #3a14a8 80%, #8dffd0)",
  h: "linear-gradient(120deg, #ffd08a, #ffb0c6 45%, #d3b8ff)",
};

export function UiTemplateCard() {
  const group = useId();
  const toast = useToast();
  const current = useUiTemplate();
  const [saving, setSaving] = useState(false);

  const choose = async (next: UiTemplate) => {
    setSaving(true);
    try {
      await chooseUiTemplate(next);
    } catch (err) {
      toast(err instanceof Error ? err.message : "The template was not saved.", "error");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card aria-label="Template">
      <CardHeader><CardTitle className="text-sm">Template</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <p className="text-sm text-muted-foreground">
          How the app looks and where its menu is. Every page and every setting
          stays available in all of them. Your choice is saved to your account
          and does not change what your teammates see.
        </p>
        <fieldset className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3" aria-busy={saving}>
          <legend className="sr-only">Template</legend>
          {UI_TEMPLATE_OPTIONS.map((option) => {
            const selected = current === option.value;
            const id = `${group}-${option.value}`;
            return (
              <label key={option.value} htmlFor={id}
                     className={`cursor-pointer overflow-hidden rounded-lg border focus-within:ring-2 focus-within:ring-primary ${
                       selected ? "border-primary ring-1 ring-primary" : "border-border hover:bg-muted"}`}>
                <span aria-hidden="true" className="block h-16 border-b border-border" style={{ background: SWATCH[option.value] }} />
                <span className="flex gap-3 p-3">
                  <input id={id} type="radio" name={group} value={option.value} checked={selected}
                         onChange={() => { void choose(option.value); }}
                         aria-label={option.label} aria-describedby={`${id}-about`} className="mt-1 h-4 w-4 shrink-0" />
                  <span>
                    <span className="block font-medium">{option.label}</span>
                    <span id={`${id}-about`} className="block text-sm text-muted-foreground">{option.description}</span>
                  </span>
                </span>
              </label>
            );
          })}
        </fieldset>
        {current !== "classic" && (
          <p className="text-sm text-muted-foreground">
            This template has its own colors, font and menu, so the preset,
            color, font, background and navigation layout settings below apply
            to Classic only.
          </p>
        )}
      </CardContent>
    </Card>
  );
}
