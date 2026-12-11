#!/usr/bin/env python3
"""Re-derive every stored `phone` identity from what the person typed, with the rules in lib/phones.py, and repair
the ones the old importer got wrong (it stripped everything but digits and put "+" in front, so "917-363-5218" was
stored as "+9173635218", a US number missing its "1").

For each identity whose corrected number differs from the stored one:
  * the corrected number is free        -> the identity's value is changed in place (by id)
  * the lead already has it             -> the wrong identity is deleted (by id)
  * another lead already owns it        -> the wrong identity is deleted (by id) and the corrected number is claimed
                                           through lead_identity_claim(), which records the duplicate pair
  * either way an assertion identity/phone_obsolete is written on the lead: value = the wrong number, notes = the
    corrected one and why. That is the record that the old number is obsolete.
Only identities whose stored value can be derived from the raw text of one of the lead's sources are touched; WhatsApp
identities are never touched. Dry run unless --write. Every write is keyed by id with its row count asserted.

  python3 tools/fix_phone_identities.py --client "Acme"            # dry run
  python3 tools/fix_phone_identities.py --client "Acme" --write --decided-by "Dana"
"""
from __future__ import annotations

import argparse
import collections
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import connect  # noqa: E402
from lib.phones import typed_phone  # noqa: E402
import sync_collectives as sc  # noqa: E402

TOOL = "fix_phone_identities.py"
OLD_RULE = lambda v: (lambda d: f"+{d}" if 7 <= len(d) <= 15 else None)(re.sub(r"\D", "", str(v or "")))  # noqa: E731


def raw_numbers(cur) -> dict[str, set[str]]:
    """lead id -> every phone text the lead gave in an event form."""
    out = collections.defaultdict(set)
    for stype, cfg in sc.EVENT_SOURCES.items():
        cur.execute("SELECT lead_id::text, raw_data->>%s FROM lead_sources WHERE source_type = %s AND raw_data->>%s IS NOT NULL",
                    (cfg["phone"], stype, cfg["phone"]))
        for lid, text in cur.fetchall():
            out[lid].add(text)
    return out


def plan(cur) -> tuple[list[tuple], collections.Counter]:
    raw = raw_numbers(cur)
    cur.execute("""SELECT i.id::text, i.lead_id::text, i.value FROM lead_identities i JOIN leads l ON l.id = i.lead_id
                    WHERE i.kind = 'phone' AND l.merged_into IS NULL""")
    todo, skipped = [], collections.Counter()
    for iid, lid, old in cur.fetchall():
        corrected = {typed_phone(t) for t in raw.get(lid, ()) if OLD_RULE(t) == old}
        if not corrected:
            skipped["stored value not derivable from the raw text: kept"] += 1
        elif len(corrected) != 1:
            skipped["raw texts disagree: kept"] += 1
        elif (new := next(iter(corrected))) == old:
            skipped["already right"] += 1
        else:
            todo.append((iid, lid, old, new))
    return todo, skipped


def apply(cur, todo: list[tuple], decided_by: str) -> collections.Counter:
    out = collections.Counter()
    for iid, lid, old, new in todo:
        cur.execute("SELECT lead_id::text FROM lead_identities WHERE kind = 'phone' AND value = %s", (new,))
        owner = (cur.fetchone() or [None])[0]
        if owner:
            cur.execute("DELETE FROM lead_identities WHERE id = %s AND lead_id = %s AND kind = 'phone' AND value = %s",
                        (iid, lid, old))
            how = "wrong identity removed (lead already had the right one)" if owner == lid else \
                  "wrong identity removed, duplicate recorded"
        else:
            cur.execute("UPDATE lead_identities SET value = %s WHERE id = %s AND lead_id = %s AND kind = 'phone' AND value = %s",
                        (new, iid, lid, old))
            how = "corrected in place"
        if cur.rowcount != 1:
            raise RuntimeError(f"identity {iid}: expected 1 row, got {cur.rowcount}")
        if owner and owner != lid:
            cur.execute("SELECT lead_identity_claim(%s::uuid, 'phone', %s, %s, false, NULL)", (lid, new, TOOL))
        cur.execute("""SELECT 1 FROM assertions WHERE subject_lead_id = %s AND namespace = 'identity'
                          AND key = 'phone_obsolete' AND value = %s AND removed_at IS NULL""", (lid, old))
        if not cur.fetchone():
            cur.execute("""INSERT INTO assertions (subject_lead_id, namespace, key, value, notes, kind, via, decided_by,
                                                   decided_at, asserted_by)
                           VALUES (%s, 'identity', 'phone_obsolete', %s, %s, 'decision', 'manual', %s, now(), %s)""",
                        (lid, old, f"replaced by {new}: the importer dropped the country code", decided_by, TOOL))
            if cur.rowcount != 1:
                raise RuntimeError(f"assertion for lead {lid}: expected 1 row, got {cur.rowcount}")
        out[how] += 1
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--client", required=True)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--decided-by", help="who decided the rule; recorded on each assertion (required with --write)")
    a = ap.parse_args()
    conn = connect(a.client)
    cur = conn.cursor()
    todo, skipped = plan(cur)
    print(f"{len(todo)} identities to correct; {dict(skipped)}")
    for iid, lid, old, new in todo[:8]:
        print(f"  {old} -> {new}   (lead {lid[:8]})")
    if not a.write:
        conn.rollback()
        print("dry run: nothing written (pass --write)")
        return 0
    if not a.decided_by:
        ap.error("--write needs --decided-by")
    done = apply(cur, todo, a.decided_by)
    cur.execute("SELECT count(*) FROM lead_identities WHERE kind = 'phone' AND id = ANY(%s::uuid[]) AND value = ANY(%s)",
                ([t[0] for t in todo], [t[2] for t in todo]))
    left = cur.fetchone()[0]
    if sum(done.values()) != len(todo) or left:
        conn.rollback()
        raise RuntimeError(f"invariant failed: wrote {sum(done.values())} of {len(todo)}, {left} wrong values left")
    conn.commit()
    print("wrote:", dict(done))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
