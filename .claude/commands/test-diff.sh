#!/usr/bin/env bash
# test-diff.sh — run only the tests affected by the current diff (backend and frontend).
# Selection: changed test files + tests that import a changed app/ module + the sealed
# compliance tests when a send-path area changed. Read-only apart from test caches.
set -euo pipefail

readonly EXIT_OK=0 EXIT_FAIL=1 EXIT_USAGE=2 EXIT_DEPS=3 EXIT_PRECOND=4
PROG=$(basename "$0")

usage() {
  cat <<EOF
Usage: $PROG [--base REF] [--list] [--backend-only|--frontend-only] [-h|--help]

  --base REF        diff against the merge-base with REF (default: origin/master)
  --list            print the selected tests and exit (dry run; nothing executes)
  --backend-only    skip frontend tests
  --frontend-only   skip backend tests
  -h, --help        show this help

Backend: python3 -m pytest <selected> -q. Frontend: npx vitest related --run <changed src files>.
This is a fast local loop, not the gate: scripts/gate/quick_gate.sh still runs before push (R-G3).
Exit codes: 0 all selected tests passed (or none selected), 1 a test run failed,
            2 usage error, 3 missing dependency, 4 not a git repo / bad base ref
EOF
}

die() { local code=$1; shift; echo "$PROG: $*" >&2; exit "$code"; }

base="origin/master" list_only=0 run_back=1 run_front=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit "$EXIT_OK" ;;
    --base) [[ $# -ge 2 ]] || die "$EXIT_USAGE" "--base needs a value"; base=$2; shift 2 ;;
    --list) list_only=1; shift ;;
    --backend-only) run_front=0; shift ;;
    --frontend-only) run_back=0; shift ;;
    *) usage >&2; die "$EXIT_USAGE" "unknown argument: $1" ;;
  esac
done

for cmd in git python3; do
  command -v "$cmd" >/dev/null 2>&1 || die "$EXIT_DEPS" "missing dependency: $cmd"
done
root=$(git rev-parse --show-toplevel 2>/dev/null) || die "$EXIT_PRECOND" "not inside a git repository"
cd "$root"
mb=$(git merge-base "$base" HEAD 2>/dev/null) || die "$EXIT_PRECOND" "cannot find merge-base with $base (git fetch?)"

# Committed + staged + unstaged changes relative to the merge-base, existing files only.
mapfile -t changed < <({ git diff --name-only "$mb"; git ls-files --others --exclude-standard; } | sort -u)
existing=()
for f in "${changed[@]}"; do [[ -f "$f" ]] && existing+=("$f"); done

backend=() frontend_src=()
declare -A seen=()
add_test() { [[ -n "${seen[$1]:-}" ]] || { seen[$1]=1; backend+=("$1"); }; }

for f in "${existing[@]}"; do
  case "$f" in
    tests/integration/*) ;;                                 # needs Postgres; run explicitly
    tests/test_*.py|tests/*/test_*.py) add_test "$f" ;;
    app/*.py)
      mod=${f%.py}; mod=${mod//\//.}; mod=${mod%.__init__}
      while IFS= read -r t; do add_test "$t"; done < <(
        grep -rlE "(from|import) ${mod//./\\.}([ .]|$)" tests --include='test_*.py' 2>/dev/null \
          | grep -v '^tests/integration/' | sort)
      ;;
    frontend/src/*.ts|frontend/src/*.tsx) frontend_src+=("${f#frontend/}") ;;
  esac
done

# A send-path change also runs the sealed compliance tests (they guard R-L1).
if printf '%s\n' "${existing[@]}" | grep -qE '^app/(integrations|services/(email_sender|recipient_guards|consent|daily_send_approval)|workers/outreach_tasks)'; then
  while IFS= read -r t; do [[ -f "$t" ]] && add_test "$t"; done < <(
    python3 - <<'PY'
import yaml
data = yaml.safe_load(open("evals/compliance_testset.yaml", encoding="utf-8"))
items = data if isinstance(data, list) else next((v for v in data.values() if isinstance(v, list)), [])
for it in items:
    p = it if isinstance(it, str) else (it.get("path") or it.get("file") or "")
    if str(p).startswith("tests/"):
        print(str(p).split("::")[0])
PY
  )
fi

echo "base: $base (merge-base ${mb:0:12}); changed files: ${#existing[@]}" >&2
[[ "$run_back" -eq 1 ]] && printf 'backend:  %s\n' "${backend[@]:-<none>}" >&2
[[ "$run_front" -eq 1 ]] && printf 'frontend: %s\n' "${frontend_src[@]:-<none>}" >&2
[[ "$list_only" -eq 1 ]] && exit "$EXIT_OK"

rc=0
if [[ "$run_back" -eq 1 && ${#backend[@]} -gt 0 ]]; then
  python3 -m pytest "${backend[@]}" -q -p no:cacheprovider || rc=$EXIT_FAIL
fi
if [[ "$run_front" -eq 1 && ${#frontend_src[@]} -gt 0 ]]; then
  command -v npx >/dev/null 2>&1 || die "$EXIT_DEPS" "missing dependency: npx (frontend tests)"
  [[ -d frontend/node_modules ]] || die "$EXIT_PRECOND" "frontend/node_modules missing: cd frontend && npm ci"
  (cd frontend && npx vitest related --run "${frontend_src[@]}") || rc=$EXIT_FAIL
fi
exit "$rc"
