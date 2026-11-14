---
name: bundle-optimizer
description: Measure-first JavaScript bundle reduction for the Vectorae Next.js static export (frontend/out). Produces a per-route gzip baseline with measure_bundles.py, applies dynamic imports, tree-shaking fixes and dependency swaps, and proves the win with a before/after table against per-route budgets. Use when a page feels slow to load, a dependency is added to frontend/package.json, or before a marketing launch of public pages.
---

# Bundle optimizer (frontend/)

Stack facts: Next 16.4.5 with `output: 'export'` (static, no server), built with
`next build --webpack`; the same export ships to Vercel and into the Capacitor Android app.
Public marketing pages (`/`, `/pricing/`, `/compare/*`, `/what-is-vectorae/`) matter most for
SEO and first impression; app pages are behind login (`(app)`, `(admin)` route groups).

## 1. Baseline (never optimize without it)
```bash
cd frontend && npm ci && NEXT_PUBLIC_API_URL=https://api.example.invalid npm run build   # writes out/; next.config.js refuses a local or unset URL
cd .. && python3 .claude/skills/bundle-optimizer/measure_bundles.py --json > .agent-scratch/bundles-before.json
python3 .claude/skills/bundle-optimizer/measure_bundles.py | head -25
```
Field data: Vercel Speed Insights (`@vercel/speed-insights` is installed) → Vercel dashboard.
Lab data for one page: `npx lighthouse https://www.calendarharvest.com/pricing/ --only-categories=performance`
(tool run, not a dependency).

## 2. Budgets (initial-load JS, gzip, from `measure_bundles.py`)
| Route class | Budget | Why |
|---|---:|---|
| Public marketing / SEO pages | 180 KB | crawlers and first-visit mobile users |
| Auth pages (`/login/`, `/signup/`) | 200 KB | conversion step |
| App pages | 300 KB | logged-in, cached after first load |
These are starting budgets: set them to the measured baseline rounded down to the next 10 KB if
the baseline is already under, so they only ratchet down. Record the chosen numbers in `MEMORY.md`.

## 3. Find the weight
```bash
rg -n "^import .* from ['\"](recharts|@tanstack/react-query-devtools|lucide-react)['\"]" frontend/src | head -40
rg -n "import \* as" frontend/src | head          # namespace imports defeat tree-shaking
rg -ln "\"use client\"" frontend/src/app | wc -l   # client components pull their imports into the bundle
```

## 4. Moves, in order of payoff
| Move | How | Watch out |
|---|---|---|
| Lazy-load charts | `const Chart = dynamic(() => import("@/components/RevenueChart"), { ssr: false, loading: () => <Skeleton/> })` for `recharts` users | static export: `ssr:false` renders nothing in HTML; give a sized skeleton to avoid layout shift |
| Font fetched at build | `frontend/src/app/layout.tsx` uses `next/font/google` (Inter): every build downloads it, so builds fail without internet. Switch to `next/font/local` with the woff2 files committed in a new fonts folder under `frontend/public` | measure CLS before/after |
| Icon imports | named imports from `lucide-react` only; never `import * as Icons` | — |
| Push `"use client"` down | keep pages as server components; mark only the interactive leaf | static export still prerenders server components to HTML |
| Split admin code | anything under `(admin)` must not be imported from `(app)` or public pages | `rg "(admin)" frontend/src/components` |
| Images | already `unoptimized` (static export); serve correctly sized WebP/AVIF from `public/`, set `width`/`height` | no runtime optimizer exists |

Dependency swaps need user approval (R-C3); propose them with measured savings:
| Current | Candidate | When |
|---|---|---|
| `recharts` (all charts) | lazy-load first; swap only if a chart is on a public page | measured > 40 KB on that route |
| `@tanstack/react-query-devtools` | remove: listed in dependencies, imported nowhere (`rg ReactQueryDevtools frontend/src` = 0) | next dependency PR |
| `date-fns`/`moment` style libs (if added) | `Intl.DateTimeFormat` | any new date dependency |

## 5. Proof gate (after)
```bash
cd frontend && NEXT_PUBLIC_API_URL=https://api.example.invalid npm run build && cd ..
python3 .claude/skills/bundle-optimizer/measure_bundles.py --compare .agent-scratch/bundles-before.json --max-growth-kb 0
cd frontend && npm test && npm run type-check && npm run lint && npm run test:e2e:no-build
```
Report the before/after table for every route that changed. A change with no measured reduction
is reverted. Android: `npm run mobile:build` must still succeed when the change touches routing or `next.config.js`.
