#!/usr/bin/env python3
"""Prove schema/126 (the fingerprint column) on a database, inside ONE transaction that is rolled back.

It shadows the ledger with a temporary table, so the real schema_migrations is never touched.
Proves: 126's SQL adds the column, runs twice without error, changes no existing row, and the
ledger helpers then record and compare fingerprints.

With --probe-empty (CI only: it creates and drops a throwaway database, so it needs CREATEDB) it
also proves, on real Postgres, the test the exemption of tools/apply_schema.py relies on: a fresh
database with only the public ledger is empty; one unrelated table, a view, a sequence or a ledger
in another schema makes it not empty.

Usage:
  python3 scripts/check_migration_guard.py --probe-empty   # MARKETBASE_URL (CI)
  python3 scripts/check_migration_guard.py --url postgresql://...
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("migration_guard", ROOT / "tools" / "lib" / "migration_guard.py")
mg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mg)
spec = importlib.util.spec_from_file_location("migration_guard_local",
                                              ROOT / "tools" / "lib" / "migration_guard_local.py")
ml = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ml)
PROBE_DB = "migration_guard_empty_probe"


def probe_empty(url, check) -> None:
    import psycopg
    from psycopg.conninfo import make_conninfo
    with psycopg.connect(url, autocommit=True) as conn:
        cur = conn.cursor()
        check("the migrated CI database is not empty", ml.database_is_empty(cur) is False)
        cur.execute(f"DROP DATABASE IF EXISTS {PROBE_DB}")
        cur.execute(f"CREATE DATABASE {PROBE_DB}")
    try:
        with psycopg.connect(make_conninfo(url, dbname=PROBE_DB), autocommit=True) as conn:
            cur = conn.cursor()
            cur.execute("CREATE TABLE public.schema_migrations (filename text PRIMARY KEY, "
                        "applied_at timestamptz NOT NULL DEFAULT now())")
            check("probe: unstamped", ml.database_has_identity_table(cur) is False)
            check("probe: a fresh database with only the public ledger is empty", ml.database_is_empty(cur) is True)
            for label, make, drop in (
                    ("a ledger kept in another schema", "CREATE SCHEMA x; CREATE TABLE x.schema_migrations (filename text)",
                     "DROP SCHEMA x CASCADE"),
                    ("one unrelated table with 2 rows", "CREATE TABLE t (id int); INSERT INTO t VALUES (1), (2)",
                     "DROP TABLE t"),
                    ("an empty table in public", "CREATE TABLE t (id int)", "DROP TABLE t"),
                    ("a view", "CREATE VIEW v AS SELECT 1 AS one", "DROP VIEW v"),
                    ("a sequence", "CREATE SEQUENCE s", "DROP SEQUENCE s")):
                cur.execute(make)
                check(f"probe: {label} makes the database not empty", ml.database_is_empty(cur) is False)
                cur.execute(drop)
                check(f"probe: empty again after removing {label}", ml.database_is_empty(cur) is True)
            cur.execute("CREATE TEMP TABLE scratch (id int)")
            check("probe: this session's own temporary table is ignored", ml.database_is_empty(cur) is True)
    finally:
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {PROBE_DB}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url")
    ap.add_argument("--probe-empty", action="store_true",
                    help="CI only: create and drop a throwaway database to test the emptiness check")
    args = ap.parse_args()
    url = args.url or os.environ.get("MARKETBASE_URL")
    if not url:
        print("No database URL: pass --url or set MARKETBASE_URL", file=sys.stderr)
        return 1
    import psycopg
    fails = []

    def check(label, cond):
        print(("ok   " if cond else "FAIL ") + label)
        if not cond:
            fails.append(label)

    sql = (ROOT / "schema" / "126_schema_migrations_fingerprint.sql").read_text(encoding="utf-8")
    with psycopg.connect(url, autocommit=False) as conn:
        cur = conn.cursor()
        # An old-shape ledger, as every client database has today.
        cur.execute("""CREATE TEMP TABLE schema_migrations (
                         filename text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())""")
        cur.execute("INSERT INTO schema_migrations (filename) VALUES ('001_old.sql'), ('002_old.sql')")
        check("old ledger has no fingerprint column", not mg.has_fingerprint_column(cur))
        mg.record_applied(cur, "003_pre126.sql", "ignored")
        cur.execute("SELECT count(*) FROM schema_migrations")
        check("recording before 126 still works", cur.fetchone()[0] == 3)

        cur.execute("SELECT filename, applied_at FROM schema_migrations ORDER BY filename")
        before = cur.fetchall()
        cur.execute(sql)
        cur.execute(sql)   # idempotent on a second run
        check("126 adds the column", mg.has_fingerprint_column(cur))
        cur.execute("SELECT filename, applied_at FROM schema_migrations ORDER BY filename")
        check("126 changes no existing row", cur.fetchall() == before)
        cur.execute("SELECT count(*) FROM schema_migrations WHERE fingerprint IS NOT NULL")
        check("old rows stay unstamped", cur.fetchone()[0] == 0)

        mg.record_applied(cur, "126_x.sql", "abc")
        mg.record_applied(cur, "127_y.sql", "def")
        rep = mg.ledger_report(cur, {"126_x.sql": "abc", "127_y.sql": "CHANGED"})
        check("report: one verified", rep["verified"] == 1)
        check("report: the changed file is a mismatch", rep["mismatch"] == ["127_y.sql"])
        check("report: pre-126 rows are unstamped", rep["unstamped"] == 3)
        conn.rollback()
    if args.probe_empty:
        probe_empty(url, check)
    print("FAILED" if fails else "all passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
