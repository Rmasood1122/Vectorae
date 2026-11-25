#!/usr/bin/env python3
"""Mechanical consistency checks for the agent configuration of this repository.

Every check is offline and deterministic. Run by tests/test_agent_config.py,
so a drifted CLAUDE.md, rule mirror, skill, command or error registry fails the
offline suite instead of silently misleading the next agent.

Checks
  rules     .clauderules == the "- R-" lines of .claude/rules/*.md, in file order
  rule-ids  every R-xx id cited anywhere in agent docs exists
  errors    every snake_case "error" code and ComplianceError code in app/ is in
            ERRORS.md; every error-like code API_CONTRACTS.md names is in ERRORS.md
  skills    .claude/skills/*/SKILL.md: frontmatter name == dir, lowercase-hyphen,
            description says when to use it, <= 150 lines
  commands  .claude/commands/*.sh: executable, shebang, strict mode, --help,
            paired with a .md slash command that has a description
  agents    .claude/agents/*.md frontmatter (name == file, description, tools)
            and every agent is listed in AGENTS.md
  paths     backticked repo paths in agent docs exist
  golden    tests/ai-golden-cases/manifest.json ids unique, fixtures exist,
            MANIFEST.md lists the same ids
  status    STATUS.md lists every gap in evals/vectorae/gap_register.csv with its register status
  glossary  no term defined twice in GLOSSARY.md
  ignore    no agent config file is git-ignored
  budgets   line budgets per file

Usage:
  python3 scripts/agent/check_agent_config.py              # run all checks
  python3 scripts/agent/check_agent_config.py --only rules,errors
  python3 scripts/agent/check_agent_config.py --write-rules  # regenerate .clauderules
Exit codes: 0 all pass, 1 a check failed, 2 usage error.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULES_DIR = ROOT / ".claude" / "rules"
CLAUDERULES = ROOT / ".clauderules"
CLAUDERULES_HEADER = (
    "# .clauderules — generated mirror of .claude/rules/*.md. Do not edit here.\n"
    "# Claude Code loads .claude/rules/ itself; this file exists for tools and humans\n"
    "# that look for a single list. Regenerate: python3 scripts/agent/check_agent_config.py --write-rules\n"
)
AGENT_DOCS = ["CLAUDE.md", "AGENTS.md", "MEMORY.md", "CONTRIBUTING.ai.md", "STATUS.md",
              "ARCHITECTURE.md", "API_CONTRACTS.md", "ERRORS.md", "GLOSSARY.md",
              "tests/ai-golden-cases/MANIFEST.md", ".claude/prompts/refactor-template.md",
              ".claude/prompts/bug-report-template.md"]
BUDGETS = {"CLAUDE.md": 250, ".clauderules": 120, "AGENTS.md": 200, "MEMORY.md": 150,
           "ARCHITECTURE.md": 400, "API_CONTRACTS.md": 500, "CONTRIBUTING.ai.md": 200,
           "GLOSSARY.md": 200, "ERRORS.md": 200, "STATUS.md": 200,
           "tests/ai-golden-cases/MANIFEST.md": 200, ".claude/prompts/refactor-template.md": 200,
           ".claude/prompts/bug-report-template.md": 200}
SKILL_BUDGET = 150
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
CODE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
ERROR_SUFFIXES = ("_exceeded", "_reached", "_error", "_denied", "_scope", "_required",
                  "_conflict", "_disabled", "_failed", "_open")
PATH_RE = re.compile(r"`([A-Za-z0-9_.\-/]+(?:\.(?:md|py|sh|yml|yaml|json|txt|toml|ts|tsx|csv|mjs|cfg|ini)|/))`")
# Paths that are legitimately absent, each with its reason.
ABSENT_OK = {
    "evals/candidate.json": "written by evals/run_evals.py (gitignored)",
    ".claude/settings.local.json": "per-user, gitignored",
    "docs/program/memory-archive.md": "created by the first MEMORY.md prune",
    "app/api/campaigns.py": "cited in ARCHITECTURE.md as deleted (stale-doc warning)",
    "app/services/pipeline_service.py": "cited in ARCHITECTURE.md as deleted (stale-doc warning)",
    ".github/workflows/claude-ai-review.yml": "ships in its own gate PR (R-G1)",
}
RULE_ID_RE = re.compile(r"\bR-[SGCL][0-9]+\b")


def frontmatter(text: str) -> dict[str, str]:
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 4)
    if end < 0:
        return {}
    out: dict[str, str] = {}
    for line in text[4:end].splitlines():
        m = re.match(r"^([A-Za-z_-]+):\s*(.*)$", line)
        if m:
            out[m.group(1)] = m.group(2).strip().strip('"')
    return out


def rule_lines() -> list[str]:
    lines: list[str] = []
    for f in sorted(RULES_DIR.glob("*.md")):
        lines += [ln for ln in f.read_text(encoding="utf-8").splitlines() if ln.startswith("- R-")]
    return lines


def render_clauderules() -> str:
    return CLAUDERULES_HEADER + "\n" + "\n".join(rule_lines()) + "\n"


def check_rules() -> list[str]:
    if not CLAUDERULES.exists():
        return [".clauderules missing; run --write-rules"]
    if CLAUDERULES.read_text(encoding="utf-8") != render_clauderules():
        return [".clauderules differs from .claude/rules/*.md; run --write-rules"]
    ids = [ln.split()[1] for ln in rule_lines()]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    return [f"duplicate rule id {d}" for d in dupes]


def check_rule_ids() -> list[str]:
    known = {ln.split()[1] for ln in rule_lines()}
    errs = []
    files = [ROOT / d for d in AGENT_DOCS] + list((ROOT / ".claude").rglob("*.md"))
    for f in files:
        if f.exists():
            for rid in sorted(set(RULE_ID_RE.findall(f.read_text(encoding="utf-8")))):
                if rid not in known:
                    errs.append(f"{f.relative_to(ROOT)} cites unknown rule {rid}")
    return errs


def app_error_codes() -> set[str]:
    codes: set[str] = set()
    for f in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                for k, v in zip(node.keys, node.values):
                    if (isinstance(k, ast.Constant) and k.value == "error"
                            and isinstance(v, ast.Constant) and isinstance(v.value, str)
                            and CODE_RE.match(v.value)):
                        codes.add(v.value)
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "ComplianceError":
                kw = {k.arg: k.value for k in node.keywords}
                v = kw.get("compliance_code") or kw.get("rule")
                if v is None:
                    codes.add("unspecified")
                elif isinstance(v, ast.Constant):
                    codes.add(v.value)
    return codes


def check_errors() -> list[str]:
    errors_md = (ROOT / "ERRORS.md").read_text(encoding="utf-8")
    registered = set(re.findall(r"^\| `([A-Za-z0-9_]+)` \|", errors_md, re.M))
    errs = [f"app raises error code `{c}` not registered in ERRORS.md"
            for c in sorted(app_error_codes() - registered)]
    contracts = (ROOT / "API_CONTRACTS.md").read_text(encoding="utf-8")
    for code in sorted(set(re.findall(r"`([a-z][a-z0-9_]+)`", contracts))):
        if code.endswith(ERROR_SUFFIXES) and code not in registered:
            errs.append(f"API_CONTRACTS.md names `{code}` but ERRORS.md does not register it")
    return errs


def check_skills() -> list[str]:
    errs = []
    for skill in sorted((ROOT / ".claude" / "skills").glob("*/SKILL.md")):
        d = skill.parent.name
        text = skill.read_text(encoding="utf-8")
        fm = frontmatter(text)
        if fm.get("name") != d:
            errs.append(f"{d}: frontmatter name {fm.get('name')!r} != directory")
        if not NAME_RE.match(d):
            errs.append(f"{d}: directory is not lowercase-hyphen")
        desc = fm.get("description", "")
        if len(desc) < 60 or not re.search(r"\b(use|when|before|after)\b", desc, re.I):
            errs.append(f"{d}: description must say what it does AND when to use it")
        if len(desc) > 1024:
            errs.append(f"{d}: description over 1024 chars")
        n = len(text.splitlines())
        if n > SKILL_BUDGET:
            errs.append(f"{d}: SKILL.md {n} lines > {SKILL_BUDGET}")
    return errs


def check_commands() -> list[str]:
    errs = []
    cdir = ROOT / ".claude" / "commands"
    for sh in sorted(cdir.glob("*.sh")):
        text = sh.read_text(encoding="utf-8")
        if not os.access(sh, os.X_OK):
            errs.append(f"{sh.name}: not executable")
        if not text.startswith("#!/usr/bin/env bash\n"):
            errs.append(f"{sh.name}: missing #!/usr/bin/env bash")
        if "set -euo pipefail" not in text:
            errs.append(f"{sh.name}: missing set -euo pipefail")
        if "--help" not in text:
            errs.append(f"{sh.name}: no --help")
        md = sh.with_suffix(".md")
        if not md.exists():
            errs.append(f"{sh.name}: no {md.name} slash-command wrapper")
        elif not frontmatter(md.read_text(encoding="utf-8")).get("description"):
            errs.append(f"{md.name}: no description frontmatter")
    return errs


def check_agents() -> list[str]:
    errs = []
    agents_md = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    for f in sorted((ROOT / ".claude" / "agents").glob("*.md")):
        fm = frontmatter(f.read_text(encoding="utf-8"))
        for key in ("name", "description", "tools"):
            if not fm.get(key):
                errs.append(f"agents/{f.name}: frontmatter {key} missing")
        if fm.get("name") != f.stem:
            errs.append(f"agents/{f.name}: name != file stem")
        if f"`{f.stem}`" not in agents_md:
            errs.append(f"AGENTS.md does not list agent `{f.stem}`")
    return errs


def check_paths() -> list[str]:
    errs = []
    files = [ROOT / d for d in AGENT_DOCS] + sorted((ROOT / ".claude").rglob("*.md"))
    for f in files:
        if not f.exists():
            errs.append(f"missing agent doc {f.relative_to(ROOT)}")
            continue
        for p in sorted(set(PATH_RE.findall(f.read_text(encoding="utf-8")))):
            # Checked: repo paths with a directory part. Skipped: URL paths ("/site/x"),
            # bare file names ("safe_merge.sh"), branch prefixes ("gate/"), scratch.
            if (p.startswith(("/", "http", "~", ".agent-scratch")) or p in ABSENT_OK
                    or "/" not in p.rstrip("/")):
                continue
            # Resolve against the repo root, the doc's own folder, and frontend/.
            bases = (ROOT, f.parent, ROOT / "frontend")
            if not any((b / p).exists() for b in bases):
                errs.append(f"{f.relative_to(ROOT)} references missing path `{p}`")
    return errs


def check_golden() -> list[str]:
    errs = []
    mf = ROOT / "tests" / "ai-golden-cases" / "manifest.json"
    md = ROOT / "tests" / "ai-golden-cases" / "MANIFEST.md"
    data = json.loads(mf.read_text(encoding="utf-8"))
    ids = [c["id"] for c in data["cases"]]
    if len(ids) != len(set(ids)):
        errs.append("manifest.json has duplicate case ids")
    for c in data["cases"]:
        if not (ROOT / c["fixture"]).exists():
            errs.append(f"golden {c['id']}: fixture {c['fixture']} missing")
    listed = set(re.findall(r"^\| (T\d{2}) \|", md.read_text(encoding="utf-8"), re.M))
    if listed != set(ids):
        errs.append(f"MANIFEST.md ids differ from manifest.json: {sorted(listed ^ set(ids))}")
    on_disk = {p.name.split("_")[0] for p in (ROOT / "evals/ai/golden").glob("T*.yaml")}
    if on_disk != set(ids):
        errs.append(f"manifest.json ids differ from evals/ai/golden: {sorted(on_disk ^ set(ids))}")
    return errs


def check_status() -> list[str]:
    import csv  # noqa: PLC0415
    status = (ROOT / "STATUS.md").read_text(encoding="utf-8")
    listed = set(re.findall(r"^\| (GAP-[A-Z0-9]+-[0-9]+) \|", status, re.M))
    with (ROOT / "evals/vectorae/gap_register.csv").open(encoding="utf-8") as fh:
        reg = {row["GAP-ID"]: row["status"] for row in csv.DictReader(fh)}
    errs = [f"STATUS.md is missing gap {g}" for g in sorted(set(reg) - listed)]
    errs += [f"STATUS.md lists {g}, not in gap_register.csv" for g in sorted(listed - set(reg))]
    for g, st in reg.items():
        if g in listed and not re.search(rf"^\| {re.escape(g)} \|[^|]*\| {re.escape(st)} \|", status, re.M):
            errs.append(f"STATUS.md register status for {g} differs from gap_register.csv ({st})")
    return errs


def check_glossary() -> list[str]:
    terms = re.findall(r"^\| ([^|`][^|]*?) \|", (ROOT / "GLOSSARY.md").read_text(encoding="utf-8"), re.M)
    terms = [t for t in terms if t not in ("Term",) and not set(t) <= {"-"}]
    return [f"GLOSSARY term defined twice: {t}" for t in sorted({t for t in terms if terms.count(t) > 1})]


def check_ignore() -> list[str]:
    targets = AGENT_DOCS + [".clauderules", "repomix.config.json",
                            "tests/ai-golden-cases/manifest.json"]
    # Bytecode caches (created when tests import .claude/hooks/*.py) are meant to be ignored.
    targets += [str(p.relative_to(ROOT)) for p in (ROOT / ".claude").rglob("*")
                if p.is_file() and "__pycache__" not in p.parts]
    proc = subprocess.run(["git", "check-ignore", "--no-index", *targets], cwd=ROOT,
                          capture_output=True, text=True, check=False)
    return [f"git-ignored agent file: {p}" for p in proc.stdout.split()]


def check_budgets() -> list[str]:
    errs = []
    for rel, limit in BUDGETS.items():
        f = ROOT / rel
        if f.exists() and (n := len(f.read_text(encoding="utf-8").splitlines())) > limit:
            errs.append(f"{rel}: {n} lines > budget {limit}")
    return errs


def check_memory_ids() -> list[str]:
    """Every MEMORY.md entry id appears exactly once.

    The file's own header makes the id the citation handle ("keep the ID so
    citations still resolve"), and two branches cut before each other merged
    can both claim the same next number -- master carried M-70, M-71 and M-72
    twice, because git merged entries that sit in different regions of the
    file without a conflict. Nothing noticed, and #302/#303's own entries
    cite "M-70's change", which then resolved to two different facts (M-84).
    """
    import collections  # noqa: PLC0415

    text = (ROOT / "MEMORY.md").read_text(encoding="utf-8")
    ids = re.findall(r"^- (M-\d+) ", text, re.M)
    counts = collections.Counter(ids)
    return [f"MEMORY.md id {name} appears {n} times (ids are citation handles; "
            f"renumber the later entry and note the renumber)"
            for name, n in sorted(counts.items(), key=lambda kv: int(kv[0][2:])) if n > 1]


CHECKS = {"rules": check_rules, "rule-ids": check_rule_ids, "errors": check_errors,
          "memory-ids": check_memory_ids,
          "skills": check_skills, "commands": check_commands, "agents": check_agents,
          "paths": check_paths, "golden": check_golden, "status": check_status, "glossary": check_glossary,
          "ignore": check_ignore, "budgets": check_budgets}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", help="comma-separated subset of: " + ",".join(CHECKS))
    ap.add_argument("--write-rules", action="store_true", help="regenerate .clauderules")
    args = ap.parse_args(argv)
    if args.write_rules:
        CLAUDERULES.write_text(render_clauderules(), encoding="utf-8")
        print(f"wrote .clauderules ({len(rule_lines())} rules)")
        return 0
    names = args.only.split(",") if args.only else list(CHECKS)
    unknown = [n for n in names if n not in CHECKS]
    if unknown:
        print(f"unknown check(s): {unknown}", file=sys.stderr)
        return 2
    failed = 0
    for name in names:
        errs = CHECKS[name]()
        print(f"{'FAIL' if errs else 'ok  '} {name}" + "".join(f"\n     - {e}" for e in errs))
        failed += bool(errs)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
