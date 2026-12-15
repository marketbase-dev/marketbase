#!/usr/bin/env bash
# Fails when HEAD descends from a commit listed in scripts/retired-commits.txt
# (or the file given as $1). Such a branch was built on history that has since
# been rewritten; rebase it onto the current main, or recreate it from there.
# Needs full history (CI checks out with fetch-depth: 0).
set -u
list=${1:-"$(dirname "$0")/retired-commits.txt"}
[ -r "$list" ] || { echo "BLOCKED: retired-commit list not readable: $list"; exit 2; }
if [ "$(git rev-parse --is-shallow-repository)" = "true" ]; then
  echo "BLOCKED: shallow checkout; this check needs full history (fetch-depth: 0)."; exit 2
fi
fail=0
while IFS= read -r c; do
  case "$c" in ''|\#*) continue ;; esac
  if git cat-file -e "$c^{commit}" 2>/dev/null && git merge-base --is-ancestor "$c" HEAD; then
    echo "BLOCKED: this branch contains retired commit $c (pre-rewrite history)."
    echo "         Recreate the branch from the current origin/main and re-apply your own commits."
    fail=1
  fi
done < "$list"
[ "$fail" -eq 0 ] && echo "retired history: none in this branch"
exit $fail
