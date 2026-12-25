"use client";

/** The top of the five main pages (and "Your offer") in a template: its
 *  heading and one line; in D to H on a moving gradient with the logo in that
 *  page's shape. The page's own heading is hidden in templates.css, so there
 *  is still exactly one. */

import { useBranding } from "@/lib/branding";
import type { NewTemplate } from "@/lib/uiTemplate";
import { FilmClip } from "./Film";
import { LOOKS } from "./looks";
import { BigLogo, Gradient } from "./Moving";
import type { MainPage } from "./pages";

export function PageBanner({ template, page }: { template: NewTemplate; page: MainPage }) {
  const look = LOOKS[template];
  const brand = useBranding();
  if (!look) {
    return <header className="tp-title"><h1>{page.title}</h1><p>{page.line}</p></header>;
  }
  return (
    <header className="tp-banner">
      <Gradient look={look} />
      <div>
        <h1>{page.title}</h1>
        <p>{page.line}</p>
        {!brand.white_label && <FilmClip template={template} pose={page.pose} />}
      </div>
      <BigLogo look={look} />
    </header>
  );
}
