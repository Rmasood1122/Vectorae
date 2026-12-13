#!/usr/bin/env python3
"""Report what a repository's GitHub Actions runs actually cost, by workflow,
branch and event, over the last N days.

Answers the three questions that decide where the saving is:
  * which workflow is spending the minutes (jobs, not runs - a 6-job workflow
    bills six times);
  * which branches are pushing repeatedly;
  * whether the account's budget is already spent (the signature is a run whose
    jobs record no steps and no runner).

Reads only. Needs `gh` authenticated for the repository.

    python3 ci_spend.py --repo owner/name --days 7
    python3 ci_spend.py --repo owner/name --days 7 --jobs   # also bill per job

Minute multipliers are GitHub's published per-OS rates for standard hosted
runners; they are a billing policy and can change, so --jobs prints the OS it
counted and you should check the current rates on GitHub's billing docs before
quoting a dollar figure. Private repositories are billed; public ones are not.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import subprocess
import sys
from datetime import datetime, timedelta, timezone

# Per-minute multipliers for GitHub-hosted standard runners. Verify against
# GitHub's billing documentation before quoting money - these are policy.
MULTIPLIER = {"ubuntu": 1, "linux": 1, "windows": 2, "macos": 10}


def gh(path: str) -> object:
    out = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit(f"gh api {path} failed:\n{out.stderr.strip()}")
    return json.loads(out.stdout)


def multiplier_for(labels: list[str]) -> int:
    for label in labels:
        for key, mult in MULTIPLIER.items():
            if key in label.lower():
                return mult
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True, help="owner/name")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--pages", type=int, default=3, help="100 runs per page")
    ap.add_argument("--jobs", action="store_true",
                    help="also fetch each run's jobs and bill per job (slower, many API calls)")
    args = ap.parse_args()

    since = datetime.now(timezone.utc) - timedelta(days=args.days)
    runs = []
    for page in range(1, args.pages + 1):
        batch = gh(f"repos/{args.repo}/actions/runs?per_page=100&page={page}")
        got = batch.get("workflow_runs", [])
        if not got:
            break
        runs.extend(got)
    fresh = [r for r in runs
             if datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) >= since]
    if not fresh:
        print(f"No runs in the last {args.days} days (read {len(runs)}).")
        return 0

    print(f"{args.repo}: {len(fresh)} runs in the last {args.days} days "
          f"(of {len(runs)} read)")
    # Every run read fell inside the window AND the page cap was reached, so
    # older runs in the window were never fetched: the counts below are a floor.
    if len(fresh) == len(runs) == args.pages * 100:
        print(f"  NOTE: hit the {args.pages}-page cap with every run still inside "
              f"the window. These counts are a FLOOR - raise --pages for the real "
              f"total, or cut --days.")
    print()

    by_wf = collections.Counter((r["name"], r["event"]) for r in fresh)
    print(f"{'workflow':<34} {'event':<14} runs")
    print("-" * 56)
    for (name, event), n in by_wf.most_common():
        print(f"{name[:33]:<34} {event:<14} {n:>4}")

    pr_runs = [r for r in fresh if r["event"] == "pull_request"]
    if pr_runs:
        by_branch = collections.Counter(r["head_branch"] for r in pr_runs)
        print(f"\nPull-request runs per branch (top 10 of {len(by_branch)} branches)")
        print("-" * 56)
        for branch, n in by_branch.most_common(10):
            print(f"{n:>4}  {branch}")
        worst, count = by_branch.most_common(1)[0]
        if count >= 4:
            print(f"\n  '{worst}' pushed {count} times. Each push pays every "
                  f"PR-triggered workflow again.")

    # The exhausted-budget signature: jobs that record no steps and no runner.
    suspect = [r for r in fresh if r["conclusion"] == "failure"][:5]
    starved = []
    for r in suspect:
        jobs = gh(f"repos/{args.repo}/actions/runs/{r['id']}/jobs").get("jobs", [])
        if jobs and all(not j.get("steps") and not j.get("runner_id") for j in jobs):
            starved.append(r)
    if starved:
        print("\n*** No runner was dispatched for these runs. The account's Actions "
              "budget is probably spent; re-running cannot help. Check Settings -> "
              "Billing -> Budgets. ***")
        for r in starved:
            print(f"    run {r['id']}  {r['name']}  {r['created_at']}")

    if args.jobs:
        print(f"\nBilled job-minutes, rounded up per job (sampling {len(fresh)} runs)")
        print("-" * 56)
        minutes: collections.Counter = collections.Counter()
        oses: dict[str, set[str]] = collections.defaultdict(set)
        for r in fresh:
            for j in gh(f"repos/{args.repo}/actions/runs/{r['id']}/jobs").get("jobs", []):
                if not j.get("started_at") or not j.get("completed_at"):
                    continue
                start = datetime.fromisoformat(j["started_at"].replace("Z", "+00:00"))
                end = datetime.fromisoformat(j["completed_at"].replace("Z", "+00:00"))
                mins = max(1, math.ceil((end - start).total_seconds() / 60))
                labels = j.get("labels") or []
                minutes[r["name"]] += mins * multiplier_for(labels)
                oses[r["name"]].update(labels)
        for name, mins in minutes.most_common():
            print(f"{name[:33]:<34} {mins:>6}  ({', '.join(sorted(oses[name])) or 'unlabelled'})")
        print(f"{'TOTAL':<34} {sum(minutes.values()):>6}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
