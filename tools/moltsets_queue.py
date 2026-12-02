#!/usr/bin/env python3
"""The MoltSets enrichment queue: who to enrich first, and how far the queue has got.

MoltSets bills per found record and the plan decides how many records may be asked for, so an instance's own
network is enriched in priority tiers, a few at a time, and a re-run carries on where the last one stopped.
Nothing here depends on the plan: the limits come from /get_account at run time (see tools/moltsets.py), so
the same command works on the free plan today and on a larger or unlimited plan later.

Tiers, built from stored data and de-duplicated top-down (a lead appears in its FIRST tier only):

  1  operator_ties signals with tier 'strong' or 'medium' (the people the operator is demonstrably close to)
  2  people who reacted to the operator's own posts (lead_sources.source_label ending " (own posts)", or the label
     given with --own-posts-label), kept only when they are in the network, in touch, or have an ICP-or-connector title
  3  tag `operator:in_touch` AND an ICP-or-connector title
  4  the rest of the network (lead_sources.source_type 'founder_network_export') with such a title
  5  the rest of the network

Order inside a tier: tie strength (strong, then medium, then the rest), then ICP fit before connector fit before
neither, then the most recent connection first.

The title test is ONE regex pair below (ICP_TITLE_RE, CONNECTOR_TITLE_RE), applied to current_title and headline,
case-insensitively. It is a heuristic for ordering and for tiers 2-4, not a verdict about anyone.

    python3 moltsets_queue.py --client "<instance>" --plan                    # tier sizes, done X of Y, tokens that would be used
    python3 moltsets_queue.py --client "<instance>" --execute [--max-records N] [--tier N ...]

--execute enriches tier 1 first, then 2, and so on, until the cap or the reserve is reached (see
moltsets_enrich_people.py for what is written). Each run is recorded the way harvest_log.py records one (namespace 'harvest', key
'moltsets_enrich', on the operator's own lead); a second run's row needs --supersede-previous because the database allows one active row per
subject, namespace and key (the earlier row is stamped removed, "superseded by <new id>", and stays as history).
"Done" in the plan is counted from the data itself (a moltsets_person signal), never from the run log.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import moltsets  # noqa: E402
import moltsets_enrich_people as enrich  # noqa: E402
from lib import connect  # noqa: E402

# ----------------------------------------------------------------------------------- the title test

# ICP buyers: CRO, chief revenue; VP / Head / Director of sales, marketing, growth, revenue, demand gen, RevOps,
# sales operations, GTM, go-to-market, business development; and SDR, BDR, RevOps, GTM, go-to-market, demand gen,
# sales operations, business development on their own.
_FIELDS = r"(?:sales|marketing|growth|revenue|demand gen\w*|rev ?ops|sales op(?:s|erations)\b|gtm|go[- ]to[- ]market|business development|biz ?dev)"
ICP_TITLE_RE = re.compile(
    r"\bcro\b"
    r"|\bchief revenue\b"
    r"|\b(?:vp|vice president|head|director)\b[\w\s,&/-]{0,25}?\b" + _FIELDS +
    r"|\brev ?ops\b|\bsales op(?:s|erations)\b|\bgtm\b|go[- ]to[- ]market|\bsdr\b|\bbdr\b|business development|demand gen\w*",
    re.I)

# Connectors: people who introduce, fund or advise.
CONNECTOR_TITLE_RE = re.compile(
    r"\bventures?\b|\bvc\b|\binvestors?\b|\bangel\b|\b(?:general|managing) partner\b"
    r"|\badvis(?:or|er|ory)\b|\bfractional\b|\bconsult(?:ant|ing)\b|\bagency\b|\bcommunit(?:y|ies)\b|\bpodcast\w*|\bcoach\w*",
    re.I)


def title_fit(title: str | None, headline: str | None) -> str | None:
    """'icp' when the title or headline matches ICP_TITLE_RE, else 'connector' when it matches CONNECTOR_TITLE_RE, else None."""
    text = f"{title or ''} | {headline or ''}"
    if ICP_TITLE_RE.search(text):
        return "icp"
    if CONNECTOR_TITLE_RE.search(text):
        return "connector"
    return None


TIER_NAMES = {1: "operator ties strong/medium", 2: "reacted to own posts", 3: "in touch + ICP/connector title",
              4: "network + ICP/connector title", 5: "rest of the network"}
STRENGTH_RANK = {"strong": 0, "medium": 1}
FIT_RANK = {"icp": 0, "connector": 1, None: 2}
HARVEST_KEY = "moltsets_enrich"
TOOL, VERSION = "moltsets_queue.py", "1.0"


# ------------------------------------------------------------------------------------- tier building

def _ms(value) -> float | None:
    try:
        return float(value) / 1000.0
    except (TypeError, ValueError):
        return None


def _csv_date(value) -> float | None:
    try:
        return datetime.strptime((value or "").strip(), "%d %b %Y").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def build_tiers(ties: dict, own_posts: set, network: dict, in_touch: set, leads: dict) -> dict[int, list[dict]]:
    """Pure function of the stored facts, so it is testable without a database.

    ties:     {lead_id: (tier, connected_at_seconds | None)}   latest operator_ties signal per lead
    own_posts: lead ids that reacted to the operator's own posts
    network:  {lead_id: connected_at_seconds | None}           founder_network_export members
    in_touch: lead ids tagged operator:in_touch
    leads:    {lead_id: (current_title, headline)}             live (unmerged) leads only
    Returns {1..5: [{lead_id, tier, strength, fit, connected_at}]} in queue order."""
    out = {t: [] for t in TIER_NAMES}
    placed = set()
    ids = set(ties) | own_posts | set(network) | in_touch
    for lid in ids:
        if lid not in leads:
            continue
        title, headline = leads[lid]
        fit = title_fit(title, headline)
        tie = ties.get(lid)
        strength = tie[0] if tie and tie[0] in STRENGTH_RANK else None
        connected = max([c for c in ((tie or (None, None))[1], network.get(lid)) if c is not None], default=None)
        if strength:
            tier = 1
        elif lid in own_posts and (lid in network or lid in in_touch or fit):
            tier = 2
        elif lid in in_touch and fit:
            tier = 3
        elif lid in network and fit:
            tier = 4
        elif lid in network:
            tier = 5
        else:
            continue
        if lid in placed:
            continue
        placed.add(lid)
        out[tier].append({"lead_id": lid, "tier": tier, "strength": strength, "fit": fit, "connected_at": connected})
    for rows in out.values():
        rows.sort(key=lambda r: (STRENGTH_RANK.get(r["strength"], 2), FIT_RANK[r["fit"]],
                                 -(r["connected_at"] if r["connected_at"] is not None else float("-inf")), str(r["lead_id"])))
    return out


def load_facts(cur, own_posts_label: str | None = None) -> tuple:
    cur.execute("""SELECT DISTINCT ON (subject_lead_id) subject_lead_id, payload->>'tier', payload->>'connected_at'
                     FROM signals WHERE enricher_name = 'operator_ties' AND subject_lead_id IS NOT NULL
                    ORDER BY subject_lead_id, enriched_at DESC, id DESC""")
    ties = {r[0]: (r[1], _ms(r[2])) for r in cur.fetchall()}
    if own_posts_label:
        cur.execute("SELECT DISTINCT lead_id FROM lead_sources WHERE source_label = %s", (own_posts_label,))
    else:
        cur.execute("SELECT DISTINCT lead_id FROM lead_sources WHERE source_label LIKE %s", ("% (own posts)",))
    own_posts = {r[0] for r in cur.fetchall()}
    cur.execute("""SELECT lead_id, raw_data->>'created_at', raw_data->>'Connected On', source_date
                     FROM lead_sources WHERE source_type = 'founder_network_export'""")
    network: dict = {}
    for lid, created_ms, csv_on, source_date in cur.fetchall():
        ts = _ms(created_ms) or _csv_date(csv_on)
        if ts is None and source_date is not None:
            ts = datetime(source_date.year, source_date.month, source_date.day, tzinfo=timezone.utc).timestamp()
        if lid not in network or (ts is not None and (network[lid] is None or ts > network[lid])):
            network[lid] = ts
    cur.execute("SELECT DISTINCT lead_id FROM lead_tags WHERE tag = 'operator:in_touch'")
    in_touch = {r[0] for r in cur.fetchall()}
    want = list(set(ties) | own_posts | set(network) | in_touch)
    leads = {}
    for i in range(0, len(want), 5000):
        cur.execute("SELECT id, current_title, headline FROM leads WHERE id = ANY(%s) AND merged_into IS NULL", (want[i:i + 5000],))
        leads.update({r[0]: (r[1], r[2]) for r in cur.fetchall()})
    return ties, own_posts, network, in_touch, leads


def compute_tiers(cur, own_posts_label: str | None = None) -> dict[int, list[dict]]:
    """The five tiers with each lead's vanity LinkedIn URL attached (None when it has none to look up)."""
    tiers = build_tiers(*load_facts(cur, own_posts_label))
    urls = enrich.vanity_urls(cur, [r["lead_id"] for rows in tiers.values() for r in rows])
    for rows in tiers.values():
        for r in rows:
            r["url"] = urls.get(r["lead_id"])
    return tiers


def tier_leads(cur, tiers: list[int], own_posts_label: str | None = None) -> list[dict]:
    """The leads of the given tiers in queue order: [{lead_id, url, tier, ...}]."""
    computed = compute_tiers(cur, own_posts_label)
    return [r for t in sorted(set(tiers)) for r in computed[t]]


# --------------------------------------------------------------------------------------------- plan

def tier_progress(conn, tiers: dict[int, list[dict]], include_experience: bool = False) -> dict:
    out = {}
    for t, rows in tiers.items():
        cls = enrich.classify(conn, rows, include_experience)
        out[t] = {"name": TIER_NAMES[t], "size": len(rows), "found": len(cls["done"]), "not_found": len(cls["missed"]),
                  "done": len(cls["done"]) + len(cls["missed"]), "cached_to_apply": len(cls["cached"]),
                  "to_fetch": len(cls["todo"]), "no_vanity_url": len(cls["no_url"])}
    return out


def owner_lead(cur, override: str | None = None):
    """The operator's own lead: the one live lead that holds the member URN of the instance's active LinkedIn
    operator (outbound_operators). None when it cannot be told apart (the run is then not recorded)."""
    if override:
        cur.execute("SELECT id FROM leads WHERE id = %s AND merged_into IS NULL", (override,))
    else:
        cur.execute("""SELECT DISTINCT l.id FROM leads l JOIN outbound_operators o
                         ON o.channel = 'linkedin' AND o.is_active AND o.channel_identifier IN (l.linkedin_urn, l.member_urn)
                        WHERE l.merged_into IS NULL""")
    rows = cur.fetchall()
    return rows[0][0] if len(rows) == 1 else None


def last_run(cur, owner):
    """The harvest/moltsets_enrich row that is current (the active one; else the newest superseded one): its value + 'asserted_at'."""
    if owner is None:
        return None
    cur.execute("""SELECT value, asserted_at FROM assertions WHERE subject_lead_id = %s AND namespace = 'harvest' AND key = %s
                    ORDER BY (removed_at IS NULL) DESC, asserted_at DESC, id DESC LIMIT 1""", (owner, HARVEST_KEY))
    row = cur.fetchone()
    return None if not row else {**json.loads(row[0]), "asserted_at": row[1].isoformat()}


def print_plan(progress: dict, acct, cap, prior) -> None:
    for t, p in progress.items():
        print(f"tier {t}: done {p['done']} of {p['size']}  ({p['name']}; found {p['found']}, no profile {p['not_found']}, "
              f"cached to apply {p['cached_to_apply']}, to fetch {p['to_fetch']}, no vanity URL {p['no_vanity_url']})")
    todo = sum(p["to_fetch"] for p in progress.values())
    print(f"plan {acct.plan}: token balance {'unlimited' if acct.unlimited else acct.token_balance}; "
          f"{todo} profiles to fetch; --execute would use at most "
          f"{todo if cap is None else min(todo, cap)} tokens (a miss costs 0)")
    for w in acct.windows:
        print(f"  window {w['name']}: {w['remaining']} left, resets {w['resets_at']}")
    if prior:
        print(f"last recorded run: {prior.get('run_at')} - {prior.get('items_new')} profiles found, "
              f"{prior.get('credits_spent')} tokens, tiers {json.dumps(prior.get('tiers'))}")


# ------------------------------------------------------------------------------------------ execute

def record_run(cur, owner, report: dict, progress: dict, supersede: bool) -> str:
    """One harvest/moltsets_enrich observation on the operator's lead, written the way harvest_log.record writes
    one (the same assertions row; the tag registered if this instance has not seen the key). Evidence: the newest
    lookup call. uq_assertions_active allows ONE active row per subject, namespace and key, so a later run's row
    is refused unless `supersede` is set, which stamps the earlier row removed ('superseded by <new id>'); the
    earlier row stays as history. Returns a one-line note for the log."""
    if owner is None:
        return "run not recorded: the operator's own lead could not be identified"
    cur.execute("""SELECT id FROM enrichment_calls WHERE api = %s AND endpoint = %s AND success ORDER BY fetched_at DESC LIMIT 1""",
                (moltsets.API, moltsets.EP_LOOKUP))
    ev = cur.fetchone()
    if not ev:
        return "run not recorded: no lookup call to cite as evidence"
    fetch = report.get("fetch") or {}
    value = {"run_at": datetime.now(timezone.utc).isoformat(), "newest_item_at": None,
             "items_seen": fetch.get("found", 0) + fetch.get("not_found", 0), "items_new": fetch.get("found", 0),
             "credits_spent": fetch.get("tokens_spent", 0), "tool": TOOL, "tool_version": VERSION,
             "plan": report.get("plan_after"), "balance_after": report.get("balance_after"),
             "tiers": {str(t): {"done": p["done"], "of": p["size"]} for t, p in progress.items()}}
    cur.execute("""INSERT INTO tag_definitions (namespace, key, entity_type, layer, kind, description)
                   VALUES ('harvest', %s, 'lead', 'attribute', 'observation', %s)
                   ON CONFLICT (namespace, key, entity_type) DO NOTHING""",
                (HARVEST_KEY, "Run record of a MoltSets enrichment run (moltsets_queue.py). value = JSON {run_at, items_seen "
                              "(lookups answered), items_new (profiles found), credits_spent (tokens), plan, balance_after, "
                              "tiers: {n: {done, of}}}. Evidence: the newest lookup call."))
    cur.execute("""SELECT id FROM assertions WHERE subject_lead_id = %s AND namespace = 'harvest' AND key = %s AND removed_at IS NULL""",
                (owner, HARVEST_KEY))
    active = [r[0] for r in cur.fetchall()]
    if len(active) > 1:
        raise RuntimeError(f"{len(active)} active harvest/{HARVEST_KEY} rows")
    if active and not supersede:
        return (f"run not recorded: harvest/{HARVEST_KEY} already has an active row (one per subject is allowed); "
                "pass --supersede-previous to stamp it superseded and record this run")
    if active:
        cur.execute("""UPDATE assertions SET removed_at = now(), removed_by = %s, removed_reason = 'superseded'
                        WHERE id = %s AND removed_at IS NULL""", (TOOL, active[0]))
        if cur.rowcount != 1:
            raise RuntimeError(f"superseding {active[0]}: expected 1 row, got {cur.rowcount}")
    cur.execute("""INSERT INTO assertions (subject_lead_id, namespace, key, value, kind, asserted_by, evidence_enrichment_call_id)
                   VALUES (%s, 'harvest', %s, %s, 'observation', %s, %s) RETURNING id""",
                (owner, HARVEST_KEY, json.dumps(value), TOOL, ev[0]))
    new_id = cur.fetchone()[0]
    if active:
        cur.execute("UPDATE assertions SET removed_reason = %s WHERE id = %s AND removed_at IS NOT NULL",
                    (f"superseded by {new_id}", active[0]))
        if cur.rowcount != 1:
            raise RuntimeError(f"stamping supersession on {active[0]}: expected 1 row, got {cur.rowcount}")
    cur.execute("""SELECT array_agg(id) FROM assertions WHERE subject_lead_id = %s AND namespace = 'harvest' AND key = %s
                      AND removed_at IS NULL""", (owner, HARVEST_KEY))
    if cur.fetchone()[0] != [new_id]:
        raise RuntimeError("after the write the active harvest row is not the new one")
    return f"run recorded: harvest/{HARVEST_KEY} {new_id}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--client", required=True)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="the default")
    mode.add_argument("--execute", action="store_true")
    ap.add_argument("--tier", type=int, action="append", choices=range(1, 6), help="only these tiers (default: all, in order)")
    ap.add_argument("--max-records", type=int, help="cap on records charged this run (default: balance minus reserve)")
    ap.add_argument("--include-experience", action="store_true")
    ap.add_argument("--own-posts-label", help="exact lead_sources.source_label for tier 2 (default: any label ending ' (own posts)')")
    ap.add_argument("--supersede-previous", action="store_true", help="stamp the previous run record removed ('superseded by <new>')")
    a = ap.parse_args(argv)
    conn = connect(a.client)
    cur = conn.cursor()
    tiers = compute_tiers(cur, a.own_posts_label)
    chosen = sorted(set(a.tier or tiers))
    progress = tier_progress(conn, {t: tiers[t] for t in chosen}, a.include_experience)
    owner = owner_lead(cur)
    prior = last_run(cur, owner)
    conn.commit()
    acct = moltsets.account(conn)
    cap = a.max_records if a.max_records is not None else acct.usable_tokens()
    print_plan(progress, acct, cap, prior)
    if not a.execute:
        return 0
    leads = [r for t in chosen for r in tiers[t]]
    args = argparse.Namespace(client=a.client, tier=chosen, leads_file=None, execute=True, max_records=a.max_records,
                              include_experience=a.include_experience)
    report = enrich.run(conn, args, leads=leads)
    after = tier_progress(conn, {t: tiers[t] for t in chosen}, a.include_experience)
    conn.commit()
    for t, p in after.items():
        print(f"tier {t}: done {p['done']} of {p['size']}")
    try:
        note = record_run(conn.cursor(), owner, report, after, a.supersede_previous)
        conn.commit()
    except RuntimeError as exc:
        conn.rollback()
        note = f"run not recorded: {exc}"
    print(note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
