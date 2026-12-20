#!/usr/bin/env python3
"""The migration guard, driven through the three entry points that changed, with fake connections
(no database, no network): lib.apply_schema, tools/apply_schema.py, tools/migrate_all_clients.py.
Delete a guard call in any of them and a check here fails.

Run: python3 tools/test_migration_entry_points.py
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_migration_guard as tg  # noqa: E402  (git world helpers)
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
        if sql.lstrip().startswith("INSERT INTO schema_migrations"):
            self.db.ledger[params[0]] = params[1] if len(params) > 1 else None

    def fetchone(self):
        q = self.last
        if "pg_attribute" in q:
            return (1,) if self.db.has_col else None
        if "to_regclass('db_identity')" in q:
            return (self.db.identity_rows is not None,)
        if "count(*) FROM db_identity" in q:
            return (self.db.identity_rows or 0,)
        return None

    def fetchall(self):
        if "SELECT filename FROM schema_migrations" in self.last:
            return [(k,) for k in self.db.ledger]
        return []


class Info:
    def __init__(self, host, hostaddr):
        self.host, self.hostaddr = host, hostaddr


class Db:
    """A fake connection that records every statement."""
    def __init__(self, host="localhost", hostaddr="127.0.0.1", identity_rows=None, ledger=None):
        self.info = Info(host, hostaddr)
        self.identity_rows, self.ledger, self.has_col = identity_rows, dict(ledger or {}), False
        self.executed = []

    def cursor(self): return Cur(self)
    def commit(self): pass
    def close(self): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False

    def ran(self, text):
        return any(text in s for s in self.executed)


def libpq_view(url: str):
    """What libpq would connect to for this URL (query-string host/hostaddr and PGHOSTADDR win)."""
    from psycopg.conninfo import conninfo_to_dict
    d = conninfo_to_dict(url)
    host = d.get("host", "")
    hostaddr = d.get("hostaddr") or os.environ.get("PGHOSTADDR") or (
        "127.0.0.1" if host in ("localhost", "127.0.0.1") else "")
    if "host" in d and not d.get("hostaddr") and not os.environ.get("PGHOSTADDR") and host not in ("localhost", "127.0.0.1") and not host.startswith("/"):
        hostaddr = "203.0.113.9"          # a remote name resolves to a remote address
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
    mg.ORIGIN_PATTERN = re.compile(r".*origin\.git$")
    with tempfile.TemporaryDirectory() as t:
        work = tg.make_world(Path(t))
        schema = work / "schema"
        (schema / "003_draft.sql").write_text("CREATE TABLE draft_only (id int);\n")   # on disk, not on main
        DRAFT = "draft_only"
        ml.default_schema_dir = lambda: schema      # the guard's own path, for lib.* and the tool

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
        (schema / "003_draft.sql").unlink()
        lib.MIGRATIONS = sorted(schema.glob("*.sql"))
        db2 = Db(ledger={"001_a.sql": None})
        lib.connect = lambda client, **k: db2
        res = lib.apply_schema("acme")
        check("lib.apply_schema applies a reviewed file and records its fingerprint",
              res["applied"] == ["002_b.sql"] and db2.ledger.get("002_b.sql") is None)   # no column yet: name only
        db2.has_col = True
        db3 = Db(ledger={"001_a.sql": None}); db3.has_col = True
        lib.connect = lambda client, **k: db3
        lib.apply_schema("acme")
        check("lib.apply_schema stores the fingerprint once the column exists",
              db3.ledger.get("002_b.sql") == mg.fingerprint((schema / "002_b.sql").read_bytes()))
        (schema / "003_draft.sql").write_text("CREATE TABLE draft_only (id int);\n")

        # ---- tools/apply_schema.py
        ap = load_apply_schema()
        ap.SCHEMA_DIR = schema
        ap._load_local = lambda: ml
        ap._load_guard = lambda: mg      # share the guard module whose origin pattern the test set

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

        env = {"PGHOSTADDR": "203.0.113.5"}
        os.environ["PGHOSTADDR"] = "203.0.113.5"
        host, addr = libpq_view("postgresql://u:p@localhost:5432/x")
        os.environ.pop("PGHOSTADDR")
        d = Db(host=host, hostaddr=addr)
        rc, out = go("postgresql://u:p@localhost:5432/x", d, env=env)
        check("apply_schema.py refuses when PGHOSTADDR redirects a localhost URL", rc == 1 and not d.ran(DRAFT))

        d = Db(identity_rows=1)
        rc, out = go("postgresql://u:p@localhost:5432/x", d)
        check("apply_schema.py refuses a stamped instance even on loopback (tunnel)", rc == 1 and not d.ran(DRAFT))

        d = Db()
        rc, out = go("postgresql://u:p@localhost:5432/x", d)
        check("apply_schema.py lets CI's own loopback database take a draft", rc == 0 and d.ran(DRAFT))

        d = Db(host="/var/run/postgresql", hostaddr="")
        rc, out = go("postgresql:///x", d)
        check("apply_schema.py lets a local Unix-socket database take a draft", rc == 0 and d.ran(DRAFT))

        d = Db(host="db.example.com", hostaddr="203.0.113.5")
        rc, out = go("postgresql://u:p@db.example.com/x", d, ["--status"])
        check("apply_schema.py --status reports the refusal but still exits 0",
              rc == 0 and "would REFUSE" in out and not d.ran(DRAFT))

        (schema / "003_draft.sql").unlink()
        d = Db(host="db.example.com", hostaddr="203.0.113.5", ledger={"001_a.sql": None})
        rc, out = go("postgresql://u:p@db.example.com/x", d)
        check("apply_schema.py applies a reviewed file to a remote database", rc == 0 and d.ran("SELECT 2"))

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
