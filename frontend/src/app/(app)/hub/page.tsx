/**
 * app/(app)/hub -- the app's home. The web "Open app" button lands here for a
 * ready account (src/lib/homeEntry.ts). Every page of the app is one click
 * away from the floating menu.
 */

import { HubPage } from "@/components/hub/HubPage";

export default function Hub() {
  return <HubPage />;
}
