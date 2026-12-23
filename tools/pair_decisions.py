#!/usr/bin/env python3
"""marketbase-pair-decisions — apply an operator's Yes / No answers on proposed identity pairs.

Why: a person answers "are these two rows the same person?" on a review page. A Yes needs the
existing confirmed-merge path (merge_leads.py --confirm, then --pair). A No must be remembered, so
nobody proposes the same unification again. The memory already exists: lead_possible_matches is
keyed on two IDENTITIES (kind, value), not on lead ids, so it survives merges and re-points, and
sync_collectives.py treats any pair on file, rejected or not, as already decided. No schema change.

  No   -> one lead_possible_matches row, basis 'operator_not_same_person', rejected_by / rejected_at
          set (state 'rejected' in v_lead_possible_matches). Re-filing the same pair only refreshes it.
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
  python3 pair_decisions.py --client "Impact 11" --decisions DIR --by "nimo via review page" --execute --expect 12
  python3 pair_decisions.py --client "Impact 11" --check LEAD_A LEAD_B
"""
from __future__ import annotations

import argparse
import json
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


def ordered(a: tuple[str, str], b: tuple[str, str]):
    """The table wants (a_kind, a_value) < (b_kind, b_value)."""
    return (a, b) if a < b else (b, a)


def load(folder: Path) -> list[dict]:
    out = []
    for f in sorted(folder.rglob("*.json")):
        d = json.loads(f.read_text())
        d = d.get("data", d) if isinstance(d, dict) else {}
        if d.get("pairId") and d.get("decision") in ("yes", "no"):
            out.append(d)
    return out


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

    docs = load(Path(args.decisions))
    rows, yes, skipped = [], [], []
    for d in docs:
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
        a, b = ordered(ia, ib)
        rows.append((a, b, d))

    print(f"decisions read {len(docs)}: refusals to file {len(rows)}, yes {len(yes)}, skipped {len(skipped)}")
    for pid, why in skipped:
        print(f"  SKIP {pid}: {why}")
    for a, b, d in rows:
        print(f"  NOT THE SAME PERSON  {d.get('contactName')} / {d.get('liName')}  {a[0]}:{a[1][:24]} | {b[0]}:{b[1][:40]}")
    for d in yes:
        print(f"  YES (not merged here)  python3 merge_leads.py --client \"{args.client}\" --confirm "
              f"{d['waLeadId']}:{d['liLeadId']} --by \"{args.by}\" --reason \"Operator said yes on the review page: "
              f"{d.get('contactName')} = {d.get('liName')}\"")
    if not args.execute:
        print("dry run: nothing written")
        return 0
    if args.expect is None or args.expect != len(rows):
        conn.rollback()
        sys.exit(f"--execute needs --expect {len(rows)} (got {args.expect}); nothing written")
    for a, b, d in rows:
        cur.execute(
            """INSERT INTO lead_possible_matches (a_kind, a_value, b_kind, b_value, basis, evidence, source, rejected_by, rejected_at)
               VALUES (%s, %s, %s, %s, %s, %s::jsonb, 'pair_decisions.py', %s, coalesce(%s::timestamptz, now()))
               ON CONFLICT (a_kind, a_value, b_kind, b_value)
               DO UPDATE SET rejected_by = excluded.rejected_by, rejected_at = excluded.rejected_at,
                             basis = excluded.basis, evidence = lead_possible_matches.evidence || excluded.evidence""",
            (a[0], a[1], b[0], b[1], BASIS,
             json.dumps({"pair_id": d["pairId"], "contact": d.get("contactName"), "linkedin": d.get("liUrl"),
                         "comment": d.get("comment") or ""}, ensure_ascii=False),
             args.by, d.get("updatedAt")))
        if cur.rowcount != 1:
            conn.rollback()
            sys.exit(f"expected 1 row for {d['pairId']}, got {cur.rowcount}; rolled back")
    cur.execute("SELECT count(*) FROM v_lead_possible_matches WHERE state = 'rejected' AND basis = %s", (BASIS,))
    print("filed; refusals on file now:", cur.fetchone()[0])
    conn.commit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
