#!/usr/bin/env python3
"""Tests for tools/lib/migration_guard.py and migration_guard_local.py. No database, no network:
main's list is served by a replaced _read_url; throwaway git repos stand in for checkouts.
Synthetic file names and SQL only.

Run: python3 tools/test_migration_guard.py
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / "lib" / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


mg = _load("migration_guard")
ml = _load("migration_guard_local")

FAILS = []


def check(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    if not cond:
        FAILS.append(label)


def git(cwd, *a):
    subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True)


def make_world(tmp: Path) -> Path:
    """A git checkout with two committed migrations (stands in for a clone)."""
    work = tmp / "work"
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    git(work, "config", "user.email", "t@example.com"); git(work, "config", "user.name", "t")
    (work / "schema").mkdir()
    (work / "schema" / "001_a.sql").write_text("SELECT 1;\n")
    (work / "schema" / "002_b.sql").write_text("SELECT 2;\n")
    git(work, "add", "-A"); git(work, "commit", "-q", "-m", "init")
    return work


def serve(text_or_exc):
    """Make main's list this text (or raise this exception)."""
    def fake(url):
        if isinstance(text_or_exc, Exception):
            raise text_or_exc
        return text_or_exc.encode()
    mg._read_url = fake


def main_list(files: dict[str, str]) -> str:
    return mg.render_checksums({n: mg.fingerprint(c) for n, c in files.items()})


def refused(contents, reviewed):
    try:
        mg.require_reviewed(contents, reviewed)
        return False
    except mg.UnreviewedMigration:
        return True


class FakeCur:
    def __init__(self, has_col, rows, stamp=False, has_data=False):
        self.has_col, self.rows, self.last, self.inserted, self.stamp = has_col, rows, "", [], stamp
        self.has_data = has_data

    def execute(self, sql, params=None):
        self.last = sql
        if sql.lstrip().startswith("INSERT"):
            self.inserted.append((sql, params))

    def fetchone(self):
        if "nspname !~" in self.last:
            return (self.has_data,)
        if "pg_catalog.pg_class" in self.last:
            return (self.stamp,)
        return (1,) if self.has_col and "pg_attribute" in self.last else None

    def fetchall(self):
        return self.rows


def main() -> int:
    check("fingerprint ignores CRLF", mg.fingerprint(b"a\r\nb\r\n") == mg.fingerprint("a\nb\n"))
    check("fingerprint sees a changed byte", mg.fingerprint("a") != mg.fingerprint("b"))
    check("the source is a fixed HTTPS address of the public repository",
          mg.MAIN_CHECKSUMS_URL.startswith("https://raw.githubusercontent.com/marketbase-dev/marketbase/main/"))
    try:
        mg._read_url("http://example.com/x")
        check("a non-HTTPS source is refused", False)
    except mg.UnreviewedMigration:
        check("a non-HTTPS source is refused", True)

    main_files = {"001_a.sql": "SELECT 1;\n", "002_b.sql": "SELECT 2;\n"}
    serve(main_list(main_files))
    reviewed = mg.reviewed_fingerprints()
    check("reads main's list", set(reviewed) == {"001_a.sql", "002_b.sql"})
    check("identical files pass", mg.unreviewed({n: c.encode() for n, c in main_files.items()}, reviewed) == [])
    check("a file not on main is refused", refused({"003_draft.sql": b"SELECT 3;\n"}, reviewed))
    bad = mg.unreviewed({"002_b.sql": b"SELECT 2; -- edited\n"}, reviewed)
    check("an edited copy of a file on main is refused as 'differs'", bad and "differs" in bad[0][1])
    check("a CRLF copy of a reviewed file passes", mg.unreviewed({"001_a.sql": b"SELECT 1;\r\n"}, reviewed) == [])

    # fail closed when main's list cannot be read or is junk
    for label, payload in (("unreachable", OSError("no route")), ("empty", ""), ("malformed", "garbage\n")):
        serve(payload)
        try:
            mg.reviewed_fingerprints()
            check(f"main's list {label}: refused", False)
        except mg.UnreviewedMigration:
            check(f"main's list {label}: refused", True)

    serve(main_list(main_files) + main_list({"001_a.sql": "SELECT 1; -- other\n"}))
    try:
        mg.reviewed_fingerprints()
        check("a list naming the same file twice is refused", False)
    except mg.UnreviewedMigration:
        check("a list naming the same file twice is refused", True)

    serve(main_list(main_files) + "not a checksum line\n")
    try:
        mg.reviewed_fingerprints()
        check("a list with one malformed line beside valid ones is refused", False)
    except mg.UnreviewedMigration:
        check("a list with one malformed line beside valid ones is refused", True)
    serve(main_list(main_files))

    # a checksums list beside the files is never consulted (the local list proves only itself)
    with tempfile.TemporaryDirectory() as t:
        sd = Path(t) / "schema"
        sd.mkdir()
        (sd / "001_a.sql").write_text("SELECT 1;\n")
        (sd / "127_draft.sql").write_text("SELECT 127;\n")
        (sd / mg.CHECKSUMS_NAME).write_text(mg.render_checksums(mg.current_checksums(sd)))
        serve(main_list(main_files))
        rev = mg.reviewed_fingerprints(sd)
        check("a local checksums.txt listing a draft does not make it reviewed",
              refused(mg.read_files(sorted(sd.glob("*.sql"))), rev))

    # house policy: the folder must be tracked in a checkout (and still match main)
    serve(main_list(main_files))
    with tempfile.TemporaryDirectory() as t:
        work = make_world(Path(t))
        schema = work / "schema"
        check("a tracked folder is a checkout", mg.checkout_root(schema) is not None)
        check("require_checkout accepts a tracked folder",
              mg.reviewed_fingerprints(schema, require_checkout=True) == mg.reviewed_fingerprints())

        def refuses_checkout(folder, label):
            try:
                mg.reviewed_fingerprints(folder, require_checkout=True)
                check(label, False)
            except mg.UnreviewedMigration:
                check(label, True)

        loose = Path(t) / "loose" / "schema"
        loose.mkdir(parents=True)
        (loose / "001_a.sql").write_text("SELECT 1;\n")
        refuses_checkout(loose, "require_checkout: an export (no .git anywhere) is refused")

        export = Path(t) / "export"
        subprocess.run(["git", "-C", str(work), "archive", "--prefix=export/", "-o", str(Path(t) / "a.tar"), "HEAD"],
                       check=True)
        subprocess.run(["tar", "-xf", str(Path(t) / "a.tar"), "-C", t], check=True)
        refuses_checkout(export / "schema", "require_checkout: an archive of a branch is refused")

        out = Path(t) / "outside"
        out.mkdir()
        (out / "001_a.sql").write_text("SELECT 1;\n")
        link = work / "linked"
        link.symlink_to(out)
        refuses_checkout(link, "require_checkout: a symlinked folder outside the checkout is refused")

        git(work, "rm", "-r", "--cached", "-q", "schema")
        refuses_checkout(schema, "require_checkout: a folder removed from the index (git rm --cached) is refused")
        git(work, "reset", "-q")

        # a .git that git cannot read is an error, never 'not a checkout'
        foreign = Path(t) / "foreign"
        (foreign / "schema").mkdir(parents=True)
        (foreign / ".git").mkdir()
        (foreign / "schema" / "001_a.sql").write_text("SELECT 1;\n")
        try:
            mg.checkout_root(foreign / "schema")
            check("a broken .git above the folder is an error, not 'no checkout'", False)
        except mg.UnreviewedMigration:
            check("a broken .git above the folder is an error, not 'no checkout'", True)

    # git environment cannot be redirected
    env = mg._clean_env()
    check("env: no GIT_* inherited, replace objects off, global config off",
          not any(k.startswith("GIT_") and k not in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
                                                     "GIT_NO_REPLACE_OBJECTS", "GIT_TERMINAL_PROMPT") for k in env)
          and env["GIT_NO_REPLACE_OBJECTS"] == "1" and env["GIT_CONFIG_GLOBAL"] == os.devnull)
    os.environ["GIT_DIR"] = "/tmp/nowhere"
    try:
        check("env: an inherited GIT_DIR is dropped", "GIT_DIR" not in mg._clean_env())
    finally:
        os.environ.pop("GIT_DIR")

    # ledger report and recording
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

    # stamp check reads pg_catalog (any schema), not a name resolved through search_path
    c = FakeCur(False, [], stamp=True)
    check("a stamped database is recognised", ml.database_has_identity_table(c) is True
          and "pg_catalog.pg_class" in c.last and "to_regclass" not in c.last)
    check("an unstamped database is recognised", ml.database_has_identity_table(FakeCur(False, [])) is False)

    # the exemption needs an EMPTY database: any relation outside the system schemas, except the
    # public ledger the tool creates itself, makes it non-throwaway (third review, fix 2)
    c = FakeCur(False, [], has_data=True)
    check("a database holding data is not empty", ml.database_is_empty(c) is False)
    q = c.last
    check("the emptiness test reads pg_catalog for tables, views, sequences in every user schema",
          "pg_catalog.pg_class" in q and "'S'" in q and "'r'" in q and "'v'" in q
          and "information_schema" in q and "to_regclass" not in q)
    check("the emptiness test ignores only public.schema_migrations",
          "n.nspname = 'public' AND c.relname = 'schema_migrations'" in q)
    check("an empty database is empty", ml.database_is_empty(FakeCur(False, [])) is True)

    # scripts/schema_checksums.py --check: CI's guarantee that main's list equals main's files
    tool = HERE.parent / "scripts" / "schema_checksums.py"
    with tempfile.TemporaryDirectory() as t:
        sd = Path(t)
        (sd / "001_a.sql").write_text("SELECT 1;\n")
        (sd / "002_b.sql").write_text("SELECT 2;\n")

        def chk():
            return subprocess.run([sys.executable, str(tool), "--check", "--dir", str(sd)],
                                  capture_output=True, text=True).returncode
        check("schema_checksums --check fails when the list is missing", chk() == 1)
        (sd / mg.CHECKSUMS_NAME).write_text(main_list({"001_a.sql": "SELECT 1;\n"}))
        check("schema_checksums --check fails when a file is not listed", chk() == 1)
        (sd / mg.CHECKSUMS_NAME).write_text(main_list({"001_a.sql": "SELECT 1;\n", "002_b.sql": "SELECT 22;\n"}))
        check("schema_checksums --check fails when a listed fingerprint is wrong", chk() == 1)
        (sd / mg.CHECKSUMS_NAME).write_text(main_list({"001_a.sql": "SELECT 1;\n", "002_b.sql": "SELECT 2;\n"}))
        check("schema_checksums --check passes when the list equals the files", chk() == 0)

    # the exemption's connection test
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

    print("FAILED" if FAILS else "all passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
