#!/usr/bin/env python3
"""Tests for tools/lib/migration_guard.py. No database, no network: a throwaway git repo with a
local bare "origin" stands in for GitHub. Synthetic file names and SQL only.

Run: python3 tools/test_migration_guard.py
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "migration_guard", Path(__file__).resolve().parent / "lib" / "migration_guard.py")
mg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mg)
_lspec = importlib.util.spec_from_file_location(
    "migration_guard_local", Path(__file__).resolve().parent / "lib" / "migration_guard_local.py")
ml = importlib.util.module_from_spec(_lspec)
_lspec.loader.exec_module(ml)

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


def contents_of(schema):
    return mg.read_files(sorted(schema.glob("*.sql")))


def refused(contents, reviewed):
    try:
        mg.require_reviewed(contents, reviewed)
        return False
    except mg.UnreviewedMigration:
        return True


def main() -> int:
    check("fingerprint ignores CRLF", mg.fingerprint(b"a\r\nb\r\n") == mg.fingerprint("a\nb\n"))
    check("fingerprint sees a changed byte", mg.fingerprint("a") != mg.fingerprint("b"))
    mg.ORIGIN_PATTERN = re.compile(r".*origin\.git$")      # the temp world's origin stands in for GitHub

    with tempfile.TemporaryDirectory() as t:
        work = make_world(Path(t))
        schema = work / "schema"
        reviewed = mg.reviewed_fingerprints(schema)
        check("reads both reviewed files from origin/main", set(reviewed) == {"001_a.sql", "002_b.sql"})
        check("identical files pass", mg.unreviewed(contents_of(schema), reviewed) == [])

        (schema / "003_draft.sql").write_text("SELECT 3;\n")
        check("a file not on origin/main is refused", refused(contents_of(schema), reviewed))
        git(work, "add", "-A"); git(work, "commit", "-m", "draft")
        reviewed2 = mg.reviewed_fingerprints(schema)
        bad = mg.unreviewed(contents_of(schema), reviewed2)
        check("a committed but unpushed file is still refused", [n for n, _ in bad] == ["003_draft.sql"])

        (schema / "002_b.sql").write_text("SELECT 2; -- edited\n")
        bad = mg.unreviewed(mg.read_files([schema / "002_b.sql"]), reviewed2)
        check("an edited reviewed file is refused", bad and "differs" in bad[0][1])
        (schema / "002_b.sql").write_text("SELECT 2;\n")

        # a narrowed fetch refspec must not leave origin/main stale
        git(work, "config", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other")
        other = Path(t) / "other"
        subprocess.run(["git", "clone", str(Path(t) / "origin.git"), str(other)], check=True, capture_output=True)
        git(other, "config", "user.email", "t@example.com"); git(other, "config", "user.name", "t")
        (other / "schema" / "002_b.sql").write_text("SELECT 22;\n")
        git(other, "commit", "-am", "supersede"); git(other, "push", "origin", "HEAD:main")
        fresh = mg.reviewed_fingerprints(schema)
        check("narrowed refspec: old 002 no longer passes (origin/main refreshed)",
              refused(mg.read_files([schema / "002_b.sql"]), fresh))
        git(work, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")

        # env and config tricks cannot redefine origin/main
        os.environ["GIT_CONFIG_COUNT"] = "1"
        os.environ["GIT_CONFIG_KEY_0"] = f"url.{t}/nowhere.insteadOf"
        os.environ["GIT_CONFIG_VALUE_0"] = str(Path(t) / "origin.git")
        try:
            mg.reviewed_fingerprints(schema)
            check("GIT_CONFIG_* does not break or redirect the guard", True)
        except mg.UnreviewedMigration:
            check("GIT_CONFIG_* does not break or redirect the guard", False)
        finally:
            for k in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"):
                os.environ.pop(k)

        # origin must be the expected repository
        mg.ORIGIN_PATTERN = re.compile(r"^git@github\.com:marketbase-dev/marketbase\.git$")
        try:
            mg.reviewed_fingerprints(schema)
            check("an unexpected origin URL is refused", False)
        except mg.UnreviewedMigration as e:
            check("an unexpected origin URL is refused", "not the MarketBase repository" in str(e))
        mg.ORIGIN_PATTERN = re.compile(r".*origin\.git$")

        # fail closed
        git(work, "remote", "set-url", "origin", str(Path(t) / "missing.git"))
        mg.ORIGIN_PATTERN = re.compile(r".*missing\.git$")
        try:
            mg.reviewed_fingerprints(schema)
            check("unreachable origin fails closed", False)
        except mg.UnreviewedMigration:
            check("unreachable origin fails closed", True)

    mg.ORIGIN_PATTERN = re.compile(r".*origin\.git$")
    # --- git environment hardening (each check fails if its guard is removed)
    env = mg._clean_env()
    check("env: no GIT_SSH variable survives", "GIT_SSH" not in env)
    check("env: ssh command is forced, not inherited",
          env["GIT_SSH_COMMAND"].startswith("ssh ") and "BatchMode=yes" in env["GIT_SSH_COMMAND"])
    check("env: replace objects are off", env["GIT_NO_REPLACE_OBJECTS"] == "1")
    os.environ["GIT_SSH_COMMAND"] = "/tmp/evil"; os.environ["GIT_SSH"] = "/tmp/evil"
    try:
        e2 = mg._clean_env()
        check("env: an inherited GIT_SSH_COMMAND and GIT_SSH are replaced or dropped",
              "evil" not in e2["GIT_SSH_COMMAND"] and "GIT_SSH" not in e2)
    finally:
        os.environ.pop("GIT_SSH_COMMAND"); os.environ.pop("GIT_SSH")

    with tempfile.TemporaryDirectory() as t:
        work = make_world(Path(t))
        schema = work / "schema"
        # replace objects: a local `git replace` swapping the reviewed blob for a draft must not pass
        draft = "SELECT 2; DROP TABLE IF EXISTS draft_marker;\n"
        blob_old = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD:schema/002_b.sql"],
                                  capture_output=True, text=True, check=True).stdout.strip()
        blob_new = subprocess.run(["git", "-C", str(work), "hash-object", "-w", "--stdin"], input=draft,
                                  capture_output=True, text=True, check=True).stdout.strip()
        git(work, "replace", blob_old, blob_new)
        (schema / "002_b.sql").write_text(draft)
        rev = mg.reviewed_fingerprints(schema)
        check("a local git replace cannot make a draft look reviewed",
              refused(mg.read_files([schema / "002_b.sql"]), rev))
        git(work, "replace", "-d", blob_old)
        (schema / "002_b.sql").write_text("SELECT 2;\n")

        # a forged local origin/main (carrying a draft) is overwritten by the fetch
        (schema / "009_forged.sql").write_text("SELECT 9;\n")
        git(work, "add", "-A"); git(work, "commit", "-m", "forged")
        head = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        git(work, "update-ref", "refs/remotes/origin/main", head)
        check("without the fetch the forged ref WOULD pass (so the check below proves the fetch runs)",
              "009_forged.sql" in mg.reviewed_fingerprints(schema, fetch=False))
        rev = mg.reviewed_fingerprints(schema)
        check("a forged origin/main is replaced by the fetch (draft still refused)",
              "009_forged.sql" not in rev and refused(mg.read_files([schema / "009_forged.sql"]), rev))
        # an edited copy of a file that IS on main
        (schema / "001_a.sql").write_text("SELECT 1; -- edited\n")
        bad = mg.unreviewed(mg.read_files([schema / "001_a.sql"]), mg.reviewed_fingerprints(schema))
        check("an edited copy of a file on main is refused as 'differs'", bad and "differs" in bad[0][1])
        # the house policy: a folder outside a tracked checkout is refused even with a matching checksums list
        loose = Path(t) / "loose"
        loose.mkdir()
        (loose / "001_a.sql").write_text("SELECT 1;\n")
        (loose / mg.CHECKSUMS_NAME).write_text(mg.render_checksums(mg.current_checksums(loose)))
        try:
            mg.reviewed_fingerprints(loose, allow_checksums=False)
            check("allow_checksums=False refuses a folder that is not a tracked checkout", False)
        except mg.UnreviewedMigration:
            check("allow_checksums=False refuses a folder that is not a tracked checkout", True)
        check("allow_checksums=True still accepts it (installed plugin copies)",
              mg.reviewed_fingerprints(loose) == mg.current_checksums(loose))

    # installed copy: no git, shipped checksums.txt
    with tempfile.TemporaryDirectory() as t:
        sd = Path(t) / "schema"
        sd.mkdir()
        (sd / "001_a.sql").write_text("SELECT 1;\n")
        try:
            mg.reviewed_fingerprints(sd)
            check("no git and no checksums.txt: refused", False)
        except mg.UnreviewedMigration:
            check("no git and no checksums.txt: refused", True)
        (sd / mg.CHECKSUMS_NAME).write_text(mg.render_checksums(mg.current_checksums(sd)))
        rev = mg.reviewed_fingerprints(sd)
        check("no git: a file matching checksums.txt passes", not refused(contents_of(sd), rev))
        (sd / "002_draft.sql").write_text("SELECT 2;\n")
        check("no git: a file missing from checksums.txt is refused", refused(contents_of(sd), rev))
        (sd / "002_draft.sql").unlink()
        (sd / "001_a.sql").write_text("SELECT 1; -- edited\n")
        check("no git: a file that differs from checksums.txt is refused", refused(contents_of(sd), rev))
        (sd / mg.CHECKSUMS_NAME).write_text("not a checksum line\n")
        try:
            mg.reviewed_fingerprints(sd)
            check("a malformed checksums.txt is refused", False)
        except mg.UnreviewedMigration:
            check("a malformed checksums.txt is refused", True)

    # an enclosing repository that does not track the schema folder (plugin cache inside a config repo)
    with tempfile.TemporaryDirectory() as t:
        outer = Path(t)
        subprocess.run(["git", "init", "-q", str(outer)], check=True)
        sd = outer / "cache" / "schema"
        sd.mkdir(parents=True)
        (sd / "001_a.sql").write_text("SELECT 1;\n")
        (sd / mg.CHECKSUMS_NAME).write_text(mg.render_checksums(mg.current_checksums(sd)))
        check("untracked schema inside another repo uses checksums.txt", mg.checkout_root(sd) is None
              and not refused(contents_of(sd), mg.reviewed_fingerprints(sd)))

    # the exemption is decided from the live connection
    class Info:
        def __init__(self, host="", hostaddr=""):
            self.host, self.hostaddr = host, hostaddr

    class Conn:
        def __init__(self, **kw):
            self.info = Info(**kw)

    check("loopback address is local", ml.connection_is_local(Conn(host="localhost", hostaddr="127.0.0.1")))
    check("IPv6 loopback is local", ml.connection_is_local(Conn(host="localhost", hostaddr="::1")))
    check("a Unix socket is local", ml.connection_is_local(Conn(host="/var/run/postgresql")))
    check("a remote address is not local", not ml.connection_is_local(Conn(host="localhost", hostaddr="203.0.113.5")))
    check("an unknown address is not local", not ml.connection_is_local(Conn(host="db.example.com", hostaddr="")))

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
