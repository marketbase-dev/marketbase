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
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schema"


def _load_guard():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "migration_guard", Path(__file__).resolve().parent / "lib" / "migration_guard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _is_throwaway(url: str) -> bool:
    """CI's own database on the runner: the one target that may take files not yet on main."""
    from urllib.parse import urlparse
    return (urlparse(url).hostname or "") in ("localhost", "127.0.0.1", "::1")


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
    cur.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                     filename text PRIMARY KEY,
                     applied_at timestamptz NOT NULL DEFAULT now())""")
    cur.execute("SELECT filename FROM schema_migrations")
    done = {r[0] for r in cur.fetchall()}

    mg = _load_guard()
    pending = [f for f in files if f.name not in done]
    # Any database that is not the runner's own loopback one takes reviewed files only.
    if pending and not _is_throwaway(url):
        try:
            mg.require_reviewed(pending, mg.reviewed_fingerprints(SCHEMA_DIR))
        except mg.UnreviewedMigration as e:
            return _die(str(e))
    if args.status:
        print(f"applied: {len(done)}  pending: {len(pending)}")
        for f in pending:
            print(f"  pending  {f.name}")
        return 0

    applied = 0
    for f in files:
        if f.name in done:
            continue
        try:
            data = f.read_bytes()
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
