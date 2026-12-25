# Interface templates (Settings > Appearance > Template)

Status: built 2026-12-25 on branch `claude/clever-davinci-oj3az3`. Not merged, not deployed.
Owner: co-founders. Code: `app/api/auth.py` (put_ui_template), `frontend/src/lib/uiTemplate.ts`,
`frontend/src/lib/useUiTemplate.ts`, `frontend/src/components/templates/`,
`frontend/src/components/settings/UiTemplateCard.tsx`, `frontend/src/app/(app)/templates.css`,
`frontend/public/templates/`. Tests: `tests/test_ui_template.py`,
`frontend/src/tests/uiTemplate.test.tsx`.

## 1. Requirement

Founder request: build all eight design templates (A to H) in the app and let each user choose
one in Settings.

| Value | Name | Home screen |
|---|---|---|
| `classic` | Classic | The original interface. **The default**: nobody's screen changes until they choose |
| `a` | One at a time | The next decision on one card |
| `b` | The route | Offer to meeting as a curve, which is also the menu on every page |
| `c` | Your week | A calendar of calls, with what needs you beside it |
| `d` | Aurora | Swipe through what needs you |
| `e` | Orbit | Dark; every page circles the logo |
| `f` | Layers | Five layers to lift |
| `g` | Live map | What needs you beside a map of the newest leads |
| `h` | Ask | A question box and five common questions |

## 2. Storage

`users.theme_json["ui_template"]`, so no migration. `PUT /me/theme/template` with
`{"template": "d"}` saves it and answers `{"template": "d"}`; any other name is 422. It is read
back in `GET /me/theme`. `PUT /me/theme` (colors) keeps it. `/me` routes act as the signed-in
person, so a workspace member's choice never changes the owner's screen.

The browser keeps a copy (`vectorae.ui_template`) so the app opens in the template at once; the
account's answer then wins, unless the person chose again while it was being fetched. The copy is
removed when the session ends (MEMORY M-105). A failed save puts the screen back and says so.

## 3. What a template changes, and what it cannot

- `Shell.tsx` still does every check (session, email, plan, identity). `TemplateShell` only draws.
- Every page stays reachable: five in the menu, the rest under More, less those the person hid in
  Settings. A test fails if a page in `nav.ts` is not reachable.
- Kept in every template: today's send approval, live calls, support chat, workspace switcher,
  log out.
- The home screens are new. They list `GET /pending` and approve only through the route the
  server names for an item, one at a time, exactly as the Needs approval page does. **No send-path
  or approval rule changed (R-L1).** "Later" only moves an item to the back for this visit.
- The other pages are the existing pages in the template's colors, font and frame. They were
  restyled, not rebuilt.
- If the list cannot be loaded the home screen says that; it never says "All clear".
- White label: the brand's name, logo and primary color are kept; the changing logo and the films,
  which are Vectorae's, are not shown.
- Preset, colors, font, background and navigation layout apply to Classic only. The card says so.

## 4. Motion

D to H have a moving gradient, a logo that takes a different shape on each main page, and an
18-second silent film (one three-second part of it on each page). All of it is drawn or served by
this app: no new dependency and no third-party request. One frame loop serves every canvas and
stops when none is on screen. The pause button and the system's reduced-motion setting stop it.
Films total 3.1 MB and load only when played; each home screen is its own chunk.

Template H matches words in the browser. It makes no model call; the only thing it sends is a
name, to the person's own lead search. Template G places a lead only when its record supports a
US state: a two-letter code counts only beside its country ("CA" is also Canada). It covers the
newest 200 leads and says how many it could not place.

Fonts are self-hosted under the SIL Open Font License (`public/templates/FONTS-LICENSE.txt`).

## 5. Open

- Not tested in Safari, on a real phone (battery use included), with a screen reader, with real
  users, or against live data. Browser checks ran in Chromium on synthetic data.
- The Android app ships this same UI and needs its own release to get it.
- Undo after approving, and offering call slots inside a reply (both in the design demo), are not
  built: there is no send delay to undo within.
