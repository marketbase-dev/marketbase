#!/usr/bin/env python3
"""marketbase-merge-leads — fold duplicate leads into their keepers with
merge_lead() (schema/080). Deletes nothing.

The queue is lead_merge_queue: pairs the identity system already says are one
human (one lead owns a linkedin_urn identity, the other holds an open conflict
on it). A name or a vanity URL is never enough; merge_lead() refuses those.

CONFIRMED PAIRS (schema/125). A pair with no shared URN merges only on an
operator's word: --confirm DUP:KEEPER --by WHO --reason WHY writes one row to
lead_merge_confirmations and commits nothing else. merge_lead() then accepts that
exact pair, in that direction, once, and records proof = operator_confirmed on
lead_merges. The dry run and --execute steps are unchanged: name the pair with
--pair. --auto never merges on a confirmation. Never write a URN onto a lead to
force a merge; the confirmation is the honest record.

DEFAULT IS A DRY RUN. The whole plan runs in one transaction that is rolled
back: every merge_lead() call, its moves, what stays on the dup, which keeper
columns get filled. It prints a plan digest. Nothing is written.

--execute needs the digest of the plan the owner approved. It re-plans, refuses
if the digest differs (the data moved since), then merges pair by pair, each in
its own transaction with: a snapshot of every row the merge touches written to
merge_snapshot_rows (in the database, never on disk), the merge, the
snapshot_ref on lead_merges, and asserted rowcounts.

Keeper: by default the lead that owns the URN identity (it was there first;
the others collided with it). Pass --pair DUP:KEEPER to choose otherwise, e.g.
the row that is a live Comp Intel target. Pairs run in the order given, so a
group of three is two --pair arguments onto the same keeper.

AUTO. --auto merges the whole queue with no digest and no approval, pair by pair,
with the same snapshot, rowcount and merged_into checks as --execute. A shared
verified URN is the whole test, and merge_lead() enforces it, so there is nothing
left for a human to judge with one exception: a merge that would replace the
keeper's URN-form URL with a vanity handle that disagrees with the keeper's own
public_id (the dup's handle may be an OLD one, and URL-keyed joins would then miss
the person). That pair is HELD, rolled back and logged. A refusal from a
whole-table count race (a live writer on the instance) is retried, and otherwise
left in the queue for the next run. Schedule `--all --auto` (hourly works well) so
queues never wait for a person.

Usage:
  python3 merge_leads.py --client X --auto                   # merge the queue now
  python3 merge_leads.py --all --auto                        # every MarketBase instance
  python3 merge_leads.py --client X                          # dry run, whole queue
  python3 merge_leads.py --client X --pair DUP:KEEPER ...    # dry run, chosen pairs
  python3 merge_leads.py --client X --with-migration         # before 080 is applied: plan, all rolled back
  python3 merge_leads.py --client X [--pair ...] --execute --plan <digest> --by <who approved>
  python3 merge_leads.py --client X --confirm DUP:KEEPER --by <who> --reason <why>   # then dry run --pair
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402

# In a plugin install schema/ sits beside the tools; in the repo it is one up.
MIGRATION = next((d / "080_lead_merge.sql" for d in (lib.SCHEMA_DIR, Path(__file__).resolve().parent.parent / "schema")
                  if (d / "080_lead_merge.sql").exists()), lib.SCHEMA_DIR / "080_lead_merge.sql")

# Every table merge_lead() touches, and the lead-id columns that tie a row to the pair.
SNAPSHOT = {
    "leads": ["id"],
    "lead_identities": ["lead_id"],
    "lead_identity_conflicts": ["lead_id", "owner_lead_id"],
    "enrichment_calls": ["lead_id"], "lead_sources": ["lead_id"],
    "lead_qualifications": ["lead_id"], "campaign_members": ["lead_id"],
    "lead_actions": ["lead_id"], "posts": ["poster_lead_id"],
    "post_engagements": ["lead_id"], "lead_tags": ["lead_id"],
    "lead_signals": ["lead_id"], "lead_conversations": ["lead_id"],
    "lead_meetings": ["lead_id"], "signals": ["subject_lead_id"],
    "assertions": ["subject_lead_id"], "targets": ["lead_id"],
    "lead_touches": ["lead_id"], "crm_leads": ["lead_id"], "crm_contacts": ["lead_id"],
    "missions": ["lead_id"],
    "lead_merge_confirmations": ["dup_id", "keeper_id"],
}


# Relationship history: what a lead's row has accumulated with people and clients.
# enrichment_calls and identities are lookups, not history, so they do not count.
HISTORY = [("campaign_members", "lead_id"), ("lead_conversations", "lead_id"),
           ("lead_meetings", "lead_id"), ("lead_touches", "lead_id"), ("lead_actions", "lead_id"),
           ("lead_qualifications", "lead_id"), ("crm_leads", "lead_id"), ("crm_contacts", "lead_id"),
           ("lead_tags", "lead_id"), ("lead_sources", "lead_id"), ("post_engagements", "lead_id"),
           ("posts", "poster_lead_id"), ("targets", "lead_id"), ("assertions", "subject_lead_id"),
           ("lead_signals", "lead_id"), ("signals", "subject_lead_id")]


def history(cur, lid: str) -> int:
    # A dup's own duplicate tag pair is a finding about the row, not history.
    not_dup_pair = {"lead_tags": " AND tag NOT IN ('flag:duplicate_lead', 'expansion:do_not_push')"}
    cur.execute("SELECT " + " + ".join(f"(SELECT count(*) FROM {t} WHERE {c} = %(l)s{not_dup_pair.get(t, '')})"
                                       for t, c in HISTORY), {"l": lid})
    return cur.fetchone()[0]


def queue_pairs(cur) -> list[tuple[str, str, str]]:
    """Per URN group: keeper = most relationship history, then the oldest row
    (the owner's rule, 2026-11-04: the keeper is the row with the history, not the identity
    owner). The owner merges first when it is not the keeper, so the others'
    findings are handed to the keeper before their own merges."""
    cur.execute("""SELECT value, owner_lead_id::text, owner_created_at, other_lead_id::text, other_created_at
                     FROM lead_merge_queue ORDER BY value, other_created_at, other_lead_id""")
    groups: dict[str, dict[str, object]] = {}
    for value, owner, owner_at, other, other_at in cur.fetchall():
        g = groups.setdefault(value, {"owner": owner, "members": {owner: owner_at}})
        g["members"][other] = other_at
    pairs = []
    for value, g in groups.items():
        rank = {lid: (history(cur, lid), at) for lid, at in g["members"].items()}
        keeper = sorted(rank, key=lambda lid: (-rank[lid][0], rank[lid][1], lid))[0]
        why = f"history {rank[keeper][0]}" + ("" if keeper == g["owner"] else ", not the identity owner")
        order = sorted((m for m in g["members"] if m != keeper), key=lambda m: (m != g["owner"], rank[m][1]))
        pairs += [(m, keeper, why) for m in order]
    return pairs


def describe(cur, lid: str) -> str:
    cur.execute("SELECT name, linkedin_url, created_at::date FROM leads WHERE id = %s", (lid,))
    r = cur.fetchone()
    return f"{lid}  {r[0] or '?'}  {r[1] or '(no URL)'}  created {r[2]}" if r else f"{lid}  (missing)"


def snapshot(cur, sid: str, dup: str, keeper: str) -> int:
    n = 0
    for tbl, cols in SNAPSHOT.items():
        cur.execute("SELECT to_regclass(%s)", (tbl,))
        if cur.fetchone()[0] is None:      # an instance not yet migrated to the schema that adds it
            continue
        where = " OR ".join(f"t.{c} = ANY(%(ids)s::uuid[])" for c in cols)
        cur.execute(f"INSERT INTO merge_snapshot_rows (snapshot_id, tbl, row_data) "
                    f"SELECT %(sid)s, %(tbl)s, to_jsonb(t) FROM {tbl} t WHERE {where}",
                    {"sid": sid, "tbl": tbl, "ids": [dup, keeper]})
        n += cur.rowcount
    return n


def plan(cur, pairs) -> tuple[list[dict], list[tuple[str, str, str]]]:
    """Run every merge in savepoints; the caller rolls back. Returns results and failures."""
    out, failed = [], []
    for dup, keeper in pairs:
        cur.execute("SAVEPOINT pair")
        try:
            cur.execute("SELECT merge_lead(%s, %s, 'merge_leads plan')", (dup, keeper))
            m = cur.fetchone()[0]
            m = m if isinstance(m, dict) else json.loads(m)
            out.append({"dup": dup, "keeper": keeper, "proof": m.get("proof"),
                        "moved": m["moved"], "stayed": m["stayed"],
                        "filled": m["filled"], "cleared": m["cleared"],
                        "replaced": m.get("replaced", {}),
                        "retired": len(m.get("retired", []))})
            cur.execute("RELEASE SAVEPOINT pair")
        except Exception as e:  # noqa: BLE001
            cur.execute("ROLLBACK TO SAVEPOINT pair")
            failed.append((dup, keeper, str(e).splitlines()[0]))
    return out, failed


def digest(results: list[dict]) -> str:
    blob = json.dumps(results, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def show(cur, results, failed, why) -> None:
    for r in results:
        print(f"\n  dup    {describe(cur, r['dup'])}")
        print(f"  keeper {describe(cur, r['keeper'])}   ({why.get((r['dup'], r['keeper']), '')})")
        print(f"    proof:  {r.get('proof') or '?'}")
        print(f"    moves:  {', '.join(f'{k} {v}' for k, v in r['moved'].items()) or 'none'}")
        stayed = {k: len(v) for k, v in r["stayed"].items()}
        print(f"    stays on the dup: {', '.join(f'{k} {v}' for k, v in stayed.items()) or 'nothing'}")
        print(f"    keeper filled: {', '.join(r['filled']) or 'nothing'};  dup cleared: {', '.join(r['cleared']) or 'nothing'}")
        if r["retired"]:
            print(f"    keeper's own flags naming the dup retired (audited): {r['retired']}")
        if r["replaced"]:
            print(f"    keeper's URN-form URL replaced by the dup's vanity URL: {r['replaced'].get('linkedin_url')}")
    for d, k, err in failed:
        print(f"\n  REFUSED {d} -> {k}: {err}")


def retire_flags(conn, cur, args) -> int:
    """Run retire_merge_flags() over every recorded merge; commit only on --execute
    with --expect equal to the count the dry run printed."""
    cur.execute("SELECT id::text, dup_id::text, keeper_id::text FROM lead_merges ORDER BY merged_at")
    merges = cur.fetchall()
    total = 0
    for mid, dup, keeper in merges:
        cur.execute("SELECT retire_merge_flags(%s)", (mid,))
        n = cur.fetchone()[0]
        if n:
            print(f"  merge {mid}: keeper {describe(cur, keeper)}  flags retired {n}")
        total += n
    print(f"{args.client}: {len(merges)} merge(s), {total} stale flag row(s) to retire")
    if not args.execute:
        conn.rollback()
        print(f"Dry run: nothing written. To retire, after approval: --retire-flags --execute --expect {total}")
        return 0
    if args.expect != total:
        conn.rollback()
        sys.exit(f"Refusing: {total} row(s) now, not the approved {args.expect}.")
    conn.commit()
    print(f"RETIRED {total} flag row(s), each audited in assertions")
    return 0


def clear_emails(conn, cur, args) -> int:
    """Run merge_lead_move_email() (086) over every recorded merge whose dup still holds
    an email; commit only on --execute with --expect equal to the dry run's count."""
    cur.execute("""SELECT m.id::text FROM lead_merges m JOIN leads d ON d.id = m.dup_id
                    WHERE d.email IS NOT NULL ORDER BY m.merged_at""")
    merges = [r[0] for r in cur.fetchall()]
    outcomes = collections.Counter()
    for mid in merges:
        cur.execute("SELECT merge_lead_move_email(%s)", (mid,))
        outcomes[cur.fetchone()[0]] += 1
    cur.execute("SELECT count(*) FROM leads WHERE merged_into IS NOT NULL AND email IS NOT NULL")
    left = cur.fetchone()[0]
    print(f"{args.client}: {len(merges)} merged lead(s) holding an email; " +
          ", ".join(f"{k} {v}" for k, v in outcomes.most_common()) + f"; still holding one after: {left}")
    if not args.execute:
        conn.rollback()
        print(f"Dry run: nothing written. To clear, after approval: --clear-emails --execute --expect {len(merges)}")
        return 0
    if args.expect != len(merges) or left:
        conn.rollback()
        sys.exit(f"Refusing: {len(merges)} now (approved {args.expect}), {left} left after; rolled back.")
    conn.commit()
    print(f"CLEARED {len(merges)} merged lead email(s)")
    return 0


AUTO_BY = "merge_leads --auto"
RACE = "count changed"          # merge_lead's whole-table count check tripped by a live writer


def merge_one(conn, cur, dup: str, keeper: str, by: str) -> tuple[str, str]:
    """One pair, one transaction. Returns (outcome, detail): merged / held / raced / refused."""
    try:
        cur.execute("SELECT public_id FROM leads WHERE id = %s", (keeper,))
        keeper_pid = (cur.fetchone() or [None])[0]
        cur.execute("SELECT gen_random_uuid()::text")
        sid = cur.fetchone()[0]
        n_snap = snapshot(cur, sid, dup, keeper)
        cur.execute("SELECT merge_lead(%s, %s, %s)", (dup, keeper, by))
        m = cur.fetchone()[0]
        m = m if isinstance(m, dict) else json.loads(m)
        if m.get("proof", "linkedin_urn") != "linkedin_urn":
            conn.rollback()
            return "refused", (f"proof would be {m.get('proof')}: --auto merges only on a shared URN; "
                               "merge a confirmed pair with --pair and --execute")
        # merge_lead() reports the URL it REPLACED (the keeper's old URN-form one), so read the
        # keeper's URL as it now stands, inside this transaction, and compare that.
        new_url = None
        if (m.get("replaced") or {}).get("linkedin_url"):
            cur.execute("SELECT linkedin_url FROM leads WHERE id = %s", (keeper,))
            new_url = cur.fetchone()[0]
        if new_url and keeper_pid and new_url.rstrip("/").rsplit("/", 1)[-1].lower() != keeper_pid.lower():
            conn.rollback()
            return "held", (f"would replace the keeper's URL with {new_url}, but the keeper's own "
                            f"public_id is {keeper_pid}: possibly an old handle; verify, then merge by hand")
        cur.execute("UPDATE lead_merges SET snapshot_ref = %s WHERE id = %s AND snapshot_ref IS NULL",
                    (f"merge_snapshot_rows:{sid}", m["id"]))
        if cur.rowcount != 1:
            raise RuntimeError(f"expected 1 lead_merges row for {dup}, got {cur.rowcount}")
        cur.execute("SELECT merged_into::text FROM leads WHERE id = %s", (dup,))
        if cur.fetchone()[0] != keeper:
            raise RuntimeError(f"{dup} is not merged into {keeper} after merge_lead")
        conn.commit()
        return "merged", f"lead_merges {m['id']}, snapshot {sid}, {n_snap} rows"
    except Exception as e:  # noqa: BLE001
        conn.rollback()
        msg = str(e).splitlines()[0]
        return ("raced" if RACE in msg else "refused"), msg


def auto(client: str, attempts: int = 5) -> dict:
    import time
    conn = lib.connect(client)
    cur = conn.cursor()
    cur.execute("SET lock_timeout = '10s'")
    conn.commit()
    triples = queue_pairs(cur)
    conn.rollback()
    tally = collections.Counter()
    for dup, keeper, why in triples:
        for attempt in range(1, attempts + 1):
            outcome, detail = merge_one(conn, cur, dup, keeper, AUTO_BY)
            if outcome != "raced" or attempt == attempts:
                break
            time.sleep(5 * attempt)
        tally[outcome] += 1
        label = {"merged": "MERGED", "held": "HELD", "raced": "LEFT IN QUEUE (busy)", "refused": "REFUSED"}[outcome]
        print(f"  {label} {describe(cur, dup)}\n      -> {describe(cur, keeper)}  ({why}): {detail}", flush=True)
        conn.rollback()
    conn.close()
    print(f"{client}: {len(triples)} queued pair(s): " +
          (", ".join(f"{k} {v}" for k, v in tally.most_common()) or "nothing to merge"), flush=True)
    return dict(tally)


def confirm(args) -> int:
    """Write one lead_merge_confirmations row for DUP:KEEPER. Merges nothing."""
    if not (args.by or "").strip() or not (args.reason or "").strip():
        sys.exit("--confirm needs --by <who confirmed> and --reason <why they are one person>")
    dup, _, keeper = args.confirm.partition(":")
    conn = lib.connect(args.client)
    cur = conn.cursor()
    cur.execute("SELECT id::text, merged_into::text FROM leads WHERE id::text = ANY(%s)", ([dup, keeper],))
    rows = dict(cur.fetchall())
    if dup == keeper or set(rows) != {dup, keeper}:
        conn.rollback()
        sys.exit(f"--confirm needs two different existing leads, got {args.confirm}")
    if any(rows.values()):
        conn.rollback()
        sys.exit(f"already merged: {rows}")
    cur.execute("INSERT INTO lead_merge_confirmations (dup_id, keeper_id, confirmed_by, reason) "
                "VALUES (%s, %s, %s, %s) RETURNING id::text", (dup, keeper, args.by.strip(), args.reason.strip()))
    cid = cur.fetchone()[0]
    print(f"  dup    {describe(cur, dup)}\n  keeper {describe(cur, keeper)}")
    conn.commit()
    print(f"CONFIRMED {dup} -> {keeper} (lead_merge_confirmations {cid}, by {args.by.strip()}).\n"
          f"Next: dry run with --pair {dup}:{keeper}, then --execute --plan <digest> --by <who approved>.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Merge duplicate leads with merge_lead(); deletes nothing.")
    ap.add_argument("--client")
    ap.add_argument("--all", action="store_true", help="with --auto: every MarketBase instance")
    ap.add_argument("--auto", action="store_true",
                    help="merge the whole queue now, no digest or approval")
    ap.add_argument("--pair", action="append", default=[], metavar="DUP:KEEPER",
                    help="a pair to merge, in order; default is the whole lead_merge_queue")
    ap.add_argument("--with-migration", action="store_true",
                    help="dry run only: apply schema/080 inside the rolled-back transaction first")
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--plan", help="the digest of the approved dry run (required with --execute)")
    ap.add_argument("--by", help="who approved the plan; recorded as lead_merges.merged_by")
    ap.add_argument("--retire-flags", action="store_true",
                    help="for merges made before 083: retire, audited, the keepers' flags naming their "
                         "merged dup. Dry run unless --execute --expect N")
    ap.add_argument("--clear-emails", action="store_true",
                    help="for merges made before 086: clear the merged dups' emails (keeper takes it or "
                         "files it as an identity). Dry run unless --execute --expect N")
    ap.add_argument("--expect", type=int, help="with --retire-flags / --clear-emails --execute: the approved count")
    ap.add_argument("--confirm", metavar="DUP:KEEPER",
                    help="record an operator's confirmation that DUP and KEEPER are one person "
                         "(needs --by and --reason); merges nothing")
    ap.add_argument("--reason", help="with --confirm: why the two rows are one person")
    args = ap.parse_args()
    if args.confirm:
        if not args.client or args.all or args.auto or args.pair or args.execute or args.retire_flags \
                or args.clear_emails or args.with_migration:
            sys.exit("--confirm takes only --client, --by and --reason")
        return confirm(args)
    if args.auto:
        if args.pair or args.execute or args.retire_flags or args.clear_emails or args.with_migration:
            sys.exit("--auto merges the whole queue on its own; it takes only --client or --all")
        if args.all == bool(args.client):
            sys.exit("--auto needs exactly one of --client X or --all")
        clients = lib.discover_instances() if args.all else [args.client]
        refused = 0
        for c in clients:
            try:
                refused += auto(c).get("refused", 0)
            except SystemExit as e:
                print(f"{c}: skipped: {e}", flush=True)
                refused += 1
        return 1 if refused else 0
    if not args.client:
        sys.exit("--client is required")
    if args.execute and (args.retire_flags or args.clear_emails) and args.expect is None:
        sys.exit("--execute needs --expect N from the dry run")
    if args.execute and not (args.retire_flags or args.clear_emails) and (not args.plan or not args.by or args.with_migration):
        sys.exit("--execute needs --plan <digest> from an approved dry run and --by <who approved>, and never --with-migration")

    conn = lib.connect(args.client)
    cur = conn.cursor()
    cur.execute("SET lock_timeout = '10s'")
    if args.retire_flags:
        return retire_flags(conn, cur, args)
    if args.clear_emails:
        return clear_emails(conn, cur, args)
    if args.with_migration:
        cur.execute(MIGRATION.read_text())
        print(f"(080 applied inside this transaction; it is rolled back)")

    cur.execute("""SELECT kind, count(*) FROM lead_identity_conflicts
                    WHERE resolved_by_merge IS NULL GROUP BY kind ORDER BY kind""")
    print("open conflicts by kind: " + (", ".join(f"{k} {n}" for k, n in cur.fetchall()) or "none")
          + "  (only linkedin_urn pairs are mergeable)")
    chosen = [tuple(p.split(":", 1)) + ("chosen by --pair",) for p in args.pair]
    triples = chosen or queue_pairs(cur)
    why = {(d, k): w for d, k, w in triples}
    pairs = [(d, k) for d, k, _ in triples]
    if not pairs:
        print("Nothing to merge: lead_merge_queue is empty.")
        conn.rollback()
        return 0

    results, failed = plan(cur, pairs)
    d = digest(results)
    conn.rollback()

    print(f"{args.client}: {len(pairs)} pair(s), {len(results)} planned, {len(failed)} refused")
    show(cur, results, failed, why)
    print(f"\nplan digest: {d}")

    if not args.execute:
        print("Dry run: nothing written. To merge, after approval: --execute --plan " + d)
        return 0
    if failed:
        sys.exit("Refusing to execute: some pairs were refused. Drop them with explicit --pair arguments.")
    if d != args.plan:
        sys.exit(f"Refusing to execute: the plan is now {d}, not the approved {args.plan}. Re-run the dry run.")

    for r in results:
        dup, keeper = r["dup"], r["keeper"]
        cur.execute("SELECT gen_random_uuid()::text")
        sid = cur.fetchone()[0]
        n_snap = snapshot(cur, sid, dup, keeper)
        cur.execute("SELECT merge_lead(%s, %s, %s)", (dup, keeper, args.by))
        m = cur.fetchone()[0]
        m = m if isinstance(m, dict) else json.loads(m)
        cur.execute("UPDATE lead_merges SET snapshot_ref = %s WHERE id = %s AND snapshot_ref IS NULL",
                    (f"merge_snapshot_rows:{sid}", m["id"]))
        if cur.rowcount != 1:
            raise RuntimeError(f"expected 1 lead_merges row for {dup}, got {cur.rowcount}")
        cur.execute("SELECT merged_into::text FROM leads WHERE id = %s", (dup,))
        if cur.fetchone()[0] != keeper:
            raise RuntimeError(f"{dup} is not merged into {keeper} after merge_lead")
        conn.commit()
        print(f"MERGED {dup} into {keeper}  (lead_merges {m['id']}, snapshot {sid}, {n_snap} rows)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
