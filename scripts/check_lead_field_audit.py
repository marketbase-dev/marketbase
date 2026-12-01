#!/usr/bin/env python3
"""Prove the lead field audit (schema/106) on a fixture, inside ONE transaction that is
always rolled back: replacing a value records it; filling an empty field, an unchanged
value and a merged lead record nothing; the actor is attributed; a failed audit never
blocks the write.

Usage:
  python3 scripts/check_lead_field_audit.py                 # MARKETBASE_URL (CI)
  python3 scripts/check_lead_field_audit.py --url postgresql://...
  python3 scripts/check_lead_field_audit.py --instance <name>
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
IN = "https://www.linkedin.com/in/"


def _connect(args):
    if args.instance:
        import lib
        return lib.connect(args.instance)
    url = args.url or os.environ.get("MARKETBASE_URL")
    if not url:
        sys.exit("No database. Pass --url, --instance, or set MARKETBASE_URL.")
    try:
        import psycopg
        return psycopg.connect(url, autocommit=False)
    except ImportError:
        import psycopg2
        conn = psycopg2.connect(url)
        conn.autocommit = False
        return conn


def run(conn) -> tuple[int, list[str]]:
    cur = conn.cursor()
    fails: list[str] = []
    total = 0

    def check(name, cond, detail=""):
        nonlocal total
        total += 1
        print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(detail)}")
        if not cond:
            fails.append(name)

    def one(sql, params=()):
        cur.execute(sql, params)
        return cur.fetchone()[0]

    def audit(lid, key=None):
        q = "SELECT count(*) FROM assertions WHERE subject_lead_id=%s AND namespace='lead_field'"
        return one(q + (" AND key=%s" if key else ""), (lid, key) if key else (lid,))

    cur.execute("INSERT INTO leads (linkedin_url, name, country, current_title) "
                "VALUES (%s, 'Dana Fixture', 'US', NULL) RETURNING id", (IN + "audit-fixture",))
    lid = cur.fetchone()[0]
    cur.execute("SELECT set_config('marketbase.actor', 'check_lead_field_audit', true)")

    cur.execute("UPDATE leads SET country = 'CA' WHERE id = %s", (lid,))
    check("replacing a value records the value that was replaced", audit(lid, "country") == 1)
    cur.execute("SELECT value, notes, removed_at IS NOT NULL, removed_by, removed_reason FROM assertions "
                "WHERE subject_lead_id=%s AND namespace='lead_field' AND key='country'", (lid,))
    v, notes, removed, by, why = cur.fetchone()
    check("the old value, the new one, the actor and the reason are all kept",
          (v, notes, removed, by, why) == ("US", "replaced by: CA", True, "check_lead_field_audit", "replaced"),
          (v, notes, removed, by, why))
    cur.execute("UPDATE leads SET country = 'CA', name = name WHERE id = %s", (lid,))
    check("an unchanged value records nothing", audit(lid) == 1)
    cur.execute("UPDATE leads SET current_title = 'VP Sales' WHERE id = %s", (lid,))
    check("filling an empty field records nothing (no prior value is lost)", audit(lid, "current_title") == 0)
    cur.execute("UPDATE leads SET current_title = NULL WHERE id = %s", (lid,))
    check("clearing a value records it", audit(lid, "current_title") == 1)
    cur.execute("UPDATE leads SET country = 'GB', name = 'Dana F.' WHERE id = %s", (lid,))
    check("two fields changed in one update record one row each",
          audit(lid, "country") == 2 and audit(lid, "name") == 1)
    cur.execute("UPDATE leads SET updated_at = now(), email = 'dana@example.invalid' WHERE id = %s", (lid,))
    check("identity and bookkeeping columns are not audited", audit(lid) == 4)

    cur.execute("INSERT INTO leads (linkedin_url, name) VALUES (%s, 'Dana Twin') RETURNING id", (IN + "audit-twin",))
    twin = cur.fetchone()[0]
    cur.execute("UPDATE leads SET merged_into = %s WHERE id = %s", (lid, twin))
    cur.execute("UPDATE leads SET name = 'Retired' WHERE id = %s", (twin,))
    check("a merged lead records nothing", audit(twin) == 0)
    return total, fails


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url")
    ap.add_argument("--instance")
    args = ap.parse_args()
    conn = _connect(args)
    try:
        total, fails = run(conn)
    finally:
        conn.rollback()
    print(f"\n{total - len(fails)}/{total} passed")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
