#!/usr/bin/env python3
"""marketbase-pair-decisions — apply an operator's Yes / No answers on proposed identity pairs.

Why: a person answers "are these two rows the same person?" on a review page. A Yes needs the
existing confirmed-merge path (merge_leads.py --confirm, then --pair). A No must be remembered, so
nobody proposes the same unification again. The memory already exists: lead_possible_matches is
keyed on two IDENTITIES (kind, value), not on lead ids, so it survives merges and re-points, and
sync_collectives.py treats any pair on file, rejected or not, as already decided. No schema change.

  No   -> a refusal in lead_possible_matches (state 'rejected' in v_lead_possible_matches). A new pair
          gets basis 'operator_not_same_person'. A pair already on file keeps its basis and evidence
          (the answer is appended to evidence); an earlier refusal is never rewritten, only reported.
  Yes  -> printed as the exact merge_leads.py --confirm commands; nothing is merged or confirmed here.
  Any other answer, or none: ignored.

A proposer MUST call is_not_same_person(cur, lead_a, lead_b) before it proposes a pair (or filter on
v_lead_possible_matches.state = 'rejected'). A pair is proposed again only when the operator asks for
a review, or a collision (a shared verified identifier) is found later: merge_lead's own proof wins.

Input: a folder of decision documents exported from the review page's database (one JSON per pair,
fields: pairId, waLeadId, liLeadId, decision, comment, contactName, liName, liUrl, updatedAt).

DEFAULT IS A DRY RUN. --execute --expect N writes only if exactly N rejections would be filed.

Usage:
  python3 pair_decisions.py --client "Impact 11" --decisions DIR
  python3 pair_decisions.py --client "Impact 11" --decisions DIR --by "operator via review page" --execute --expect 12
  python3 pair_decisions.py --client "Impact 11" --check LEAD_A LEAD_B
"""
from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402

BASIS = "operator_not_same_person"
# identity kinds worth keying a refusal on, best first: the ones a later import would also carry
KIND_ORDER = ("linkedin_urn", "linkedin_url", "whatsapp", "phone", "email", "whatsapp_lid")


def identities(cur, lead_id: str) -> list[tuple[str, str]]:
    cur.execute("SELECT kind, value FROM lead_identities WHERE lead_id = %s::uuid", (lead_id,))
    return list(cur.fetchall())


def is_not_same_person(cur, lead_a: str, lead_b: str) -> bool:
    """True when any identity of A and any identity of B form a rejected pair."""
    cur.execute(
        """SELECT 1
             FROM lead_possible_matches p
             JOIN lead_identities x ON (x.kind, x.value) IN ((p.a_kind, p.a_value), (p.b_kind, p.b_value))
             JOIN lead_identities y ON (y.kind, y.value) IN ((p.a_kind, p.a_value), (p.b_kind, p.b_value))
            WHERE p.rejected_at IS NOT NULL AND x.lead_id = %s::uuid AND y.lead_id = %s::uuid
              AND (x.kind, x.value) <> (y.kind, y.value)
            LIMIT 1""",
        (lead_a, lead_b))
    return cur.fetchone() is not None


def pick(ids: list[tuple[str, str]]) -> tuple[str, str] | None:
    for kind in KIND_ORDER:
        for k, v in ids:
            if k == kind:
                return k, v
    return None


def ordered(cur, a: tuple[str, str], b: tuple[str, str]):
    """The table's CHECK orders by the database's collation, so the database decides which side is a."""
    cur.execute("SELECT (%s::text, %s::text) < (%s::text, %s::text)", (a[0], a[1], b[0], b[1]))
    return (a, b) if cur.fetchone()[0] else (b, a)


def on_file(cur, a, b):
    """(id, basis, already refused?, rejected_by) of the pair, or None."""
    cur.execute(
        """SELECT id::text, basis, rejected_at IS NOT NULL, rejected_by FROM lead_possible_matches
            WHERE a_kind = %s AND a_value = %s AND b_kind = %s AND b_value = %s""",
        (a[0], a[1], b[0], b[1]))
    return cur.fetchone()


def count_refused(cur) -> int:
    cur.execute("SELECT count(*) FROM lead_possible_matches WHERE rejected_at IS NOT NULL")
    return cur.fetchone()[0]


def load(folder: Path) -> list[dict]:
    """Every answer: yes, no, and any document that carries a comment (comments are listed, never dropped)."""
    out = []
    for f in sorted(folder.rglob("*.json")):
        d = json.loads(f.read_text())
        d = d.get("data", d) if isinstance(d, dict) else {}
        if d.get("pairId") and (d.get("decision") in ("yes", "no") or (d.get("comment") or "").strip()):
            out.append(d)
    return out


def plan(cur, docs: list[dict]):
    """Sort the answers into refusals to file, yes answers, comments and skips. Reads only."""
    rows, yes, skipped = [], [], []
    comments = [d for d in docs if (d.get("comment") or "").strip()]
    for d in docs:
        if d.get("decision") not in ("yes", "no"):
            continue
        wa, li = d["waLeadId"], d["liLeadId"]
        cur.execute("SELECT id::text, merged_into::text FROM leads WHERE id = ANY(%s::uuid[])", ([wa, li],))
        found = dict(cur.fetchall())
        if len(found) != 2 or any(found.values()):
            skipped.append((d["pairId"], "a lead is missing or already merged"))
            continue
        if d["decision"] == "yes":
            if is_not_same_person(cur, wa, li):
                skipped.append((d["pairId"], "Yes, but a refusal is on file for this pair: ask again"))
                continue
            yes.append(d)
            continue
        ia, ib = pick(identities(cur, wa)), pick(identities(cur, li))
        if not ia or not ib:
            skipped.append((d["pairId"], "a lead has no identity to key the refusal on"))
            continue
        a, b = ordered(cur, ia, ib)
        rows.append((a, b, d))
    return rows, yes, comments, skipped


def confirm_command(client: str, by: str, d: dict) -> str:
    reason = f"Operator said yes on the review page: {d.get('contactName')} = {d.get('liName')}"
    return (f"python3 merge_leads.py --client {shlex.quote(client)} --confirm "
            f"{d['waLeadId']}:{d['liLeadId']} --by {shlex.quote(by)} --reason {shlex.quote(reason)}")


def file_one(cur, a, b, d, by) -> str:
    """Insert a refusal, or add it to an open pair. Never rewrites basis or an earlier refusal."""
    evidence = json.dumps({"operator_decision": {"pair_id": d["pairId"], "contact": d.get("contactName"),
                                                   "linkedin": d.get("liUrl"), "comment": d.get("comment") or "",
                                                   "by": by}}, ensure_ascii=False)
    found = on_file(cur, a, b)
    if found and found[2]:
        return "kept"
    if found:
        cur.execute(
            """UPDATE lead_possible_matches SET rejected_by = %s, rejected_at = coalesce(%s::timestamptz, now()),
                      evidence = coalesce(evidence, '{}'::jsonb) || %s::jsonb
                WHERE id = %s::uuid AND rejected_at IS NULL""",
            (by, d.get("updatedAt"), evidence, found[0]))
        verb = "added to open pair"
    else:
        cur.execute(
            """INSERT INTO lead_possible_matches (a_kind, a_value, b_kind, b_value, basis, evidence, source, rejected_by, rejected_at)
               VALUES (%s, %s, %s, %s, %s, %s::jsonb, 'pair_decisions.py', %s, coalesce(%s::timestamptz, now()))""",
            (a[0], a[1], b[0], b[1], BASIS, evidence, by, d.get("updatedAt")))
        verb = "filed"
    if cur.rowcount != 1:
        raise RuntimeError(f"expected 1 row for {d['pairId']}, got {cur.rowcount}")
    return verb


def run(conn, cur, docs, *, client, by, execute, expect, out=print) -> int:
    rows, yes, comments, skipped = plan(cur, docs)
    out(f"answers read {len(docs)}: refusals to file {len(rows)}, yes {len(yes)}, comments {len(comments)}, skipped {len(skipped)}")
    for pid, why in skipped:
        out(f"  SKIP {pid}: {why}")
    for a, b, d in rows:
        out(f"  NOT THE SAME PERSON  {d.get('contactName')} / {d.get('liName')}  {a[0]}:{a[1][:24]} | {b[0]}:{b[1][:40]}")
    for d in yes:
        out(f"  YES (not merged here)  {confirm_command(client, by, d)}")
    for d in comments:
        out(f"  COMMENT on {d.get('contactName')} / {d.get('liName')} ({d.get('decision') or 'no answer'}): {d['comment'].strip()}")
    if not execute:
        out("dry run: nothing written")
        return 0
    if expect is None or expect != len(rows):
        conn.rollback()
        raise SystemExit(f"--execute needs --expect {len(rows)} (got {expect}); nothing written")
    before = count_refused(cur)
    new = 0
    try:
        for a, b, d in rows:
            verb = file_one(cur, a, b, d, by)
            out(f"  {verb}: {d.get('contactName')} / {d.get('liName')}")
            if verb == "kept":
                out("    an earlier refusal is on file; left as it was")
            else:
                new += 1
        after = count_refused(cur)
        if after != before + new:
            raise RuntimeError(f"refusals on file {before} -> {after}, expected {before + new}")
    except Exception:
        conn.rollback()
        raise
    conn.commit()
    out(f"done: {new} new refusals, {len(rows) - new} already refused; on file now {after}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--client", required=True)
    ap.add_argument("--decisions")
    ap.add_argument("--by", default="operator via review page")
    ap.add_argument("--check", nargs=2, metavar=("LEAD_A", "LEAD_B"))
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--expect", type=int)
    args = ap.parse_args()
    conn = lib.connect(args.client)
    cur = conn.cursor()
    if args.check:
        print("not the same person" if is_not_same_person(cur, *args.check) else "no refusal on file")
        return 0
    if not args.decisions:
        sys.exit("--decisions DIR or --check A B is required")
    return run(conn, cur, load(Path(args.decisions)), client=args.client, by=args.by,
               execute=args.execute, expect=args.expect)


if __name__ == "__main__":
    sys.exit(main())
