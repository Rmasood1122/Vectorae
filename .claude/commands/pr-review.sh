#!/usr/bin/env bash
# pr-review.sh — mechanical pre-review of a diff against Vectorae's rules.
# Reports facts a human or the reviewer agent must not have to re-derive. Read-only.
set -euo pipefail

readonly EXIT_OK=0 EXIT_FAIL=1 EXIT_USAGE=2 EXIT_DEPS=3 EXIT_PRECOND=4
PROG=$(basename "$0")

usage() {
  cat <<EOF
Usage: $PROG [--base REF | --pr NUMBER] [--strict] [-h|--help]

  --base REF   review HEAD (plus working tree) against the merge-base with REF (default: origin/master)
  --pr NUMBER  review a GitHub PR: fetches its head into a temporary ref (needs gh), never checks it out
  --strict     exit 1 on warnings too, not only blockers
  -h, --help   show this help

Checks: diff size (R-C2), sealed files vs branch name (R-G1), tests changed without app
changes or alongside them (M-62), dependency files (R-C3), new migrations and Alembic heads
(R-C5), API inventory freshness (R-C7), new db.get( calls (R-C4 / M-60), new routes without a
user dependency, secrets in added lines, and agent-config consistency.
Local mode sees untracked files only once staged or intent-added (git add -N <file>).
This is not the review: the reviewer agent still reads every changed file.
Exit codes: 0 no blockers, 1 blockers found (or warnings with --strict), 2 usage error,
            3 missing dependency, 4 not a git repo / bad ref
EOF
}

die() { local code=$1; shift; echo "$PROG: $*" >&2; exit "$code"; }

base="origin/master" pr="" strict=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit "$EXIT_OK" ;;
    --base) [[ $# -ge 2 ]] || die "$EXIT_USAGE" "--base needs a value"; base=$2; shift 2 ;;
    --pr) [[ "${2:-}" =~ ^[0-9]+$ ]] || die "$EXIT_USAGE" "--pr needs a number"; pr=$2; shift 2 ;;
    --strict) strict=1; shift ;;
    *) usage >&2; die "$EXIT_USAGE" "unknown argument: $1" ;;
  esac
done

for cmd in git python3; do
  command -v "$cmd" >/dev/null 2>&1 || die "$EXIT_DEPS" "missing dependency: $cmd"
done
root=$(git rev-parse --show-toplevel 2>/dev/null) || die "$EXIT_PRECOND" "not inside a git repository"
cd "$root"

head_ref="HEAD" branch=$(git rev-parse --abbrev-ref HEAD)
if [[ -n "$pr" ]]; then
  command -v gh >/dev/null 2>&1 || die "$EXIT_DEPS" "missing dependency: gh (for --pr)"
  branch=$(gh api "repos/{owner}/{repo}/pulls/$pr" --jq .head.ref) || die "$EXIT_PRECOND" "cannot read PR #$pr"
  git fetch --quiet origin "pull/$pr/head:refs/pr-review/$pr" || die "$EXIT_PRECOND" "cannot fetch PR #$pr"
  head_ref="refs/pr-review/$pr"
fi
mb=$(git merge-base "$base" "$head_ref" 2>/dev/null) || die "$EXIT_PRECOND" "cannot find merge-base with $base"
diff_target=("$mb" "$head_ref"); [[ -z "$pr" ]] && diff_target=("$mb")   # local: include working tree

blockers=() warnings=() facts=()
block() { blockers+=("$1"); }
warn() { warnings+=("$1"); }

mapfile -t files < <(git diff --name-only "${diff_target[@]}")

# R-C2 size, excluding generated files, lockfiles and fixtures
size=$(git diff --numstat "${diff_target[@]}" -- . \
  ':(exclude)docs/api/ROUTES.generated.md' ':(exclude)API_CONTRACTS.md' ':(exclude)requirements.lock' \
  ':(exclude)frontend/package-lock.json' ':(exclude)evals/fixtures/*' ':(exclude)evals/vectorae/baseline/*' \
  | awk '$1 != "-" {s += $1 + $2} END {print s + 0}')
facts+=("changed files: ${#files[@]}; changed lines (excl. generated/lock/fixtures): $size")
if (( size > 800 )); then block "R-C2: $size changed lines > 800; split the PR"
elif (( size > 400 )); then warn "R-C2: $size changed lines > 400; PR needs a 'Why one PR' paragraph"; fi

# R-G1 sealed files vs branch
sealed_re='^(evals/registry\.yaml|evals/compliance_testset\.yaml|evals/baseline\.json|\.github/workflows/|\.githooks/|\.claude/hooks/|\.claude/settings\.json$|scripts/gate/required_checks\.txt$)'
mapfile -t sealed_tests < <(python3 -c 'import yaml;print("\n".join(yaml.safe_load(open("evals/compliance_testset.yaml"))["files"]))')
touched_sealed=()
for f in "${files[@]}"; do
  if [[ "$f" =~ $sealed_re ]] || printf '%s\n' "${sealed_tests[@]}" | grep -qxF "$f"; then touched_sealed+=("$f"); fi
done
if (( ${#touched_sealed[@]} )); then
  if [[ "$branch" =~ ^(gate/|claude/gate-) ]]; then
    warn "R-G1: sealed files on gate branch '$branch' (needs written justification): ${touched_sealed[*]}"
    non_sealed=$(( ${#files[@]} - ${#touched_sealed[@]} ))
    (( non_sealed > 0 )) && warn "R-G1: gate PR also changes $non_sealed non-sealed file(s); a gate PR should change only the gate"
  else
    block "R-G1: sealed files changed on non-gate branch '$branch': ${touched_sealed[*]}"
  fi
fi

# M-62 / R-G2 tests vs app
app_changed=$(printf '%s\n' "${files[@]}" | grep -cE '^app/' || true)
tests_changed=$(printf '%s\n' "${files[@]}" | grep -cE '^tests/' || true)
facts+=("app files: $app_changed; test files: $tests_changed")
(( app_changed > 0 && tests_changed == 0 )) && warn "R-G4: app/ changed with no test changes; show which existing tests cover it"
if (( tests_changed > 0 )); then
  removed_asserts=$(git diff "${diff_target[@]}" -- tests | grep -cE '^-\s*assert ' || true)
  added_skips=$(git diff "${diff_target[@]}" -- tests | grep -cE '^\+.*(pytest\.mark\.(skip|xfail)|pytest\.skip\()' || true)
  (( removed_asserts > 0 )) && warn "R-G2/M-62: $removed_asserts assert line(s) removed in tests; PR must name the requirement that changed"
  (( added_skips > 0 )) && block "R-G2: $added_skips skip/xfail added in tests"
fi

# R-C3 dependencies
for dep in requirements.txt pyproject.toml frontend/package.json requirements.lock frontend/package-lock.json; do
  printf '%s\n' "${files[@]}" | grep -qxF "$dep" && warn "R-C3: $dep changed; needs user approval and matching pins (M-20)"
done

# R-C5 migrations
new_migs=$(git diff --name-only --diff-filter=A "${diff_target[@]}" -- alembic/versions | grep -c '\.py$' || true)
if (( new_migs > 0 )); then
  facts+=("new migrations: $new_migs")
  if command -v alembic >/dev/null 2>&1 && [[ -z "$pr" ]]; then
    heads=$(alembic heads 2>/dev/null | grep -c '(head)' || true)
    (( heads == 1 )) || block "R-C5: alembic reports $heads heads (want 1)"
  else
    warn "R-C5: new migration(s); run 'alembic heads' on the PR head (want exactly one)"
  fi
fi
git diff --name-only --diff-filter=M "${diff_target[@]}" -- alembic/versions | grep -q . \
  && block "R-C5: an existing migration file was modified"

# R-C7 routes and inventory (local checkout only: imports the app)
if printf '%s\n' "${files[@]}" | grep -qE '^app/(api|main\.py|mcp/)'; then
  if [[ -z "$pr" ]]; then
    python3 scripts/agent/api_inventory.py --check >/dev/null 2>&1 \
      || block "R-C7: API inventory stale; run python3 scripts/agent/api_inventory.py"
  else
    warn "R-C7: routes may have changed; run api_inventory.py --check on the PR head"
  fi
fi

# R-C4 / M-60 new direct lookups
db_get=$(git diff "${diff_target[@]}" -- app | grep -cE '^\+.*\bdb\.get\(' || true)
(( db_get > 0 )) && warn "R-C4/M-60: $db_get new db.get( call(s); confirm each has an ownership check"

# Secrets in added lines (same patterns family as scripts/gate/scan_secrets.py)
secret_hits=$(git diff "${diff_target[@]}" | grep -E '^\+' | grep -v '^+++' \
  | grep -cE '(sk-ant-[A-Za-z0-9_-]{10,}|sk_live_[A-Za-z0-9]{10,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|ghp_[A-Za-z0-9]{30,})' || true)
(( secret_hits > 0 )) && block "R-S1: $secret_hits added line(s) look like secrets"

# Agent config consistency
if printf '%s\n' "${files[@]}" | grep -qE '^(\.claude/|CLAUDE\.md|AGENTS\.md|MEMORY\.md|ERRORS\.md|API_CONTRACTS\.md|GLOSSARY\.md|\.clauderules|tests/ai-golden-cases/|app/)'; then
  if [[ -z "$pr" ]]; then
    python3 scripts/agent/check_agent_config.py >/dev/null 2>&1 \
      || block "agent config inconsistent; run python3 scripts/agent/check_agent_config.py"
  fi
fi

echo "## pr-review — ${pr:+PR #$pr, }branch \`$branch\` vs \`$base\` (merge-base \`${mb:0:12}\`)"
echo; echo "### Facts"; printf -- '- %s\n' "${facts[@]}"
echo; echo "### Blockers (${#blockers[@]})"; ((${#blockers[@]})) && printf -- '- %s\n' "${blockers[@]}" || echo "- none"
echo; echo "### Warnings (${#warnings[@]})"; ((${#warnings[@]})) && printf -- '- %s\n' "${warnings[@]}" || echo "- none"

if (( ${#blockers[@]} > 0 )) || (( strict == 1 && ${#warnings[@]} > 0 )); then exit "$EXIT_FAIL"; fi
exit "$EXIT_OK"
