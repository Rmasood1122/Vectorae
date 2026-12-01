#!/usr/bin/env python3
"""Doc-sync gate: diff-scoped check that a change touching something
CLAUDE.md's "Where to change what" table says needs a doc update also
touches that doc (docs/features/doc-sync-gate.md has the full design).

WHAT IT IS FOR
--------------
`.claude/skills/doc-sync/SKILL.md` names the ownership map by hand; nothing
machine-checked that a PR actually honoured it for the five mechanically
detectable categories below. This is diff-scoped and cheap -- it is NOT a
substitute for `eval-gate`'s `full_suite_pass_rate` (GAP-GATE-04;
CONTRIBUTING.ai.md §4).

RULES (one per category; everything else is a no-op)
------------------------------------------------------
  routes_errors   app/api/**/*.py or app/mcp/tools/**/*.py changed
                   -> `api_inventory.py --check` and
                      `check_agent_config.py --only errors` must both pass.
                   HARD.
  rules_mirror    .claude/rules/*.md changed
                   -> `check_agent_config.py --only rules,rule-ids` must pass.
                   HARD.
  config_setting  app/config.py changed AND a line matching a Settings field
                   shape was ADDED inside the `Settings` class
                   -> `.env.example` must also be in the changed-file set.
                   HARD for .env.example; `render.yaml` absent is a printed
                   warning only (SOFT).
  sealed_branch   a CI/hook-infra sealed path changed (the subset of
                   .claude/hooks/protect_sealed.py's SEALED_FILES/SEALED_DIRS
                   this gate cares about -- see SEALED_INFRA_FILES/DIRS below)
                   -> HEAD_REF must start with a gate/ or claude/gate- prefix.
                   Skipped entirely on a push event (no PR head ref; the hook
                   itself is the enforcement for a direct push). HARD.
  migration_model  a file under alembic/versions/ changed
                   -> app/db/models.py must also be in the changed-file set.
                   HARD, narrow (does not distinguish added vs. modified).

A migration or model-file change also prints a SOFT, never-failing reminder
to check ARCHITECTURE.md §6 -- deliberately not auto-detected (false-positive
risk; docs/features/doc-sync-gate.md explains why).

Usage:
  python3 scripts/agent/check_doc_sync.py [--base origin/master]
Env:
  BASE_SHA   the diff's base commit. Set by CI from the PR event's base sha
             (or `before` on a push); if unset, this falls back to fetching
             `origin/master` and using the merge-base with HEAD, printing the
             fetched sha so staleness (GAP-GATE-01) is visible.
  HEAD_REF   the PR's head branch name (`${{ github.head_ref }}`), used only
             by the sealed_branch rule. Deliberately NOT read via
             `git rev-parse --abbrev-ref HEAD`, which returns the literal
             string "HEAD" under GitHub Actions' detached-merge-commit
             checkout (GAP-GATE-02). Unset (push event, or local/manual) =
             that rule is skipped.
Exit codes: 0 every triggered HARD rule passed, 1 one failed, 2 usage/git error.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# Mirrors .claude/hooks/protect_sealed.py's ALLOWED_BRANCH_PREFIXES. Hardcoded
# (not imported) because that hook and this gate are enforced independently --
# the hook is a PreToolUse local-dev guard, this runs in CI.
# tests/test_doc_sync_gate.py::test_branch_prefixes_match_protect_sealed keeps
# the two copies identical by comparing them directly, the same technique
# scripts/agent/check_agent_config.py's own rules-mirror check (`check_rules`)
# uses for .clauderules vs .claude/rules/*.md.
ALLOWED_BRANCH_PREFIXES = ("gate/", "claude/gate-")

# The CI/hook-infra subset of .claude/hooks/protect_sealed.py's SEALED_FILES /
# SEALED_DIRS that this gate's sealed_branch rule cares about. Deliberately
# excludes evals/registry.yaml, evals/compliance_testset.yaml,
# evals/baseline.json and the compliance-sealed test files listed inside the
# last of those -- those are a separate concern already enforced by
# protect_sealed.py itself plus R-G5/R-G7, and are not part of the "CI, hooks,
# gate, baseline" row this gate implements (docs/features/doc-sync-gate.md).
SEALED_INFRA_FILES = {".claude/settings.json", "scripts/gate/required_checks.txt"}
SEALED_INFRA_DIRS = (".github/workflows/", ".githooks/", ".claude/hooks/")

# Added-line shape of a `Settings` field: `name: type = default` (or no
# default). Confirmed against app/config.py's actual fields (e.g.
# `limit_exempt_emails: str = ""`); deliberately excludes comments and
# anything not starting with an identifier char.
SETTING_FIELD_RE = re.compile(r"^\s*[a-z_][a-z0-9_]*\s*:\s*\S")
HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


@dataclass
class StepResult:
    name: str
    triggered: bool
    ok: bool
    detail: str


def _run(cmd: list[str], cwd: Path) -> tuple[int, str]:
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return result.returncode, (result.stdout + result.stderr)


def repo_root(run=_run) -> Path:
    code, out = run(["git", "rev-parse", "--show-toplevel"], Path.cwd())
    if code != 0:
        raise RuntimeError("not inside a git repository")
    return Path(out.strip())


def merge_base(root: Path, base: str, run=_run) -> str:
    code, out = run(["git", "merge-base", "HEAD", base], root)
    out = out.strip()
    if code != 0 or not out:
        raise RuntimeError(f"no merge-base between HEAD and {base}; run `git fetch origin master`")
    return out


def resolve_base_sha(root: Path, base_ref: str, run=_run) -> str:
    """CI sets BASE_SHA from the PR/push event directly (already current --
    actions/checkout with fetch-depth 0 has it). A local/manual run with no
    BASE_SHA fetches origin/master first, rather than trusting a possibly
    stale local one (GAP-GATE-01), and prints what it fetched so staleness is
    visible either way.
    """
    env_base = os.environ.get("BASE_SHA")
    if env_base:
        return env_base
    if base_ref == "origin/master":
        run(["git", "fetch", "origin", "master"], root)
    sha = merge_base(root, base_ref, run=run)
    print(f"check_doc_sync: no BASE_SHA set; using merge-base {sha[:7]} with {base_ref}")
    return sha


def changed_files(root: Path, base_sha: str, run=_run) -> list[str]:
    code, out = run(["git", "diff", "--name-only", "--diff-filter=ACMR", base_sha, "HEAD"], root)
    if code != 0:
        raise RuntimeError(f"git diff failed: {out.strip()}")
    return sorted(set(out.split()))


# --------------------------------------------------------------- config_setting

def added_lines_with_numbers(diff_text: str) -> list[tuple[int, str]]:
    """[(new-file line number, text without the leading '+')] for every added
    line in a unified diff already scoped to one file.
    """
    out: list[tuple[int, str]] = []
    new_lineno: int | None = None
    for line in diff_text.splitlines():
        m = HUNK_HEADER_RE.match(line)
        if m:
            new_lineno = int(m.group(1))
            continue
        if new_lineno is None or line.startswith(("+++", "---")):
            continue
        if line.startswith("+"):
            out.append((new_lineno, line[1:]))
            new_lineno += 1
        elif not line.startswith("-"):
            new_lineno += 1
    return out


def settings_class_range(config_text: str) -> tuple[int, int] | None:
    tree = ast.parse(config_text)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "Settings":
            return node.lineno, node.end_lineno
    return None


def new_setting_fields(diff_text: str, config_text: str) -> list[str]:
    """Added lines that look like a new `Settings` field, inside the class's
    own line range in the NEW file (so an edit to some other class in the
    same file never trips this).
    """
    rng = settings_class_range(config_text)
    if rng is None:
        return []
    lo, hi = rng
    return [text.strip() for lineno, text in added_lines_with_numbers(diff_text)
            if lo <= lineno <= hi and SETTING_FIELD_RE.match(text)]


def rule_config_setting(root: Path, base_sha: str, changed: list[str], run=_run) -> StepResult:
    name = "config_setting"
    if "app/config.py" not in changed:
        return StepResult(name, False, True, "app/config.py untouched")
    code, diff_text = run(["git", "diff", "-U0", base_sha, "HEAD", "--", "app/config.py"], root)
    if code != 0:
        return StepResult(name, True, False, f"git diff failed: {diff_text.strip()}")
    config_text = (root / "app" / "config.py").read_text(encoding="utf-8")
    fields = new_setting_fields(diff_text, config_text)
    if not fields:
        return StepResult(name, True, True, "app/config.py changed; no new Settings field added")
    ok = ".env.example" in changed
    lines = [f"new Settings field(s): {', '.join(fields)}"]
    if not ok:
        lines.append("BLOCK: .env.example was not updated (names only; CLAUDE.md "
                      "'Where to change what' row 'Settings / env var')")
    if "render.yaml" not in changed:
        lines.append("WARN (soft, does not fail): render.yaml not touched -- confirm this "
                      "setting needs no env var there")
    return StepResult(name, True, ok, "\n".join(lines))


# ----------------------------------------------------------------- other rules

def rule_routes_errors(root: Path, changed: list[str], run=_run) -> StepResult:
    name = "routes_errors"
    touched = [p for p in changed
               if p.endswith(".py") and (p.startswith("app/api/") or p.startswith("app/mcp/tools/"))]
    if not touched:
        return StepResult(name, False, True, "app/api/** and app/mcp/tools/** untouched")
    code1, out1 = run([sys.executable, "scripts/agent/api_inventory.py", "--check"], root)
    code2, out2 = run([sys.executable, "scripts/agent/check_agent_config.py", "--only", "errors"], root)
    detail = (f"touched: {', '.join(touched)}\n"
              f"api_inventory --check (exit {code1}): {out1.strip()}\n"
              f"check_agent_config --only errors (exit {code2}): {out2.strip()}")
    return StepResult(name, True, code1 == 0 and code2 == 0, detail)


def rule_rules_mirror(root: Path, changed: list[str], run=_run) -> StepResult:
    name = "rules_mirror"
    touched = [p for p in changed if p.startswith(".claude/rules/") and p.endswith(".md")]
    if not touched:
        return StepResult(name, False, True, ".claude/rules/*.md untouched")
    code, out = run([sys.executable, "scripts/agent/check_agent_config.py",
                     "--only", "rules,rule-ids"], root)
    return StepResult(name, True, code == 0, f"touched: {', '.join(touched)}\n{out.strip()}")


def rule_sealed_branch(changed: list[str], head_ref: str | None) -> StepResult:
    name = "sealed_branch"

    def sealed(p: str) -> bool:
        return p in SEALED_INFRA_FILES or p.startswith(SEALED_INFRA_DIRS)

    touched = [p for p in changed if sealed(p)]
    if head_ref is None:
        reason = "no HEAD_REF (push event, or local run with no PR head ref)"
        if touched:
            reason += f"; sealed file(s) touched ({', '.join(touched)}) -- protect_sealed.py covers a direct push"
        return StepResult(name, False, True, reason)
    if not touched:
        return StepResult(name, False, True, "no sealed CI/hook-infra path touched")
    ok = head_ref.startswith(ALLOWED_BRANCH_PREFIXES)
    detail = f"sealed file(s): {', '.join(touched)}; HEAD_REF={head_ref!r}"
    if not ok:
        detail += f" -- must start with one of {ALLOWED_BRANCH_PREFIXES}"
    return StepResult(name, True, ok, detail)


def rule_migration_model(changed: list[str]) -> StepResult:
    name = "migration_model"
    touched = [p for p in changed if p.startswith("alembic/versions/") and p.endswith(".py")]
    if not touched:
        return StepResult(name, False, True, "alembic/versions/ untouched")
    ok = "app/db/models.py" in changed
    detail = f"migration file(s): {', '.join(touched)}"
    if not ok:
        detail += "; BLOCK: app/db/models.py not in the same diff (R-C6/CLAUDE.md 'Where to change what')"
    return StepResult(name, True, ok, detail)


def soft_architecture_reminder(changed: list[str]) -> str | None:
    touched = [p for p in changed if p.startswith("alembic/versions/") or p == "app/db/models.py"]
    if not touched:
        return None
    return ("REMINDER (soft, never fails): a migration or model file changed "
            f"({', '.join(touched)}). Confirm ARCHITECTURE.md §6 (data model) still describes "
            "it -- this gate cannot judge that safely and deliberately does not try "
            "(docs/features/doc-sync-gate.md).")


def run_rules(root: Path, changed: list[str], base_sha: str, head_ref: str | None,
              run=_run) -> list[StepResult]:
    """Orchestrator: one call per category. `run` is the injected subprocess
    wrapper (default `_run`, a real `subprocess.run`); tests pass a fake to
    prove a rule either does or does not shell out.
    """
    return [
        rule_routes_errors(root, changed, run=run),
        rule_rules_mirror(root, changed, run=run),
        rule_config_setting(root, base_sha, changed, run=run),
        rule_sealed_branch(changed, head_ref),
        rule_migration_model(changed),
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="check_doc_sync", description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", default="origin/master")
    args = ap.parse_args(argv)

    try:
        root = repo_root()
        base_sha = resolve_base_sha(root, args.base)
        changed = changed_files(root, base_sha)
    except RuntimeError as exc:
        print(f"check_doc_sync: ERROR: {exc}", file=sys.stderr)
        return 2

    head_ref = os.environ.get("HEAD_REF") or None
    results = run_rules(root, changed, base_sha, head_ref)

    print(f"check_doc_sync: diff base {base_sha[:7]}")
    failed = False
    for r in results:
        status = "SKIP" if not r.triggered else ("PASS" if r.ok else "FAIL")
        print(f"  [{status}] {r.name}")
        for line in (r.detail or "").splitlines():
            print(f"         {line}")
        if r.triggered and not r.ok:
            failed = True

    reminder = soft_architecture_reminder(changed)
    if reminder:
        print(reminder)

    if failed:
        print("check_doc_sync: FAILED. A diff-scoped doc update is missing; see the FAIL rule(s) above.")
        return 1
    print("check_doc_sync: PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
