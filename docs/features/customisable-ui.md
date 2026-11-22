# Choose your own pages, and see the pipeline as a funnel

**Status:** implemented · **Code:** `frontend/src/lib/navPreferences.ts`,
`frontend/src/components/settings/PagesCard.tsx`,
`frontend/src/components/pipeline/FunnelView.tsx`
**Tests:** `frontend/src/tests/navPreferences.test.ts`, `funnelView.test.tsx`

## Hide the pages you do not use

The sidebar has 19 entries. Someone who never pays commission should not look
at a Commissions tab every day. Settings → Appearance → **Pages in your
sidebar** lists every page with a switch.

Hiding a page hides the **link only**. Nothing is deleted, nothing stops
running, no permission changes, and the page still opens from its address.
The server is unaware of the setting.

### Settings can never be hidden

`ALWAYS_VISIBLE` holds `/settings`, and it is enforced **on read as well as on
write** — so a value written by an older build, or edited by hand in dev
tools, still cannot hide it. The switches live on that page: hiding it would
take away the only way back, and the person would have to clear browser
storage to recover their own app. A preference must not be able to lock
someone out.

### Where it is stored, and the honest limit

`localStorage`, not the account. That means no migration and no endpoint, and
it means the choice **does not follow you to another browser or phone** —
open Vectorae elsewhere and every page is back.

Moving it to the account is a server change (a column and an endpoint).
Everything outside `navPreferences.ts` goes through `hiddenPages()` and
`setPageHidden()`, so that move touches one file.

### Failing in the safe direction

Every read and write is wrapped. `localStorage` throws in a private window and
in some embedded browsers, and a thrown preference must never be why someone
cannot see their own app. On any failure — unreadable JSON, a non-array value,
a throwing accessor, a full quota — the answer is **show everything**. A page
wrongly shown is a small annoyance; a page wrongly hidden looks like data loss.

### Updating without a reload

The browser's own `storage` event reaches other tabs but never the tab that
made the change. Without `NAV_VISIBILITY_EVENT` the sidebar would not move
until a reload, which reads as broken. The Shell listens for both.

## The pipeline as a funnel

The board answers "who is where". It cannot answer the question that actually
matters: **where do people fall out**. One account had 542 leads and 16 ready
to send, and the board looked no different from a healthy one unless you
counted cards.

Pipeline → the **Board / Funnel** toggle (remembered in this browser).

Each row shows the count, its share of all leads, a bar, and the gap to the
step above.

### Two deliberate decisions

**The funnel order is not the board order.** A funnel must be monotonic —
each stage a subset of the one above — or the bars lie. `flagged` and
`dropped` are exits, not rungs people climb through, so they appear under
**Left the funnel** with their own counts rather than as bars.

**The gap says "fewer than the step above", not "did not reach".** A test
caught the first wording: with 10 at *Details added* and 0 at *Email found*,
it claimed 10 leads had failed. They had not — they had not got there **yet**.
A funnel cannot tell "not yet" from "never", so the line states the difference
and claims nothing about why.

Wording comes from `lib/plainWords`, the same list the board uses, so the two
views can never disagree about a stage.
