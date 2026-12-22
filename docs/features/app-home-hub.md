# App home hub

Status: built on branch `claude/app-home-hub`, not merged, not deployed. Owner: founders.

## Why

The web "Open app" button sent a signed-in visitor straight to the Pipeline
page. The founders asked for a home page instead: an interactive, gradient,
animated landing with the product video and a menu that lists every app page.

## What changes

1. **Routing** (`src/lib/post-login.ts`, `src/lib/homeEntry.ts`). `HUB_PATH`
   is `/hub`. `signedInAppLink` (used only by the web "Open app" button) now
   returns `/hub` when the account is ready (the old destination was
   `/pipeline`). Accounts that still need verification, a plan or a confirmed
   email keep their existing route. Sign-in itself is unchanged: after login
   users still land on `/pipeline`. Changing that is a one-line follow-up if
   wanted.
2. **Page** (`src/app/(app)/hub/page.tsx`, `src/components/hub/HubPage.tsx`):
   - A gradient hero whose colours move (CSS keyframes, no library).
   - The existing product walkthrough video (`HomeVideo`).
   - A floating **Menu** button. Opening it lists every app page from the
     sidebar's own list (`src/components/shell/nav.ts`), so the two cannot drift.
   - Escape closes the menu.
   - Motion stops for visitors who set reduced motion (CSS media query, and
     the existing video check).
3. **Tests**: `src/tests/hubPage.test.tsx` (new); `homeEntry.test.ts` and
   `homePage.test.tsx` updated for the new "Open app" target, the changed
   requirement named in each.

## Hosting and domains (not done here)

The page is served at `calendarharvest.com/hub` by the existing app. Moving it
to `home.calendarharvest.com` or `app.calendarharvest.com` needs a DNS record
and a Vercel domain assignment, which are operator steps outside the code.
Nothing in this change depends on which host is used, because the link is
relative.

## Not verified

- The page has not been viewed in a browser or screenshot-checked. Only the
  automated tests ran.
- The video is the existing walkthrough; no new animated video was made.

## Not done (reported, not fixed)

- Sign-in still lands on `/pipeline` (see above).
- The menu lists pages without grouping or search.
