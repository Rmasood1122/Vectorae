#!/usr/bin/env bash
# compact-context.sh — print a compact, factual handoff of the current work so a new
# (or compacted) Claude session can resume without re-reading the repository.
# Read-only, except writing the --out file and the optional repomix pack.
set -euo pipefail

readonly EXIT_OK=0 EXIT_FAIL=1 EXIT_USAGE=2 EXIT_DEPS=3 EXIT_PRECOND=4
PROG=$(basename "$0")

usage() {
  cat <<EOF
Usage: $PROG [--base REF] [--out FILE] [--repomix] [--max-diff-lines N] [-h|--help]

Prints: branch and base, commits on the branch, diff stat, changed files, TODO/FIXME
added by the diff, rules/skills likely in play, last offline-suite result if present
(out_evals/junit.xml), and the open gaps from evals/vectorae/gap_register.csv.

  --base REF          compare against the merge-base with REF (default: origin/master)
  --out FILE          also write the summary to FILE (default: stdout only)
  --repomix           also pack the changed files with repomix into .repomix/changed.xml
                      (uses npx; repomix.config.json applies)
  --max-diff-lines N  include at most N lines of the unified diff (default: 0 = none)
  -h, --help          show this help

Exit codes: 0 ok, 1 repomix failed, 2 usage error, 3 missing dependency, 4 not a git repo / bad base
EOF
}

die() { local code=$1; shift; echo "$PROG: $*" >&2; exit "$code"; }

base="origin/master" out="" use_repomix=0 max_diff=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit "$EXIT_OK" ;;
    --base) [[ $# -ge 2 ]] || die "$EXIT_USAGE" "--base needs a value"; base=$2; shift 2 ;;
    --out) [[ $# -ge 2 ]] || die "$EXIT_USAGE" "--out needs a value"; out=$2; shift 2 ;;
    --repomix) use_repomix=1; shift ;;
    --max-diff-lines) [[ "${2:-}" =~ ^[0-9]+$ ]] || die "$EXIT_USAGE" "--max-diff-lines needs a number"; max_diff=$2; shift 2 ;;
    *) usage >&2; die "$EXIT_USAGE" "unknown argument: $1" ;;
  esac
done

for cmd in git python3; do
  command -v "$cmd" >/dev/null 2>&1 || die "$EXIT_DEPS" "missing dependency: $cmd"
done
root=$(git rev-parse --show-toplevel 2>/dev/null) || die "$EXIT_PRECOND" "not inside a git repository"
cd "$root"
mb=$(git merge-base "$base" HEAD 2>/dev/null) || die "$EXIT_PRECOND" "cannot find merge-base with $base (git fetch?)"

summary() {
  echo "# Context handoff — $(date -u +%Y-%m-%dT%H:%MZ)"
  echo
  echo "- Branch: \`$(git rev-parse --abbrev-ref HEAD)\` at \`$(git rev-parse --short HEAD)\`; base \`$base\` (merge-base \`${mb:0:12}\`)"
  echo "- Working tree: $(git status --porcelain | wc -l | tr -d ' ') uncommitted path(s)"
  echo
  echo "## Commits on this branch"
  # shellcheck disable=SC2016  # backticks are literal Markdown, not command substitution
  git log --format='- `%h` %s' "$mb"..HEAD | head -30
  echo
  echo "## Diff stat (committed + working tree vs merge-base)"
  echo '```'
  git diff --stat "$mb" | tail -25
  echo '```'
  echo
  echo "## Changed files"
  git diff --name-status "$mb" | sed 's/^/- /' | head -80
  git ls-files --others --exclude-standard | sed 's/^/- ??\t/' | head -80
  echo
  echo "## TODO / FIXME added by this diff"
  git diff "$mb" | grep -E '^\+.*\b(TODO|FIXME|XXX)\b' | grep -v '^+++' | head -20 | sed 's/^+/- /' || true
  echo
  echo "## Rules and skills likely in play"
  local files; files=$( { git diff --name-only "$mb"; git ls-files --others --exclude-standard; } | sort -u)
  local line
  while IFS= read -r line; do   # "<regex> :: <note>"
    if grep -qE "${line%% :: *}" <<<"$files"; then echo "- ${line#* :: }"; fi
  done <<'MAP'
^alembic/versions/ :: R-C5 migrations → .claude/skills/migration-helper
^app/api/ :: R-C7 routes → python3 scripts/agent/api_inventory.py --check
^app/(integrations|services|workers|agents|mcp)/ :: R-L1..R-L7 compliance (path rule .claude/rules/30-compliance.md)
^(evals/(registry|compliance_testset)\.yaml|evals/baseline\.json|\.github/workflows/|\.githooks/|\.claude/hooks/) :: R-G1 SEALED files touched: branch must be gate/ or claude/gate-
^(requirements\.txt|pyproject\.toml|frontend/package\.json)$ :: R-C3 dependency change: needs user approval
^frontend/ :: frontend: .claude/skills/accessibility-check, .claude/skills/bundle-optimizer
^(\.claude/|CLAUDE\.md|AGENTS\.md|MEMORY\.md|ERRORS\.md|API_CONTRACTS\.md) :: agent config: python3 scripts/agent/check_agent_config.py
MAP
  echo
  echo "## Last offline-suite result"
  if [[ -f out_evals/junit.xml ]]; then
    python3 - <<'PY'
import xml.etree.ElementTree as ET, os, time
r = ET.parse("out_evals/junit.xml").getroot()
s = r if r.tag == "testsuite" else r.find("testsuite")
a = {k: s.get(k) for k in ("tests", "failures", "errors", "skipped", "time")}
age = time.time() - os.path.getmtime("out_evals/junit.xml")
print(f"- out_evals/junit.xml ({age/3600:.1f} h old): {a}")
PY
  else
    echo "- none (run python3 evals/run_evals.py)"
  fi
  echo
  echo "## Open gaps (evals/vectorae/gap_register.csv)"
  python3 - <<'PY'
import csv
for r in csv.DictReader(open("evals/vectorae/gap_register.csv", encoding="utf-8")):
    if r["status"] != "closed":
        print(f"- {r['GAP-ID']} [{r['severity']}, {r['status']}] {r['title'][:90]}")
PY
  if [[ "$max_diff" -gt 0 ]]; then
    echo
    echo "## Diff (first $max_diff lines)"
    echo '```diff'
    git diff "$mb" | head -n "$max_diff"
    echo '```'
  fi
}

if [[ -n "$out" ]]; then
  mkdir -p "$(dirname "$out")"
  summary | tee "$out"
else
  summary
fi

if [[ "$use_repomix" -eq 1 ]]; then
  command -v npx >/dev/null 2>&1 || die "$EXIT_DEPS" "missing dependency: npx (for --repomix)"
  mapfile -t files < <(git diff --name-only --diff-filter=d "$mb")
  [[ ${#files[@]} -gt 0 ]] || { echo "no changed files to pack" >&2; exit "$EXIT_OK"; }
  include=$(IFS=,; echo "${files[*]}")
  npx --yes repomix@1 --config repomix.config.json --include "$include" -o .repomix/changed.xml >&2 \
    || die "$EXIT_FAIL" "repomix failed"
  echo "packed ${#files[@]} changed file(s) into .repomix/changed.xml" >&2
fi
exit "$EXIT_OK"
