#!/usr/bin/env bash
# Offline check that Layer 2 (the denylist) sees every line, including lines
# that Layer 1's credential-example allowlist skips ("placeholder",
# "example.com"). A client name once sat on main in a comment that said
# "placeholder" because that allowlist ran on Layer 2 too.
# The term is INVENTED (Zentrova); never put a real name here.
set -u
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
fail=0

run() { # file content -> exit code of presubmit.sh in a fresh repo
  rm -rf "$tmp/repo"; mkdir -p "$tmp/repo/scripts"
  cp "$here/presubmit.sh" "$tmp/repo/scripts/"
  ( cd "$tmp/repo" && git init -q && printf '%s\n' "$1" > notes.md \
    && git add -A && SANITIZE_DENYLIST=Zentrova ./scripts/presubmit.sh >/dev/null 2>&1 )
}

expect() { # label, wanted exit (0 pass / 1 blocked), content
  run "$3"; got=$?
  if [ "$got" -ne "$2" ]; then echo "FAIL: $1 (exit $got, wanted $2)"; fail=1; else echo "ok: $1"; fi
}

expect "a name on a placeholder line is blocked"    1 "# a placeholder name, e.g. Zentrova"
expect "a name on an example.com line is blocked"   1 "see zentrova.example.com"
expect "a plain name is blocked"                    1 "Zentrova renewal"
expect "a credential example with no name passes"   0 "postgres://user:pass@example.com/db (placeholder)"
exit $fail
