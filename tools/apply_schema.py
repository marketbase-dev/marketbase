#!/usr/bin/env python3
"""Apply MarketBase migrations, skipping any already recorded.

This is the supported way to bring a database up to date. It records each
applied file in `schema_migrations` and never re-runs one.

    python3 tools/apply_schema.py                     # uses MARKETBASE_URL
    python3 tools/apply_schema.py --instance acme
    python3 tools/apply_schema.py --url postgresql://...
    python3 tools/apply_schema.py --status            # report without applying

Exit code is 0 on success, 1 on failure. Applying twice is a no-op, which CI
asserts on every push.

Only reviewed files are applied: each pending file must match the file of the same name on main
(main's schema/checksums.txt, read over verified HTTPS), or the run is refused before any statement.
The one exemption is a THROWAWAY database on this machine: the live connection is a Unix socket or
loopback, no db_identity table exists in any schema, the ledger was EMPTY before this run, and the
database holds no other table, view or sequence at all (CI's fresh database). A database with any
data, or with its ledger in another schema, gets no exemption.
--status never refuses: it reports what a real run would refuse, and exits 0 as before.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schema"


def _load(name: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / "lib" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_guard():
    return _load("migration_guard")


def _load_local():
    return _load("migration_guard_local")


def _connect(url: str):
    try:
        import psycopg
        return psycopg.connect(url, autocommit=True)
    except ImportError:
        pass
    try:
        import psycopg2
        c = psycopg2.connect(url); c.autocommit = True
        return c
    except ImportError:
        sys.exit("Need psycopg (pip install 'psycopg[binary]') or psycopg2.")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", help="Postgres URL. Overrides every other source.")
    ap.add_argument("--instance", help="Named MarketBase instance.")
    ap.add_argument("--status", action="store_true", help="Report state, apply nothing.")
    args = ap.parse_args()

    url = args.url or os.environ.get("MARKETBASE_URL")
    if not url:
        try:
            from lib import secrets, instances
            url = secrets.database_url(instances.resolve(args.instance))
        except Exception as e:
            return _die(f"No database URL. Pass --url, set MARKETBASE_URL, "
                        f"or configure an instance.\n({e})")

    files = sorted(p for p in SCHEMA_DIR.glob("*.sql"))
    if not files:
        return _die(f"No migrations found in {SCHEMA_DIR}")

    conn = _connect(url)
    cur = conn.cursor()
    # A search_path from the URL options or PGOPTIONS must not decide which ledger we read.
    cur.execute("SET search_path TO public")
    cur.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                     filename text PRIMARY KEY,
                     applied_at timestamptz NOT NULL DEFAULT now())""")
    cur.execute("SELECT filename FROM schema_migrations")
    done = {r[0] for r in cur.fetchall()}

    mg, ml = _load_guard(), _load_local()
    pending = [f for f in files if f.name not in done]
    contents = mg.read_files(pending)       # read once: the bytes checked are the bytes run
    refusal = None
    if contents:
        # The exemption is decided from the LIVE connection and the database itself, never the URL.
        if (not done and ml.connection_is_local(conn)
                and not ml.database_has_identity_table(cur)
                and ml.database_is_empty(cur)):
            pass
        else:
            try:
                mg.require_reviewed(contents, mg.reviewed_fingerprints())
            except mg.UnreviewedMigration as e:
                refusal = str(e)
    if args.status:
        print(f"applied: {len(done)}  pending: {len(pending)}")
        for f in pending:
            print(f"  pending  {f.name}")
        if refusal:
            print(f"a real run would REFUSE:\n{refusal}")
        return 0
    if refusal:
        return _die(refusal)

    applied = 0
    for f in files:
        if f.name in done:
            continue
        try:
            data = contents[f.name]
            cur.execute(data.decode("utf-8"))
            mg.record_applied(cur, f.name, mg.fingerprint(data))
            applied += 1
            print(f"  applied  {f.name}")
        except Exception as e:
            return _die(f"{f.name} failed: {e}")

    print(f"applied {applied}, skipped {len(files) - applied}")
    # Machine-readable, so CI can assert the second run is a no-op.
    print(f"MARKETBASE_APPLIED={applied}")
    return 0


def _die(msg: str) -> int:
    print(msg, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
