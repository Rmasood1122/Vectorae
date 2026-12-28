import type { NewTemplate } from "@/lib/uiTemplate";
import type { LogoStyle } from "./fx";

/** What the moving parts of a template look like. Colors of the page itself
 *  are CSS variables in templates.css. A, B and C have no moving parts. */
export interface Look {
  style: LogoStyle;
  /** The logo's four colors. */
  pal: string[];
  /** The logo's colors on a white page, where `pal` would be too pale. */
  onWhite?: string[];
  /** The gradient's colors and the color under them. */
  gradient: string[];
  base: string;
  /** Draw the logo on a white disc: its colors are close to the gradient's. */
  disc?: boolean;
}

export const LOOKS: Partial<Record<NewTemplate, Look>> = {
  d: { style: "flow", pal: ["#22d3ee", "#2563ff", "#7c3aed", "#ff4fb0"], disc: true,
       gradient: ["#1f5fe8", "#7c2fe0", "#0a6fbf", "#b8239a"], base: "#4a2be0" },
  e: { style: "dust", pal: ["#ffd23f", "#ff8a3d", "#ff2e93", "#b04dff"],
       gradient: ["#6b0f58", "#2c0a58", "#8a2438", "#4a0d6e"], base: "#31093f" },
  f: { style: "deep", pal: ["#00d49a", "#14c8e0", "#2a6bff", "#7af0c8"],
       gradient: ["#8ff5cf", "#8fe3fb", "#b5cfff", "#d8fff0"], base: "#a9efe4" },
  g: { style: "led", pal: ["#ffe14d", "#8dffd0", "#4de1ff", "#ffffff"],
       onWhite: ["#ffb300", "#0fb892", "#2a7bff", "#2a35d8"],
       gradient: ["#1b2fd0", "#3a14a8", "#0a58c8", "#4a20c0"], base: "#1c1aa8" },
  h: { style: "string", pal: ["#ff9a00", "#ff3d77", "#8b35ff", "#4b3bff"], disc: true,
       gradient: ["#ffd08a", "#ffb0c6", "#d3b8ff", "#ffc7b0"], base: "#ffd3c4" },
};
