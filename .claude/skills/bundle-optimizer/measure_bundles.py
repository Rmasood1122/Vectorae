#!/usr/bin/env python3
"""Per-route JavaScript cost of the Vectorae static export (frontend/out/).

For every exported page (out/**/index.html) it sums the gzip size of each
/_next/static/**.js file the HTML references (initial load only; chunks loaded
later by dynamic import are not counted). Deterministic: sorted output.

Usage:
  python3 .claude/skills/bundle-optimizer/measure_bundles.py                 # table
  python3 .claude/skills/bundle-optimizer/measure_bundles.py --json > before.json
  python3 .claude/skills/bundle-optimizer/measure_bundles.py --compare before.json
  python3 .claude/skills/bundle-optimizer/measure_bundles.py --budget-kb 250 # exit 1 over budget
Exit codes: 0 ok, 1 over budget or regression beyond --max-growth-kb, 2 no export found.
Run `cd frontend && npm run build` first (it writes out/).
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "frontend" / "out"
SCRIPT_RE = re.compile(r'<script[^>]+src="(/_next/static/[^"]+\.js)"')


def gz_kb(path: Path, cache: dict[Path, float]) -> float:
    if path not in cache:
        cache[path] = len(gzip.compress(path.read_bytes(), compresslevel=9)) / 1024
    return cache[path]


def measure(out: Path) -> dict[str, dict[str, float]]:
    cache: dict[Path, float] = {}
    routes: dict[str, dict[str, float]] = {}
    for html in sorted(out.rglob("index.html")):
        rel = html.parent.relative_to(out).as_posix()
        route = "/" if rel == "." else f"/{rel}/"
        srcs = sorted(set(SCRIPT_RE.findall(html.read_text(encoding="utf-8", errors="ignore"))))
        files = [out / s.lstrip("/") for s in srcs if (out / s.lstrip("/")).exists()]
        routes[route] = {"js_gzip_kb": round(sum(gz_kb(f, cache) for f in files), 1),
                         "scripts": len(files)}
    return routes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=OUT, help="export directory (default frontend/out)")
    ap.add_argument("--json", action="store_true", help="print JSON")
    ap.add_argument("--compare", type=Path, help="earlier --json output to diff against")
    ap.add_argument("--budget-kb", type=float, help="fail if any route exceeds this gzip KB")
    ap.add_argument("--max-growth-kb", type=float, default=5.0,
                    help="with --compare: fail if a route grows more than this (default 5)")
    args = ap.parse_args(argv)
    if not args.out.exists():
        print(f"error: {args.out} not found; run `cd frontend && npm run build`", file=sys.stderr)
        return 2
    now = measure(args.out)
    if args.json:
        print(json.dumps(now, indent=1, sort_keys=True))
        return 0
    before = json.loads(args.compare.read_text()) if args.compare else {}
    rc = 0
    print("| Route | JS gzip KB | Scripts | Δ KB |\n|---|---:|---:|---:|")
    for route, m in sorted(now.items(), key=lambda kv: -kv[1]["js_gzip_kb"]):
        delta = ""
        if route in before:
            d = m["js_gzip_kb"] - before[route]["js_gzip_kb"]
            delta = f"{d:+.1f}"
            if d > args.max_growth_kb:
                rc = 1
        if args.budget_kb is not None and m["js_gzip_kb"] > args.budget_kb:
            rc = 1
            delta += " OVER"
        print(f"| `{route}` | {m['js_gzip_kb']} | {m['scripts']} | {delta} |")
    return rc


if __name__ == "__main__":
    sys.exit(main())
