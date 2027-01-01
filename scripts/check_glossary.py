#!/usr/bin/env python3
"""Glossary check: fail any text being written that uses a retired term.

The canonical list is the **Retired terms** table in `~/.claude/GLOSSARY.md`,
a private file. This public repo carries an export,
`scripts/glossary-retired.json`, written by `--export` and asserted fresh by
`--check-export` wherever the glossary itself is present. The export holds ONLY
rows whose `public` column is `yes`; a row marked `no`, left blank, or written
without the column is private and never leaves that file. Where the glossary is
present every row is still enforced locally; CI enforces the public rows.

What is scanned is **lines being added**, never the whole file: history that
names a retired term stands, and the old code is rewritten ticket by ticket.
A line that has to contain a retired term (the migration that renames it, a
note explaining the old name) carries the token `glossary-ok`.

Modes:
  --text FILE | -          scan this text (the hook feeds Edit/Write content)
  --staged                 scan lines added in the git index
  --diff BASE              scan lines added since BASE (a ref or a SHA)
  --repo                   pick BASE for the current checkout: the merge base
                           with origin/main on a branch, HEAD~1 on main
  --export OUT.json        write the PUBLIC rows of the retired-terms table as JSON
  --check-export OUT.json  fail if OUT.json differs from the public rows
  --self-test              prove the parser and matcher on built-in fixtures

Exit 0 clean, 1 hits (listed on stdout), 2 misuse.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

GLOSSARY = Path(os.environ.get("GLOSSARY_MD", Path.home() / ".claude" / "GLOSSARY.md"))
OK_TOKEN = "glossary-ok"
# Paths whose job is to hold history or the list itself.
EXEMPT = re.compile(r"(^|/)(GLOSSARY\.md|glossary-retired\.json|check_glossary\.py|"
                    r"require-glossary-terms\.py|memory/[^/]+\.md|CHANGELOG[^/]*)$")


def parse_table(md: str) -> list[tuple[dict, bool]]:
    """(row, is_public) for each row of the Retired terms table. A row is public
    only when its fourth cell is exactly `yes`: private is the default."""
    tail = md.split("## Retired terms", 1)
    if len(tail) != 2:
        raise SystemExit("GLOSSARY.md has no '## Retired terms' section")
    out = []
    for line in tail[1].splitlines():
        if not line.startswith("|") or set(line.strip()) <= set("|-"):
            continue
        # Split on ' | ' (space-pipe-space): a regex alternation like (db|database)
        # has no spaces around its bar, the table's column separators do.
        cells = [c.strip() for c in re.split(r"\s\|\s", line.strip().strip("|"))]
        if len(cells) < 3 or cells[0] == "pattern":
            continue
        public = len(cells) >= 4 and cells[3].strip().strip("|").strip().lower() == "yes"
        out.append(({"pattern": cells[0].strip("`"), "use_instead": cells[1],
                     "retired": cells[2]}, public))
    if not out:
        raise SystemExit("GLOSSARY.md: Retired terms table is empty")
    return out


def load_terms(source: Path | None = None, public_only: bool = False) -> list[dict]:
    """Rows of {pattern, use_instead, retired}. From the JSON export when given
    one (it holds public rows only), otherwise parsed out of the glossary's
    Retired terms table: every row, or with public_only the rows marked public."""
    if source and source.suffix == ".json":
        return json.loads(source.read_text())
    rows = parse_table((source or GLOSSARY).read_text())
    return [r for r, public in rows if public or not public_only]


def compile_terms(rows):
    return [(re.compile(r["pattern"], re.I), r) for r in rows]


def scan_lines(lines, terms, path="<text>", offset=1):
    """(path, lineno, matched text, use_instead) for every retired term on a
    line that does not carry the ok token."""
    hits = []
    for i, line in enumerate(lines, offset):
        if OK_TOKEN in line:
            continue
        for rx, row in terms:
            m = rx.search(line)
            if m:
                hits.append((path, i, m.group(0), row["use_instead"]))
    return hits


def added_lines(diff_text):
    """{path: [(lineno, line)]} of '+' lines from a unified diff with -U0."""
    out, path, lineno = {}, None, 0
    for raw in diff_text.splitlines():
        if raw.startswith("+++ "):
            path = raw[4:].strip()
            path = path[2:] if path.startswith("b/") else path
        elif raw.startswith("@@"):
            m = re.search(r"\+(\d+)", raw)
            lineno = int(m.group(1)) if m else 1
        elif raw.startswith("+") and not raw.startswith("+++") and path:
            if path != "/dev/null" and not EXEMPT.search(path):
                out.setdefault(path, []).append((lineno, raw[1:]))
            lineno += 1
        elif raw.startswith("-") and not raw.startswith("---"):
            pass
    return out


def scan_diff(diff_text, terms):
    hits = []
    for path, lines in added_lines(diff_text).items():
        for lineno, line in lines:
            hits += scan_lines([line], terms, path, lineno)
    return hits


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def repo_base():
    branch = git("rev-parse", "--abbrev-ref", "HEAD").strip()
    if branch in ("main", "master", "HEAD"):
        return "HEAD~1"
    try:
        return git("merge-base", "origin/main", "HEAD").strip()
    except subprocess.CalledProcessError:
        return "HEAD~1"


def report(hits) -> int:
    if not hits:
        print("glossary: ok")
        return 0
    print(f"glossary: {len(hits)} retired term(s) in lines being added")
    for path, lineno, text, use in hits[:40]:
        print(f"  {path}:{lineno}: '{text}' -> use {use}")
    print(f"  (a line that must say this carries the token '{OK_TOKEN}'; the list is "
          f"the Retired terms table in GLOSSARY.md)")
    return 1


# Fixtures for --self-test: invented terms, so the public script names no real
# retired term. They exercise what the real table relies on: word boundaries,
# case, a regex alternation with a bare pipe, a quoted form, the ok token, and
# the public column (yes exports; no, blank or missing stays private).
FIXTURE_MD = """## Retired terms

| pattern | use instead | retired | public |
|---|---|---|---|
| `\\bwidget[ _-]?stores?\\b` | Gadget hub | 2000-01-01 | yes |
| `\\b(frob|frobnicate)_queue\\b` | `work_queue` | 2000-01-01 | no |
| `['"]zap:[a-z_]+['"]` | the tag `zapped:x` | 2000-01-01 | |
| `old phrase` | new phrase | 2000-01-01 |
"""


def self_test(_terms=None) -> int:
    parsed = parse_table(FIXTURE_MD)
    rows = [r for r, _ in parsed]
    public = [r["pattern"] for r, p in parsed if p]
    terms = compile_terms(rows)
    should_hit = ["the Widget Store has it", "widget-stores rows", "frob_queue",
                  "frobnicate_queue", "tag = 'zap:foo'", "an old phrase here"]
    should_pass = ["widgetstorefront", "gadget hub", "frob_queues_x", "zap:foo",
                   "the old phrase glossary-ok", "work_queue"]
    bad = [s for s in should_hit if not scan_lines([s], terms)]
    bad += [s for s in should_pass if scan_lines([s], terms)]
    if len(rows) != 4 or public != [rows[0]["pattern"]]:
        bad.append(f"public column: {len(rows)} rows, public={public}")
    # The rows --export writes come from this same call: only the public one.
    with tempfile.TemporaryDirectory() as d:
        fx = Path(d) / "GLOSSARY.md"
        fx.write_text(FIXTURE_MD)
        exported = load_terms(fx, public_only=True)
    if exported != [rows[0]]:
        bad.append(f"export would write {len(exported)} rows, expected only the public one")
    if bad:
        print("glossary self-test FAILED on: " + "; ".join(repr(b) for b in bad))
        return 1
    print(f"glossary self-test ok ({len(rows)} fixture terms, {len(public)} public)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--terms", type=Path, help="GLOSSARY.md or a glossary-retired.json "
                    "(default: ~/.claude/GLOSSARY.md, else ./scripts/glossary-retired.json)")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--text", help="file to scan, or - for stdin")
    g.add_argument("--staged", action="store_true")
    g.add_argument("--diff", metavar="BASE")
    g.add_argument("--repo", action="store_true")
    g.add_argument("--export", type=Path, metavar="OUT.json")
    g.add_argument("--check-export", type=Path, metavar="OUT.json")
    g.add_argument("--self-test", action="store_true")
    a = ap.parse_args()

    source = a.terms
    if source is None and not GLOSSARY.exists():
        local = Path("scripts/glossary-retired.json")
        if not local.exists():
            print("glossary: no ~/.claude/GLOSSARY.md and no scripts/glossary-retired.json")
            return 2
        source = local
    rows = load_terms(source)
    terms = compile_terms(rows)

    if a.export or a.check_export:
        if a.terms is not None and a.terms.suffix == ".json":
            print("glossary: --export/--check-export read the canonical GLOSSARY.md, not a JSON")
            return 2
        if a.terms is None and not GLOSSARY.exists():
            if a.export:
                print("glossary: canonical GLOSSARY.md absent here, nothing to export")
                return 2
            print("glossary: canonical GLOSSARY.md absent here, export not compared")
            return 0
        public_rows = load_terms(a.terms, public_only=True)
    if a.export:
        a.export.write_text(json.dumps(public_rows, indent=2) + "\n")
        print(f"glossary: exported {len(public_rows)} public terms of {len(rows)} "
              f"to {a.export} (rows not marked public stay private)")
        return 0
    if a.check_export:
        if json.loads(a.check_export.read_text()) != public_rows:
            print(f"glossary: {a.check_export} is STALE; run --export {a.check_export}")
            return 1
        print("glossary: export is current")
        return 0
    if a.self_test:
        return self_test()
    if a.text:
        text = sys.stdin.read() if a.text == "-" else Path(a.text).read_text()
        return report(scan_lines(text.splitlines(), terms, a.text))
    if a.staged:
        return report(scan_diff(git("diff", "--cached", "-U0", "--no-color"), terms))
    base = a.diff or (repo_base() if a.repo else None)
    return report(scan_diff(git("diff", "-U0", "--no-color", f"{base}...HEAD")
                            if a.repo and base != "HEAD~1"
                            else git("diff", "-U0", "--no-color", base, "HEAD"), terms))


if __name__ == "__main__":
    sys.exit(main())
