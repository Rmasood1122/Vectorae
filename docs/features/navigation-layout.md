# Navigation layout

Settings > Appearance > **Navigation layout** lets each person choose how the
pages are shown on a desktop or tablet. It applies to this browser only.

| Layout | What is shown |
|---|---|
| Full sidebar (default) | The labelled sidebar, with its collapse toggle. The layout every person already had. |
| Icons only | A narrow strip of page icons. Each icon has its page name as a tooltip and an accessible name. |
| Dropdown | No sidebar. A page picker in the top bar, like the workspace picker. |
| Hidden menu | No sidebar. A menu button in the top bar opens a panel of every page; Escape or its close button closes it. |

The phone's bottom tab bar is unchanged in all four layouts.

## Where it is stored

In this browser's `localStorage`, key `vectorae.nav_layout`, like the
hidden-pages preference. It does not follow the account to another browser or
computer. Moving it to the account would be a server change and is not part of
this feature.

## Failure behaviour

Any stored value this build does not recognise, and any browser that blocks
storage, falls back to the full sidebar. A layout can never remove every way to
reach a page: the bottom tab bar on phones, and the Settings page in every
layout, remain reachable.

## Code

- `frontend/src/lib/navLayout.ts`: the choice, the options and the storage.
- `frontend/src/components/settings/NavLayoutCard.tsx`: the Settings card.
- `frontend/src/components/shell/Shell.tsx`: renders the layout.

## Tests

- `frontend/src/tests/navLayout.test.ts`: storage, defaults, unknown values, blocked storage.
- `frontend/src/tests/navLayoutShell.test.tsx`: what each layout renders, and that a change applies without a reload.
- `frontend/src/tests/navLayoutCard.test.tsx`: the Settings card.

Not checked in a browser: the visual result of each layout has not been looked
at on a screen.
