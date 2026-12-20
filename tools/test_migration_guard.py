#!/usr/bin/env python3
"""Tests for tools/lib/migration_guard.py. No database, no network: a throwaway git repo with a
local bare "origin" stands in for GitHub. Synthetic file names and SQL only.

Run: python3 tools/test_migration_guard.py
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "migration_guard", Path(__file__).resolve().parent / "lib" / "migration_guard.py")
mg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mg)

FAILS = []


def check(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    if not cond:
        FAILS.append(label)


def git(cwd, *a):
    subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True)


def make_world(tmp: Path):
    bare = tmp / "origin.git"
    work = tmp / "work"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(bare), str(work)], check=True, capture_output=True)
    git(work, "config", "user.email", "t@example.com")
    git(work, "config", "user.name", "t")
    (work / "schema").mkdir()
    (work / "schema" / "001_a.sql").write_text("SELECT 1;\n")
    (work / "schema" / "002_b.sql").write_text("SELECT 2;\n")
    git(work, "add", "-A"); git(work, "commit", "-m", "init"); git(work, "push", "origin", "HEAD:main")
    return work


class FakeCur:
    """Just enough cursor for the ledger helpers: has_col, rows."""
    def __init__(self, has_col, rows):
        self.has_col, self.rows, self.last, self.inserted = has_col, rows, "", []

    def execute(self, sql, params=None):
        self.last = sql
        if sql.lstrip().startswith("INSERT"):
            self.inserted.append((sql, params))

    def fetchone(self):
        return (1,) if self.has_col and "pg_attribute" in self.last else None

    def fetchall(self):
        return self.rows


def main() -> int:
    check("fingerprint ignores CRLF", mg.fingerprint(b"a\r\nb\r\n") == mg.fingerprint("a\nb\n"))
    check("fingerprint sees a changed byte", mg.fingerprint("a") != mg.fingerprint("b"))

    with tempfile.TemporaryDirectory() as t:
        work = make_world(Path(t))
        schema = work / "schema"
        reviewed = mg.reviewed_fingerprints(schema)
        check("reads both reviewed files from origin/main", set(reviewed) == {"001_a.sql", "002_b.sql"})

        files = sorted(schema.glob("*.sql"))
        check("identical files pass", mg.unreviewed(files, reviewed) == [])
        mg.require_reviewed(files, reviewed)

        # a draft that exists only on disk
        (schema / "003_draft.sql").write_text("SELECT 3;\n")
        bad = mg.unreviewed(sorted(schema.glob("*.sql")), reviewed)
        check("a file not on origin/main is refused", [n for n, _ in bad] == ["003_draft.sql"])
        try:
            mg.require_reviewed(sorted(schema.glob("*.sql")), reviewed)
            check("require_reviewed raises for a draft", False)
        except mg.UnreviewedMigration as e:
            check("require_reviewed raises for a draft", "003_draft.sql" in str(e) and "Nothing was run" in str(e))

        # committed locally but never pushed: still not on origin/main
        git(work, "add", "-A"); git(work, "commit", "-m", "draft")
        reviewed2 = mg.reviewed_fingerprints(schema)
        check("a committed but unpushed file is still refused",
              [n for n, _ in mg.unreviewed(sorted(schema.glob("*.sql")), reviewed2)] == ["003_draft.sql"])

        # a reviewed file edited on disk
        (schema / "002_b.sql").write_text("SELECT 2; -- edited\n")
        bad = mg.unreviewed([schema / "002_b.sql"], reviewed2)
        check("an edited reviewed file is refused", bad and "differs" in bad[0][1])

        # fail closed
        git(work, "remote", "set-url", "origin", str(Path(t) / "missing.git"))
        try:
            mg.reviewed_fingerprints(schema)
            check("unreachable origin fails closed", False)
        except mg.UnreviewedMigration:
            check("unreachable origin fails closed", True)
        try:
            mg.reviewed_fingerprints(Path(t) / "nowhere")
            check("a folder outside git fails closed", False)
        except (mg.UnreviewedMigration, OSError, subprocess.SubprocessError):
            check("a folder outside git fails closed", True)

    # ledger report
    rev = {"001_a.sql": "aa", "002_b.sql": "bb"}
    rows = [("001_a.sql", "aa"), ("002_b.sql", "zz"), ("003_old.sql", None)]
    rep = mg.ledger_report(FakeCur(True, rows), rev)
    check("matching fingerprint is verified", rep["verified"] == 1)
    check("different fingerprint is a mismatch", rep["mismatch"] == ["002_b.sql"])
    check("NULL fingerprint is unstamped, not a mismatch", rep["unstamped"] == 1)
    check("a name absent from main is listed", rep["not_on_main"] == ["003_old.sql"])
    rep = mg.ledger_report(FakeCur(False, [("001_a.sql", None), ("002_b.sql", None)]), rev)
    check("column absent reads as unstamped, no mismatch", not rep["column"] and rep["unstamped"] == 2 and not rep["mismatch"])

    c = FakeCur(True, [])
    mg.record_applied(c, "001_a.sql", "aa")
    check("record_applied writes the fingerprint when the column exists", c.inserted and "fingerprint" in c.inserted[0][0])
    c = FakeCur(False, [])
    mg.record_applied(c, "001_a.sql", "aa")
    check("record_applied still works before 126", c.inserted and "fingerprint" not in c.inserted[0][0])

    print("FAILED" if FAILS else "all passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
