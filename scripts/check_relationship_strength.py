#!/usr/bin/env python3
"""Exercise tools/relationship_strength.py against a database that already has every migration applied, on invented
people, inside ONE transaction that is always rolled back.

Proves: the facts are read per operator (another operator's likes do not count) and summed on the merged person; the
write path satisfies the schema's checks (an observation carries evidence); a rerun changes nothing; a changed score
supersedes the one row by id; a person who leaves the network has their row retired; the knower id is resolved, so an
uppercase spelling writes under the same key; every person ends with exactly one active row.

Usage:
  python3 scripts/check_relationship_strength.py                 # MARKETBASE_URL (CI)
  python3 scripts/check_relationship_strength.py --url postgresql://...
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import relationship_strength as R  # noqa: E402

FAILS: list[str] = []
TOTAL = 0
TODAY = date(2030, 6, 1)
LABEL = "Ada Operator connections"
OP = "Ada Operator"


def check(name, cond, detail=""):
    global TOTAL
    TOTAL += 1
    if not cond:
        FAILS.append(f"{name} {detail}".strip())


def u(n: int) -> uuid.UUID:
    return uuid.UUID(f"00000000-0000-4000-8000-{n:012d}")


K, A, B, C, D = u(1), u(2), u(3), u(4), u(5)       # knower, three connections (C merged into A), one outsider


def seed(cur):
    for lid, name in ((K, "Ada Operator"), (A, "Person Alpha"), (B, "Person Beta"), (C, "Person Alpha dup"),
                      (D, "Person Outside")):
        cur.execute("INSERT INTO leads (id, name, linkedin_url) VALUES (%s, %s, %s)",
                    (lid, name, f"https://www.linkedin.com/in/rs-check-{lid.hex[-4:]}"))
    cur.execute("SELECT name FROM source_types LIMIT 1")
    st = cur.fetchone()[0]
    for lid, raw in ((A, {"Connected On": "22 Apr 2018"}), (B, {"created_at": 1776863779000}), (C, {})):
        cur.execute("INSERT INTO lead_sources (lead_id, source_type, source_label, raw_data) VALUES (%s, %s, %s, %s)",
                    (lid, st, LABEL, json.dumps(raw)))
    op = u(90)
    cur.execute("""INSERT INTO outbound_operators (id, display_name, channel, channel_identifier, unipile_account_id)
                   VALUES (%s, %s, 'linkedin', 'rs-check', 'rs-check-account')""", (op, OP))
    conv = u(91)
    cur.execute("""INSERT INTO lead_conversations (id, operator_id, lead_id, channel, provider_chat_id)
                   VALUES (%s, %s, %s, 'linkedin', 'rs-check-chat')""", (conv, op, C))
    for i, d in enumerate(("inbound", "inbound", "outbound", "outbound")):
        cur.execute("""INSERT INTO lead_messages (conversation_id, provider_message_id, direction, sent_at, body)
                       VALUES (%s, %s, %s, '2030-03-01', 'hello')""", (conv, f"rs-check-m{i}", d))
    for rep, n in ((OP, 3), ("Other Operator", 9)):
        for i in range(n):
            cur.execute("""INSERT INTO lead_touches (lead_id, touched_at, rep, kind, direction, source, external_id)
                           VALUES (%s, '2030-01-01', %s, 'linkedin', 'inbound', 'unipile:linkedin_post_reaction', %s)""",
                        (B, rep, f"rs-check-{rep}-{i}"))
    cur.execute("""INSERT INTO signals (subject_lead_id, enricher_name, payload) VALUES (%s, 'operator_ties', %s)""",
                (B, json.dumps({"operator": OP, "signals": {"calendar": "2 meetings, last 2030-02-01"}})))
    # two ties snapshots on records later merged into one person: the larger (3 meetings) must count. It sits on A,
    # which is read first, so code that lets the later snapshot overwrite the earlier one fails here (it keeps 1)
    for lid, cal in ((A, "3 meetings, last 2029-01-01"), (C, "1 meeting, last 2030-03-01")):
        cur.execute("""INSERT INTO signals (subject_lead_id, enricher_name, payload) VALUES (%s, 'operator_ties', %s)""",
                    (lid, json.dumps({"operator": OP, "signals": {"calendar": cal}})))
    cur.execute("INSERT INTO lead_tags (lead_id, tag, tagged_by) VALUES (%s, 'connector:willing', 'rs-check')", (A,))
    job = {"company_name": "Rs Check Widgets", "job_start_date": "2020-01-01", "job_end_date": "2023-01-01"}
    for lid in (K, A):
        cur.execute("INSERT INTO signals (subject_lead_id, enricher_name, payload) VALUES (%s, 'blitz_person', %s)",
                    (lid, json.dumps({"experiences": [job], "education": []})))
    cur.execute("UPDATE leads SET merged_into = %s WHERE id = %s", (A, C))   # after its rows: merged leads take none


def active(cur, key):
    cur.execute("""SELECT subject_lead_id, value, kind, evidence_enrichment_call_id FROM assertions
                    WHERE namespace = 'network' AND key = %s AND removed_at IS NULL""", (key,))
    return {r[0]: r[1:] for r in cur.fetchall()}


def run(cur, knower=K):
    kn, people, results, facts = R.compute(cur, knower, OP, [LABEL], R.Rules(), TODAY)
    out = R.write(cur, kn, people, results, {"labels": [LABEL], "as_of": TODAY.isoformat(), "report": R.report(results)})
    return kn, people, results, facts, out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.environ.get("MARKETBASE_URL"))
    a = ap.parse_args()
    import psycopg
    conn = psycopg.connect(a.url, autocommit=False)
    cur = conn.cursor()
    key = R.KEY_PREFIX + str(K)
    try:
        seed(cur)
        kn, people, results, facts, (sup, gone, ins) = run(cur)
        check("network is the merged people, without the knower or outsiders", sorted(people) == sorted([A, B]),
              str(people))
        check("messages on the merged record count on the live person", facts[A].get("linkedin_dm") == (2, 2, "2030-03-01"),
              str(facts.get(A)))
        check("two snapshots on merged records keep the larger, not the last read",
              facts[A].get("meetings") == (3, "2029-01-01"), str(facts.get(A)))
        check("another operator's likes do not count", facts[B].get("likes_from_them") == 3, str(facts.get(B)))
        check("meetings from the operator's calendar", facts[B].get("meetings") == (2, "2030-02-01"), str(facts.get(B)))
        check("a shared employer from stored profiles counts", results[A]["parts"].get("history", 0) > 0,
              str(results[A]))
        check("a mark is one part", results[A]["parts"].get("marks") == 20, str(results[A]))
        check("first write inserts one row per person", (sup, gone, ins) == (0, 0, 2), str((sup, gone, ins)))
        rows = active(cur, key)
        check("one active row each", set(rows) == {A, B}, str(rows))
        check("rows are observations with evidence", all(r[1] == "observation" and r[2] for r in rows.values()),
              str(rows))
        cur.execute("SELECT api, endpoint, params->>'rules' FROM enrichment_calls WHERE id = %s",
                    (rows[A][2],))
        check("the evidence row names the rules", cur.fetchone() == ("relationship_strength", "run", R.RULES))

        _, _, _, _, out = run(cur)
        check("a rerun changes nothing", out == (0, 0, 0), str(out))

        _, _, _, _, out = run(cur, str(K).upper())
        check("an uppercase knower id writes under the same key", out == (0, 0, 0), str(out))
        cur.execute("SELECT count(DISTINCT key) FROM assertions WHERE namespace = 'network' AND key ILIKE %s",
                    (R.KEY_PREFIX + "%",))
        check("only one key exists", cur.fetchone()[0] == 1)

        cur.execute("INSERT INTO lead_tags (lead_id, tag, tagged_by) VALUES (%s, 'connector:warm', 'rs-check')", (B,))
        _, _, results, _, out = run(cur)
        check("a changed score supersedes one row and inserts one", out == (1, 0, 1), str(out))
        check("the new value is stored", active(cur, key)[B][0] == str(results[B]["score"]))

        cur.execute("DELETE FROM lead_sources WHERE lead_id = %s AND source_label = %s", (B, LABEL))
        _, people, _, _, out = run(cur)
        check("a person who left the network has their row retired", out == (0, 1, 0) and B not in people, str(out))
        check("they keep no active row", set(active(cur, key)) == {A})
        cur.execute("""SELECT count(*) FROM assertions WHERE namespace = 'network' AND key = %s AND subject_lead_id = %s
                          AND removed_reason = 'no longer in the network'""", (key, B))
        check("the reason says so", cur.fetchone()[0] == 1)

        cur.execute("""INSERT INTO assertions (subject_lead_id, namespace, key, value, kind, asserted_by,
                                               evidence_enrichment_call_id)
                       SELECT %s, 'network', %s, '1', 'observation', 'rs-check', evidence_enrichment_call_id
                         FROM assertions WHERE key = %s AND removed_at IS NULL LIMIT 1""", (D, key, key))
        try:
            R.assert_one_active([A], [(A, 1), (D, 1)])
            check("a row on someone outside the network breaks the invariant", False)
        except RuntimeError:
            check("a row on someone outside the network breaks the invariant", True)
    finally:
        conn.rollback()
        conn.close()
    if FAILS:
        print(f"FAIL {len(FAILS)} of {TOTAL}:")
        for f in FAILS:
            print("  -", f)
        return 1
    print(f"ok: {TOTAL} checks, rolled back")
    return 0


if __name__ == "__main__":
    sys.exit(main())
