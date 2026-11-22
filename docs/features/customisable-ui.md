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

Each row shows the count, its share of all leads, a bar, and how many are
still waiting at the stage above.

### Counting is cumulative, and that is the whole correctness of the view

A rung counts everyone at that stage **or any later one**, because someone now
at *Email sent* did reach *Company found*.

The first version counted the **exact** status, which made the funnel
non-monotonic and inverted it: a healthy pipeline of 100 contacted leads drew
an **empty top** and printed "100 fewer than the step above" — the opposite of
what had happened. A funnel that misstates where people fall out is worse than
no funnel, because it is believed.

A lead that **exited** (stopped, needs your check, lost, not a fit) is on no
rung: its status cannot tell us which rung it reached before leaving, and
guessing would invent data. Exits are counted on their own under **Left the
funnel**.

### Every status is placed, by the compiler

`STAGE_ROLE: Record<LeadStatus, "rung" | "exit">` makes it a **compile error**
to add a status to the API union without placing it. The first version listed
rungs and exits by hand and silently omitted `opportunity`, `closed_lost` and
`disqualified` — those leads counted towards the total and appeared on no row,
so the percentages did not add up.

### The gap line says what it measures

With cumulative counting the gap between two rungs is exactly the number of
leads sitting at the earlier one, so the line names it: **"60 still at Company
found"**. It claims nothing about failure — a lead waiting at a stage has not
been lost, it has not moved on **yet**, and a funnel cannot tell "not yet"
from "never".

Wording comes from `lib/plainWords`, the same list the board uses, so the two
views can never disagree about a stage.
