#!/usr/bin/env bash
# Offline check for check_retired_history.sh: a branch descending from a listed
# commit fails, a branch that does not passes.
set -u
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
cd "$tmp" && git init -q && git -c user.name=t -c user.email=t@example.com commit -q --allow-empty -m base
base=$(git rev-parse HEAD)
git checkout -q -b old && git -c user.name=t -c user.email=t@example.com commit -q --allow-empty -m retired
retired=$(git rev-parse HEAD)
printf '# test\n%s\n' "$retired" > list.txt
fail=0
git checkout -q old;  "$here/check_retired_history.sh" list.txt >/dev/null && { echo "FAIL: old branch passed"; fail=1; } || echo "ok: old branch blocked"
git checkout -q -b new "$base"; "$here/check_retired_history.sh" list.txt >/dev/null && echo "ok: new branch passes" || { echo "FAIL: new branch blocked"; fail=1; }
exit $fail
