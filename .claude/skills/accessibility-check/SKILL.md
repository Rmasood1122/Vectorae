---
name: accessibility-check
description: WCAG 2.2 AA accessibility check for Vectorae web pages and components (Next.js static export, Radix UI, Tailwind), splitting what eslint-plugin-jsx-a11y and axe-core can catch automatically from the keyboard, focus, screen-reader and contrast checks a person must do, with a findings report. Use when building or changing a page, form, dialog or component in frontend/, and before launching public marketing pages.
---

# Accessibility check (WCAG 2.2 AA)

Facts: UI primitives are Radix (`@radix-ui/react-*`: dialog, dropdown, select, tabs, toast,
tooltip), which ship keyboard and ARIA behavior; custom components do not. GAP-A11Y-01 (zoom
disabled by the viewport meta) was fixed in `frontend/src/app/layout.tsx`; keep it fixed.
Pages render in the browser and in the Capacitor Android WebView.

## 1. Automated (catches roughly a third of issues; never the whole check)
Lint with the full jsx-a11y recommended set (the plugin is installed via `eslint-config-next`):
```bash
cd frontend && mkdir -p .agent-scratch && cat > .agent-scratch/a11y.eslint.config.mjs <<'EOF'   # must sit inside frontend/ to resolve plugins
import jsxA11y from "eslint-plugin-jsx-a11y";
import tsParser from "@typescript-eslint/parser";
export default [{ files: ["src/**/*.{tsx,jsx}"], ...jsxA11y.flatConfigs.recommended,
  languageOptions: { ...jsxA11y.flatConfigs.recommended.languageOptions, parser: tsParser } }];
EOF
npx eslint -c .agent-scratch/a11y.eslint.config.mjs src/app/<route> src/components/<changed>
```
Baseline 2026-11-13 (whole `src/`, 260 files): 28 jsx-a11y findings, led by
`label-has-associated-control` (14), `media-has-caption` (3), `no-autofocus` (3). New code adds zero.

Rendered-page scan with axe-core (present in `node_modules` transitively; a committed axe test needs
`@axe-core/playwright` as a dev dependency, which is R-C3: ask first). One-off scan of a local build:
```bash
cd frontend && npm run serve:export &      # serves out/ (needs a successful build)
node -e '
const {chromium}=require("@playwright/test");
(async()=>{const b=await chromium.launch();const p=await b.newPage();
await p.goto(process.argv[1]);await p.addScriptTag({path:require.resolve("axe-core")});
const r=await p.evaluate(()=>axe.run({runOnly:["wcag2a","wcag2aa","wcag21aa","wcag22aa"]}));
console.log(JSON.stringify(r.violations.map(v=>({id:v.id,impact:v.impact,n:v.nodes.length,help:v.help})),null,1));
await b.close();})()' http://localhost:3000/pricing/
```

## 2. Manual checklist (do every item for each changed page; record pass/fail)
**Keyboard and focus**
- [ ] Every interactive element is reachable with Tab and operable with Enter/Space; order follows the visual order.
- [ ] Focus is always visible (2.4.7) and not hidden behind sticky headers or the offline banner (2.4.11 Focus Not Obscured, new in 2.2).
- [ ] Dialogs (`DeleteStrategyDialog`, Radix Dialog/AlertDialog) trap focus, close on Escape, and return focus to the trigger.
- [ ] No keyboard trap anywhere else (2.1.2).
- [ ] Drag-only interactions (CRM boards, reordering) have a single-pointer or keyboard alternative (2.5.7 Dragging Movements, new in 2.2).

**Semantics**
- [ ] One `<h1>` per page; headings do not skip levels; landmarks `header`, `nav`, `main`, `footer`.
- [ ] Buttons are `<button>`, links are `<a href>`; no clickable `<div>`.
- [ ] Icon-only buttons (lucide icons) have `aria-label`; decorative icons `aria-hidden="true"`.
- [ ] Tables (leads, CRM, admin) use `<th scope>`; sortable headers announce sort state (`aria-sort`).
- [ ] Live updates (toasts via `sonner`, CRM SSE stream, pipeline progress) use a polite live region.

**Contrast and visuals**
- [ ] Text contrast ≥ 4.5:1 (≥ 3:1 for ≥ 24 px or bold ≥ 18.66 px); UI component and focus indicator contrast ≥ 3:1 (1.4.11).
- [ ] Status is never color-only (lead status chips, F-P-T-A bands, campaign state): add text or icon.
- [ ] Page works at 200% zoom and at 320 CSS px width without horizontal scroll (1.4.10).
- [ ] Target size ≥ 24×24 CSS px or adequate spacing (2.5.8 Target Size Minimum, new in 2.2).

**Forms and errors** (login, signup, onboarding, strategy creation, consent and opt-in pages)
- [ ] Every input has a programmatic label; required fields are marked in text, not only with `*` color.
- [ ] Errors identify the field and say how to fix it (3.3.1, 3.3.3); focus moves to the first error.
- [ ] `autocomplete` set on name, email, password, phone (1.3.5).
- [ ] No re-entering data already given in the same flow (3.3.7 Redundant Entry, new in 2.2).
- [ ] Login has no cognitive test beyond username/password; paste allowed (3.3.8 Accessible Authentication, new in 2.2).
- [ ] The public unsubscribe and WhatsApp opt-in pages work with a keyboard and a screen reader; they are legal surfaces.

**Motion**
- [ ] Animations respect `prefers-reduced-motion` (Tailwind `motion-reduce:` variants); nothing flashes > 3 times per second.
- [ ] Auto-advancing content (walkthrough video, carousels) can be paused.

**Screen reader spot check** (NVDA + Firefox or VoiceOver + Safari; TalkBack for the Android build)
- [ ] Page title announces the page; the main action is discoverable via headings or landmarks.

## 3. Report
```
## Accessibility — <route/component> — <date> — <commit>
Automated: eslint jsx-a11y <n> errors; axe <n> violations (ids)
| # | WCAG SC | Level | Element (path:line or selector) | Problem | Fix | Status |
Manual checklist: <n>/<total> pass; failures listed above
Not tested (and why):
```
Blocking: any Level A failure, any failure on login/signup/unsubscribe/opt-in, any keyboard trap.
