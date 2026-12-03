#!/usr/bin/env python3
"""Check the `supported` kind and the `attempted:` flag on lead_introductions (110), on SYNTHETIC people
(invented names, numbers on the reserved 555-01xx range), inside ONE transaction that is always rolled back.

Proves that:
  - record_introduction accepts kind supported, needs --to-operator, refuses --to, and rerunning writes nothing;
  - a supported row is in v_lead_supporters (supporter, person, operator, purpose) and is NEVER in v_lead_referrers,
    even when the same two people also have an introduced row;
  - a purpose starting 'attempted:' keeps a row out of v_lead_referrers and puts it in v_lead_introduction_attempts,
    while the converting introduction of the same person stays the referrer;
  - the kind check still refuses an unknown kind, and the database refuses a supported row without an operator;
  - infer_referrers.py has no code path that writes kind supported;
  - `list` and `amend` work on a supported row.

Usage:
  python3 scripts/check_supported_links.py                 # MARKETBASE_URL (CI)
  python3 scripts/check_supported_links.py --url postgresql://...
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import record_introduction as RI  # noqa: E402

FAILS: list[str] = []
TOTAL = 0


def check(name, cond, detail=""):
    global TOTAL
    TOTAL += 1
    if not cond:
        FAILS.append(f"{name} {detail}".strip())


class NoCommit:
    """record_introduction commits; keep everything in the one transaction we roll back."""

    def __init__(self, conn):
        self._c = conn

    def cursor(self, *a, **k):
        return self._c.cursor(*a, **k)

    def commit(self):
        pass

    def rollback(self):
        pass

    def __getattr__(self, n):
        return getattr(self._c, n)


def lead(cur, name, url):
    cur.execute("INSERT INTO leads (name, linkedin_url) VALUES (%s, %s) RETURNING id::text", (name, url))
    return cur.fetchone()[0]


def args(**kw):
    base = dict(client="x", kind="introduced", by=None, whom=None, to=None, to_operator=None, for_collective=None,
                purpose=None, on=None, source="test", note=None, create=False)
    base.update(kw)
    return SimpleNamespace(**base)


def exits(fn, *a):
    try:
        fn(*a)
    except SystemExit as e:
        return str(e.code) if e.code not in (0, None) else None
    return None


def run(conn):
    cur = conn.cursor()
    N = NoCommit(conn)
    cur.execute("""INSERT INTO outbound_operators (display_name, channel, channel_identifier, unipile_account_id, is_active, email)
                   VALUES ('Test Operator', 'gmail', 'op@example.test', 'acct-mail', true, 'op@example.test')""")
    u = lambda s: f"https://www.linkedin.com/in/{s}-supported-test"  # noqa: E731
    sam = lead(cur, "Sam Supporter", u("sam"))
    pat = lead(cur, "Pat Prospect", u("pat"))
    rae = lead(cur, "Rae Referrer", u("rae"))
    tom = lead(cur, "Tom Tried", u("tom"))
    n_before = cur.execute("SELECT count(*) FROM lead_introductions").fetchone()[0]

    # supported: needs an operator, refuses --to
    check("supported without an operator is refused",
          exits(RI.cmd_add, N, args(kind="supported", by=u("sam"), whom=u("pat"))) is not None)
    check("supported with --to is refused",
          exits(RI.cmd_add, N, args(kind="supported", by=u("sam"), whom=u("pat"), to=u("rae"), to_operator="Test Operator")) is not None)
    check("supported to an unknown operator is refused",
          exits(RI.cmd_add, N, args(kind="supported", by=u("sam"), whom=u("pat"), to_operator="Nobody")) is not None)
    check("the refusals wrote nothing", cur.execute("SELECT count(*) FROM lead_introductions").fetchone()[0] == n_before)

    kw = dict(kind="supported", by=u("sam"), whom=u("pat"), to_operator="Test Operator", purpose="deal support",
              source="test (chat, 2026-01-01)", note="helped with the deal")
    check("supported is recorded", exits(RI.cmd_add, N, args(**kw)) is None)
    check("recording it again writes nothing", exits(RI.cmd_add, N, args(**kw)) is None
          and cur.execute("SELECT count(*) FROM lead_introductions WHERE kind = 'supported'").fetchone()[0] == 1)

    cur.execute("SELECT supporter_lead_id::text, person_lead_id::text, operator, purpose, supporter_name, person_name FROM v_lead_supporters")
    rows = cur.fetchall()
    check("v_lead_supporters has the one row", rows == [(sam, pat, "Test Operator", "deal support", "Sam Supporter", "Pat Prospect")], str(rows))
    check("a supported row is not a referrer", cur.execute("SELECT count(*) FROM v_lead_referrers").fetchone()[0] == 0)

    # the same pair also has a real introduction: the supporter is then a referrer only through that row
    check("introduced is recorded", exits(RI.cmd_add, N, args(kind="introduced", by=u("sam"), whom=u("pat"), to_operator="Test Operator",
                                                              source="test (chat, 2026-01-02)")) is None)
    cur.execute("SELECT referrer_lead_id::text, directness FROM v_lead_referrers WHERE person_lead_id = %s", (pat,))
    check("only the introduced row is a referrer row", cur.fetchall() == [(sam, "direct")])
    check("and the supporter row is still a supporter",
          cur.execute("SELECT count(*) FROM v_lead_supporters WHERE person_lead_id = %s", (pat,)).fetchone()[0] == 1)

    # attempted: not the converting referrer
    check("an attempt is recorded", exits(RI.cmd_add, N, args(kind="introduced", by=u("tom"), whom=u("pat"), to_operator="Test Operator",
                                                              purpose="attempted: did not convert", source="test (chat, 2026-01-03)")) is None)
    check("a later converting introduction is recorded", exits(RI.cmd_add, N, args(kind="introduced", by=u("rae"), whom=u("pat"),
                                                                                   to_operator="Test Operator", source="test (chat, 2026-01-04)")) is None)
    cur.execute("SELECT referrer_name FROM v_lead_referrers WHERE person_lead_id = %s ORDER BY 1", (pat,))
    check("the attempt is not a referrer", cur.fetchall() == [("Rae Referrer",), ("Sam Supporter",)])
    cur.execute("SELECT referrer_name, person_name FROM v_lead_introduction_attempts")
    check("the attempt is listed as an attempt", cur.fetchall() == [("Tom Tried", "Pat Prospect")])
    check("the attempt is still an introduction row",
          cur.execute("SELECT count(*) FROM v_lead_introductions WHERE by_lead_id = %s AND kind = 'introduced'", (tom,)).fetchone()[0] == 1)

    # list and amend
    check("list works on supported rows", exits(RI.cmd_list, N, SimpleNamespace(client="x", person=u("sam"))) is None)
    cur.execute("SELECT id::text FROM lead_introductions WHERE kind = 'supported'")
    sid = cur.fetchone()[0]
    check("amend works on a supported row", exits(RI.cmd_amend, N, SimpleNamespace(
        client="x", id=sid, for_collective=None, purpose="deal support (renewal)", to_operator=None, on="2026-01-05", note=None,
        source="test (chat, 2026-01-06)")) is None)
    cur.execute("SELECT purpose, happened_on::text FROM v_lead_supporters WHERE id = %s", (sid,))
    check("the amendment reads back", cur.fetchone() == ("deal support (renewal)", "2026-01-05"))

    # the database's own checks
    cur.execute("SAVEPOINT s")
    try:
        cur.execute("""INSERT INTO lead_introductions (kind, by_kind, by_value, whom_kind, whom_value, source)
                       SELECT 'bogus', kind, value, kind, value || 'x', 'test' FROM lead_identities LIMIT 1""")
        refused = False
    except Exception:
        refused = True
    cur.execute("ROLLBACK TO SAVEPOINT s")
    check("an unknown kind is refused by the database", refused)
    cur.execute("SAVEPOINT s")
    try:
        cur.execute("""INSERT INTO lead_introductions (kind, by_kind, by_value, whom_kind, whom_value, source)
                       SELECT 'supported', kind, value, kind, value || 'x', 'test' FROM lead_identities LIMIT 1""")
        refused = False
    except Exception:
        refused = True
    cur.execute("ROLLBACK TO SAVEPOINT s")
    check("the database refuses a supported row with no operator", refused)

    # the inference tool never writes it
    src = (ROOT / "tools" / "infer_referrers.py").read_text()
    check("infer_referrers has no supported path", "supported" not in src)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("MARKETBASE_URL"))
    a = ap.parse_args()
    if not a.url:
        sys.exit("pass --url or set MARKETBASE_URL")
    import psycopg
    with psycopg.connect(a.url) as conn:
        try:
            run(conn)
        finally:
            conn.rollback()
    if FAILS:
        print("FAIL\n  " + "\n  ".join(FAILS))
        return 1
    print(f"ok: {TOTAL} checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
