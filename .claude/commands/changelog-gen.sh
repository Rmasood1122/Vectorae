#!/usr/bin/env bash
# changelog-gen.sh — draft a changelog section from conventional-commit subjects.
# Prints to stdout by default. Writes only with --write FILE (and not with --dry-run).
set -euo pipefail

readonly EXIT_OK=0 EXIT_FAIL=1 EXIT_USAGE=2 EXIT_DEPS=3 EXIT_PRECOND=4
PROG=$(basename "$0")

usage() {
  cat <<EOF
Usage: $PROG (--from REF | --since DATE) [--to REF] [--title TEXT] [--write FILE] [--dry-run] [-h|--help]

Groups the non-merge commits in (FROM, TO] by conventional type: feat, fix, legal, docs,
test, chore/refactor/ci, other; merged PR numbers are listed under "Merged PRs".
The repository has no release tags yet, so a range is required.

  --from REF     exclusive start (e.g. a previous release SHA)
  --since DATE   alternative start, any date git understands (e.g. 2026-11-01)
  --to REF       inclusive end (default: HEAD)
  --title TEXT   section heading (default: "Unreleased — <today>")
  --write FILE   insert the section after FILE's first heading block (e.g. CHANGES.md)
  --dry-run      with --write: print what would be inserted, change nothing
  -h, --help     show this help

Review the draft before committing: commit subjects are not release notes, and anything
user-visible must match what the code does (DECISIONS D1).
Exit codes: 0 ok, 1 write failed, 2 usage error, 3 missing dependency, 4 not a repo / bad ref / empty range
EOF
}

die() { local code=$1; shift; echo "$PROG: $*" >&2; exit "$code"; }

from="" since="" to="HEAD" title="" write="" dry_run=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit "$EXIT_OK" ;;
    --from) [[ $# -ge 2 ]] || die "$EXIT_USAGE" "--from needs a value"; from=$2; shift 2 ;;
    --since) [[ $# -ge 2 ]] || die "$EXIT_USAGE" "--since needs a value"; since=$2; shift 2 ;;
    --to) [[ $# -ge 2 ]] || die "$EXIT_USAGE" "--to needs a value"; to=$2; shift 2 ;;
    --title) [[ $# -ge 2 ]] || die "$EXIT_USAGE" "--title needs a value"; title=$2; shift 2 ;;
    --write) [[ $# -ge 2 ]] || die "$EXIT_USAGE" "--write needs a file"; write=$2; shift 2 ;;
    --dry-run) dry_run=1; shift ;;
    *) usage >&2; die "$EXIT_USAGE" "unknown argument: $1" ;;
  esac
done
[[ -n "$from" || -n "$since" ]] || { usage >&2; die "$EXIT_USAGE" "give --from REF or --since DATE"; }
[[ -n "$from" && -n "$since" ]] && die "$EXIT_USAGE" "use --from or --since, not both"

command -v git >/dev/null 2>&1 || die "$EXIT_DEPS" "missing dependency: git"
git rev-parse --show-toplevel >/dev/null 2>&1 || die "$EXIT_PRECOND" "not inside a git repository"
git rev-parse --verify --quiet "$to^{commit}" >/dev/null || die "$EXIT_PRECOND" "unknown ref: $to"

range_args=()
if [[ -n "$from" ]]; then
  git rev-parse --verify --quiet "$from^{commit}" >/dev/null || die "$EXIT_PRECOND" "unknown ref: $from"
  range_args=("$from..$to")
else
  range_args=(--since="$since" "$to")
fi

mapfile -t lines < <(git log --no-merges --format='%h%x1f%s' "${range_args[@]}")
mapfile -t prs < <(git log --merges --first-parent --format='%s' "${range_args[@]}" \
  | sed -nE 's/^Merge pull request #([0-9]+) from .*/#\1/p')
[[ ${#lines[@]} -gt 0 ]] || die "$EXIT_PRECOND" "no commits in range"

declare -A bucket=()
order=(feat fix legal docs test chore merge other)
declare -A heading=([feat]="Features" [fix]="Fixes" [legal]="Legal" [docs]="Documentation"
  [test]="Tests" [chore]="Maintenance" [merge]="Merged PRs" [other]="Other")
[[ ${#prs[@]} -gt 0 ]] && bucket[merge]="- ${prs[*]}"$'\n'
for l in "${lines[@]}"; do
  sha=${l%%$'\x1f'*}; subj=${l#*$'\x1f'}
  if [[ "$subj" =~ ^(feat|fix|legal|docs|test)(\([^\)]*\))?!?:\ (.*)$ ]]; then key=${BASH_REMATCH[1]}; subj="${BASH_REMATCH[2]:+${BASH_REMATCH[2]} }${BASH_REMATCH[3]}"
  elif [[ "$subj" =~ ^(chore|refactor|ci|build|perf|style)(\([^\)]*\))?!?:\ (.*)$ ]]; then key=chore; subj="${BASH_REMATCH[1]}: ${BASH_REMATCH[3]}"
  else key=other
  fi
  bucket[$key]+="- ${subj} (\`${sha}\`)"$'\n'
done

section() {
  echo "## ${title:-Unreleased — $(date -u +%Y-%m-%d)}"
  echo
  for k in "${order[@]}"; do
    [[ -n "${bucket[$k]:-}" ]] || continue
    echo "### ${heading[$k]}"
    printf '%s\n' "${bucket[$k]}"
  done
}

if [[ -z "$write" ]]; then section; exit "$EXIT_OK"; fi
[[ -f "$write" ]] || die "$EXIT_PRECOND" "$write does not exist"
if [[ "$dry_run" -eq 1 ]]; then
  echo "[dry-run] would insert into $write after its first '---' line:" >&2
  section
  exit "$EXIT_OK"
fi
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
sec=$(section)
# Insert after the first line that is exactly '---'; append if there is none.
awk -v sec="$sec" 'done==0 && $0=="---" {print; print ""; print sec; done=1; next} {print} END{if(!done){print ""; print sec}}' \
  "$write" >"$tmp" || die "$EXIT_FAIL" "could not build $write"
mv "$tmp" "$write" || die "$EXIT_FAIL" "could not write $write"
trap - EXIT
echo "inserted section into $write" >&2
exit "$EXIT_OK"
