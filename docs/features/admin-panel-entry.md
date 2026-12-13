# Admin panel: a way in, and a way out

## The defect

The admin panel was unreachable from the product. It has its own sidebar
once you are inside it (`frontend/src/app/(admin)/admin/layout.tsx`
(NAV_ITEMS), 23 pages), but **nothing in the app linked to it**:

```
grep -rn 'href="/admin' frontend/src --include=*.tsx | grep -v '(admin)'
# -> nothing but SalesNav, which is itself inside the admin panel
```

So every operator control could be opened only by typing a URL. That
includes **Admin > System Settings**, the screen that holds the deployment
switches `app/services/system_settings.py` reads at run time — among them
`send_review_vip_titles`, which is why 354 messages sat held in the send
review queue. Advice of the form "just flip the setting in /admin/settings,
no deploy needed" was true about the server and false about the product: the
screen existed and no door opened onto it.

The reverse was missing too. The admin sidebar's brand mark was a plain
`<div>`, and no page in the panel pointed back, so leaving it meant the
browser's Back button or retyping a URL.

Same shape as GAP-UI-01 and GAP-UI-06: a working control with nothing in
front of it.

## What changed

Two links. No API, no route, no migration, no server code.

1. `frontend/src/components/shell/Shell.tsx` — an **Admin panel** entry in
   the sidebar footer, beside Log out, shown only when
   `useAuthStore().user?.is_admin`. It points at `/admin/users`, the panel's
   first page.

2. `frontend/src/app/(admin)/admin/layout.tsx` — the brand mark is now a
   link to `/pipeline`.

## Decisions worth keeping

**It is not in `NAV`.** `frontend/src/components/shell/nav.ts` drives two
other things: the per-browser visibility switches
(`frontend/src/lib/navPreferences.ts`) and the phone's bottom tab bar. An
operator entry belongs in neither — hideable means a support call to find it
again, and a bottom tab means every non-admin sees a door that will not
open. Pinned by `test_it_is_NOT_in_NAV...`.

**It reads the same store the admin layout gates on.** `AuthUser.is_admin`
from `useAuthStore`, which is exactly what
`app/(admin)/admin/layout.tsx` redirects on. The link and the page it opens
cannot disagree about who is an admin.

**Hiding the link is not the access control.** The server refuses admin data
to a non-admin, and `/admin` redirects one home. This change only stops
showing a door that would not open; it does not grant or restrict anything.

## Not covered

- **Phones.** The sidebar is `hidden md:flex`, so the link appears from the
  `md` breakpoint up. The admin panel is a set of wide data tables and has
  no mobile layout of its own, so it is still URL-only on a phone.
- **A non-admin owner.** `is_admin` is the platform-operator flag, not the
  workspace owner's role. An account that owns a workspace but is not a
  platform admin still cannot reach System Settings, by design — those
  switches are deployment-wide (M-1: treat every deployment as
  multi-tenant).
- The panel's own pages are unchanged; nothing was added to or removed from
  `NAV_ITEMS`.

## Tests

`frontend/src/tests/adminPanelEntry.test.tsx` — 4 tests: an admin gets the
link and it points at `/admin/users`; a non-admin does not; a signed-out
render does not; and `NAV` holds no `/admin` entry. One failed before the
change (`npx vitest run src/tests/adminPanelEntry.test.tsx` -> 1 failed,
3 passed), all four pass after.
