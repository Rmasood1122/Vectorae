"use client";

/**
 * app/(app)/hub -- the app's home. The web "Open app" button lands here for a
 * ready account (src/lib/homeEntry.ts). Which home screen is shown follows the
 * interface template chosen in Settings > Appearance (lib/uiTemplate.ts).
 */

import { HubPage } from "@/components/hub/HubPage";
import { TemplateHome } from "@/components/templates/home/TemplateHome";
import { useUiTemplate } from "@/lib/useUiTemplate";

export default function Hub() {
  const template = useUiTemplate();
  return template === "classic" ? <HubPage /> : <TemplateHome template={template} />;
}
