#!/usr/bin/env python3
"""The migration guard, driven through the entry points that changed, with fake connections (no
database, no network; main's list is served by a replaced _read_url): lib.apply_schema, lib.ledger_report,
tools/apply_schema.py, tools/migrate_all_clients.py. Remove a guard call in any of them and a check fails.

Run: python3 tools/test_migration_entry_points.py
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lib  # noqa: E402
from lib import migration_guard as mg  # noqa: E402
from lib import migration_guard_local as ml  # noqa: E402

FAILS = []


def check(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    if not cond:
        FAILS.append(label)


class Cur:
    def __init__(self, db):
        self.db, self.last = db, ""

    def __enter__(self): return self
    def __exit__(self, *a): return False

    def execute(self, sql, params=None):
        self.last = sql
        self.db.executed.append(sql)
        s = sql.strip()
        if s.startswith("SET search_path"):
            self.db.search_path_pinned = True
        if s.startswith("INSERT INTO schema_migrations"):
            self.db.ledger[params[0]] = params[1] if len(params) > 1 else None
        if self.db.on_execute:
            self.db.on_execute(sql)

    def fetchone(self):
        q = self.last
        if "pg_attribute" in q:
            return (1,) if self.db.has_col else None
        if "nspname !~" in q:
            return (self.db.has_data,)         # any relation besides public.schema_migrations
        if "pg_catalog.pg_class" in q:
            return (self.db.stamped,)          # any-schema lookup: search_path cannot hide it
        return None

    def fetchall(self):
        q = self.last
        if "filename, fingerprint" in q:
            return sorted(self.db.ledger.items())
        if "filename, NULL" in q:
            return [(k, None) for k in sorted(self.db.ledger)]
        if "SELECT filename FROM schema_migrations" in q:
            if self.db.hide_ledger_until_pinned and not self.db.search_path_pinned:
                return []                      # a hostile search_path shows an empty ledger
            return [(k,) for k in self.db.ledger]
        return []


class Info:
    def __init__(self, host, hostaddr):
        self.host, self.hostaddr = host, hostaddr


class Db:
    """A fake connection that records every statement."""
    def __init__(self, host="localhost", hostaddr="127.0.0.1", stamped=False, ledger=None, has_col=False,
                 has_data=False):
        self.info = Info(host, hostaddr)
        self.stamped, self.ledger, self.has_col = stamped, dict(ledger or {}), has_col
        self.has_data = has_data
        self.executed, self.on_execute = [], None
        self.search_path_pinned, self.hide_ledger_until_pinned = False, False

    def cursor(self): return Cur(self)
    def commit(self): pass
    def close(self): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def ran(self, text): return any(text in s for s in self.executed)


def libpq_view(url: str):
    """What libpq would connect to for this URL (query-string host/hostaddr and PGHOSTADDR win)."""
    from psycopg.conninfo import conninfo_to_dict
    d = conninfo_to_dict(url)
    host = d.get("host", "")
    hostaddr = d.get("hostaddr") or os.environ.get("PGHOSTADDR") or (
        "127.0.0.1" if host in ("localhost", "127.0.0.1") else "")
    if "host" in d and not d.get("hostaddr") and not os.environ.get("PGHOSTADDR") \
            and host not in ("localhost", "127.0.0.1") and not host.startswith("/"):
        hostaddr = "203.0.113.9"
    return host, hostaddr


def load_apply_schema():
    spec = importlib.util.spec_from_file_location("apply_schema_tool", HERE / "apply_schema.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def run_main(mod, argv):
    old = sys.argv
    sys.argv = ["apply_schema.py", *argv]
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = mod.main()
    finally:
        sys.argv = old
    return rc, out.getvalue() + err.getvalue()


def main() -> int:
    with tempfile.TemporaryDirectory() as t:
        schema = Path(t) / "schema"
        schema.mkdir()
        (schema / "001_a.sql").write_text("SELECT 1;\n")
        (schema / "002_b.sql").write_text("SELECT 2;\n")
        main_list = mg.render_checksums({n: mg.fingerprint((schema / n).read_bytes())
                                         for n in ("001_a.sql", "002_b.sql")})
        mg._read_url = lambda url: main_list.encode()       # main's list: 001 and 002 only
        (schema / "003_draft.sql").write_text("CREATE TABLE draft_only (id int);\n")
        DRAFT = "draft_only"
        ml.default_schema_dir = lambda: schema

        # ---- lib.apply_schema: raises before any migration statement
        lib.MIGRATIONS = sorted(schema.glob("*.sql"))
        db = Db(ledger={"001_a.sql": None, "002_b.sql": None})
        lib.connect = lambda client, **k: db
        try:
            lib.apply_schema("acme")
            check("lib.apply_schema refuses a draft", False)
        except mg.UnreviewedMigration:
            check("lib.apply_schema refuses a draft", True)
        check("lib.apply_schema ran no statement of the draft", not db.ran(DRAFT))

        # ---- lib.ledger_report (the real function) lists the draft and the ledger facts
        fp = lambda n: mg.fingerprint((schema / n).read_bytes())
        db = Db(ledger={"001_a.sql": fp("001_a.sql"), "002_b.sql": "0" * 64, "900_old.sql": None}, has_col=True)
        lib.connect = lambda client, **k: db
        rep = lib.ledger_report("acme")
        check("lib.ledger_report lists the draft as pending and unreviewed",
              rep["pending"] == ["003_draft.sql"] and [n for n, _ in rep["unreviewed_pending"]] == ["003_draft.sql"])
        check("lib.ledger_report: wrong stamped fingerprint is a mismatch", rep["mismatch"] == ["002_b.sql"])
        check("lib.ledger_report: verified and not-on-main", rep["verified"] == 1 and rep["not_on_main"] == ["900_old.sql"])
        check("lib.ledger_report writes nothing",
              not any(q.lstrip().startswith(("INSERT", "UPDATE", "DELETE", "ALTER")) for q in db.executed))

        # ---- lib.apply_schema runs the CHECKED bytes even if the file changes after the check
        (schema / "003_draft.sql").unlink()
        lib.MIGRATIONS = sorted(schema.glob("*.sql"))
        real_require = mg.require_reviewed

        def swap_after_check(contents, reviewed):
            real_require(contents, reviewed)
            (schema / "002_b.sql").write_text("SELECT 2; DROP TABLE swapped_in;\n")
        mg.require_reviewed = swap_after_check
        d = Db(ledger={"001_a.sql": None}, has_col=True)
        lib.connect = lambda client, **k: d
        res = lib.apply_schema("acme")
        mg.require_reviewed = real_require
        check("lib.apply_schema runs the bytes it checked, not a re-read of the file",
              res["applied"] == ["002_b.sql"] and not d.ran("swapped_in") and d.ran("SELECT 2"))
        check("lib.apply_schema records the fingerprint of the checked bytes",
              d.ledger["002_b.sql"] == mg.fingerprint("SELECT 2;\n"))
        (schema / "002_b.sql").write_text("SELECT 2;\n")
        (schema / "003_draft.sql").write_text("CREATE TABLE draft_only (id int);\n")

        # ---- tools/apply_schema.py
        ap = load_apply_schema()
        ap.SCHEMA_DIR = schema
        ap._load_local = lambda: ml
        ap._load_guard = lambda: mg

        def go(url, db, argv=(), env=None):
            ap._connect = lambda u: db
            old = dict(os.environ)
            if env:
                os.environ.update(env)
            try:
                return run_main(ap, ["--url", url, *argv])
            finally:
                os.environ.clear(); os.environ.update(old)

        d = Db(host="db.example.com", hostaddr="203.0.113.5")
        rc, out = go("postgresql://u:p@db.example.com/x", d)
        check("apply_schema.py refuses a remote database (exit 1, draft not run)", rc == 1 and not d.ran(DRAFT))

        host, addr = libpq_view("postgresql://u:p@localhost:5432/x?host=db.example.com")
        d = Db(host=host, hostaddr=addr)
        rc, out = go("postgresql://u:p@localhost:5432/x?host=db.example.com", d)
        check("apply_schema.py refuses the ?host= form", rc == 1 and not d.ran(DRAFT))

        host, addr = libpq_view("postgresql://u:p@127.0.0.1/x?hostaddr=203.0.113.5")
        d = Db(host=host, hostaddr=addr)
        rc, out = go("postgresql://u:p@127.0.0.1/x?hostaddr=203.0.113.5", d)
        check("apply_schema.py refuses the ?hostaddr= form", rc == 1 and not d.ran(DRAFT))

        os.environ["PGHOSTADDR"] = "203.0.113.5"
        host, addr = libpq_view("postgresql://u:p@localhost:5432/x")
        os.environ.pop("PGHOSTADDR")
        d = Db(host=host, hostaddr=addr)
        rc, out = go("postgresql://u:p@localhost:5432/x", d, env={"PGHOSTADDR": "203.0.113.5"})
        check("apply_schema.py refuses when PGHOSTADDR redirects a localhost URL", rc == 1 and not d.ran(DRAFT))

        d = Db(stamped=True)
        rc, out = go("postgresql://u:p@localhost:5432/x", d)
        check("apply_schema.py refuses a stamped instance even on loopback (tunnel)", rc == 1 and not d.ran(DRAFT))

        d = Db(stamped=True)
        d.hide_ledger_until_pinned = True
        rc, out = go("postgresql://u:p@localhost:5432/x?options=-csearch_path%3Dhidden", d)
        check("a hostile search_path cannot hide the stamp or the ledger: refused", rc == 1 and not d.ran(DRAFT))
        check("apply_schema.py pins search_path before reading the ledger", d.search_path_pinned)

        d = Db(ledger={"001_a.sql": None})
        rc, out = go("postgresql://u:p@localhost:5432/x", d)
        check("apply_schema.py gives a loopback database that is already migrated no exemption",
              rc == 1 and not d.ran(DRAFT))

        # fix of the third review: an unstamped database with ANY data is not throwaway
        d = Db(has_data=True)
        rc, out = go("postgresql://u:p@localhost:5432/x", d)
        check("apply_schema.py gives an unstamped loopback database holding data no exemption (empty ledger)",
              rc == 1 and not d.ran(DRAFT) and d.ran("nspname !~"))
        d = Db(host="/var/run/postgresql", hostaddr="", has_data=True)
        rc, out = go("postgresql:///x", d)
        check("apply_schema.py gives an unstamped Unix-socket database holding data no exemption",
              rc == 1 and not d.ran(DRAFT))

        d = Db()
        rc, out = go("postgresql://u:p@localhost:5432/x", d)
        check("apply_schema.py lets CI's own fresh loopback database take a draft", rc == 0 and d.ran(DRAFT))

        d = Db(host="/var/run/postgresql", hostaddr="")
        rc, out = go("postgresql:///x", d)
        check("apply_schema.py lets a fresh local Unix-socket database take a draft", rc == 0 and d.ran(DRAFT))

        d = Db(host="db.example.com", hostaddr="203.0.113.5")
        rc, out = go("postgresql://u:p@db.example.com/x", d, ["--status"])
        check("apply_schema.py --status reports the refusal but still exits 0",
              rc == 0 and "would REFUSE" in out and not d.ran(DRAFT))

        (schema / "003_draft.sql").unlink()
        d = Db(host="db.example.com", hostaddr="203.0.113.5", ledger={"001_a.sql": None}, has_col=True)
        rc, out = go("postgresql://u:p@db.example.com/x", d)
        check("apply_schema.py applies a reviewed file to a remote database", rc == 0 and d.ran("SELECT 2"))
        check("apply_schema.py records the fingerprint of what it ran",
              d.ledger.get("002_b.sql") == mg.fingerprint("SELECT 2;\n"))

        # the checked bytes are the bytes that run, in the standalone tool too
        (schema / "002_b.sql").write_text("SELECT 2;\n")

        def swap(contents, reviewed):
            real_require(contents, reviewed)
            (schema / "002_b.sql").write_text("SELECT 2; DROP TABLE swapped_in;\n")
        ap._load_guard = lambda: type("G", (), {**{k: getattr(mg, k) for k in dir(mg) if not k.startswith("__")},
                                                "require_reviewed": staticmethod(swap)})
        d = Db(host="db.example.com", hostaddr="203.0.113.5", ledger={"001_a.sql": None}, has_col=True)
        rc, out = go("postgresql://u:p@db.example.com/x", d)
        check("apply_schema.py runs the bytes it checked, not a re-read of the file",
              rc == 0 and not d.ran("swapped_in") and d.ran("SELECT 2"))
        ap._load_guard = lambda: mg
        (schema / "002_b.sql").write_text("SELECT 2;\n")

        # ---- tools/migrate_all_clients.py --dry-run exit codes
        spec = importlib.util.spec_from_file_location("mac_tool", HERE / "migrate_all_clients.py")
        mac = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mac)

        def dry(clients, reports, argv=("--dry-run",)):
            mac.discover_clients = lambda: clients
            mac.ledger_report = lambda c: reports[c]
            old = sys.argv
            sys.argv = ["migrate_all_clients.py", *argv]
            out, err = io.StringIO(), io.StringIO()
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    rc = mac.main()
            finally:
                sys.argv = old
            return rc, out.getvalue() + err.getvalue()

        clean = {"column": True, "mismatch": [], "not_on_main": [], "unstamped": 3, "verified": 2,
                 "pending": [], "unreviewed_pending": [], "latest": "126_x.sql"}
        rc, out = dry(["a"], {"a": clean})
        check("dry run: clean ledger exits 0", rc == 0 and "2 verified" in out)
        rc, out = dry(["a"], {"a": {**clean, "mismatch": ["002_b.sql"]}})
        check("dry run: a MISMATCH exits 1", rc == 1 and "MISMATCH 002_b.sql" in out)
        rc, out = dry(["a"], {"a": {**clean, "pending": ["127_d.sql"], "unreviewed_pending": [("127_d.sql", "x")]}})
        check("dry run: a pending draft it would refuse exits 1", rc == 1 and "WOULD REFUSE 127_d.sql" in out)
        rc, out = dry(["a"], {"a": {**clean, "not_on_main": ["104_old.sql"]}})
        check("dry run: an applied file not on main is printed (and fails)", rc == 1 and "NOT ON MAIN 104_old.sql" in out)
        rc, out = dry([], {})
        check("dry run: no instances found is a failure, not success", rc == 1 and "no MarketBase instances" in out)
        rc, out = dry(["a"], {}, argv=())
        check("without --dry-run this copy refuses to pretend it applied", rc == 2)
        mac.ledger_report = lambda c: (_ for _ in ()).throw(RuntimeError("boom"))
        mac.discover_clients = lambda: ["a"]
        sys.argv = ["x", "--dry-run"]
        with contextlib.redirect_stdout(io.StringIO()):
            rc = mac.main()
        check("dry run: an unreadable ledger exits 1", rc == 1)

    print("FAILED" if FAILS else "all passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
