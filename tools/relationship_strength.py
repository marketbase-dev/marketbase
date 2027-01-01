#!/usr/bin/env python3
"""relationship_strength.py - one Relationship Strength score, 0-100 with a tier, for everyone in an operator's network,
merged from every source the instance already stores about each person. Rules version rs-1.1.

Reads only what is stored. It calls no API, fetches nothing and spends nothing; a weekly re-run scores again from
whatever the syncs have stored since. Everyone in the network gets a number: a person with no stored sign of contact
scores 0, never a blank.

The network is every live lead with a lead_sources row under one of the --network-label labels (the operator's
connection list). The operator is the lead who knows them (--knower, a lead id, the suffix of the key) and the
outbound_operators rows of --operator (display name), whose chats and messages are read.

Parts (rules rs-1.1: rs-1.0 revised from the operator's first 20-person check; being connected, list tags and shared
connections no longer count, because none of them shows that the operator knows the person. The weights are still
Claude's choices, tuned to the operator's marks rather than set by the operator, so say so when quoting a score):
  whatsapp      1:1 chats (operator_chats direct). Two-way by volume: 1-4 messages 8, 5-19 15, 20-99 25, 100+ 35;
                +5 last under 12 months; halved when the last message is over 3 years old. One-way (only one side
                wrote) 2.
  email         operator_in_touch signal, email channel. Two-way: 1-4 6, 5-19 12, 20+ 20; +3 last under 12 months;
                halved over 3 years. One-way 1.
  linkedin_dm   lead_conversations / lead_messages. Two-way: 1-4 3, 5-19 6, 20-49 12, 50+ 18; +2 last under 12
                months; halved over 3 years. One-way 0.
  meetings      the operator's calendar meetings (operator_ties signal): 1 15, 2-3 25, 4+ 35; +5 last < 12 months
  events        events attended (luma / partiful guest rows): checked in once 5, twice or more 10; registering
                alone counts nothing
  groups        messaging groups shared with the operator: one of 10 or fewer members 12, under the small-group size 6,
                only larger groups 0
  engagement    LinkedIn likes and comments (lead_touches unipile:linkedin_*, post_engagements on the operator's posts):
                their comments on the operator's posts 1 3, 2-4 6, 5+ 10; their likes 2-5 1, 6-19 3, 20+ 5 (one like
                0); the operator's comments on theirs 1 2, 2+ 4; the operator's likes 0; cap 15
  history       shared jobs and schools from stored profiles (estimate_relationship_strength.shared_context: same
                employer at the same time, same school in the same years; huge employers only in the same city), cap
                30; else an earlier worked-together finding (operator_ties) 20
  marks         the operator's own marks on the person (lead_tags): connector:willing 20, connector:maxed 20,
                connector:warm 15, connector:pass_on_exploration 10, connector:cold -15, plus --mark TAG=POINTS;
                between -15 and 25. A mark is one part of the score; it never sets or overrides it.
  When two records hold the same thing (chats synced now and an older snapshot, or two snapshots on merged records;
  likes as touches and as post engagements), the larger one counts, never both.
  Total: the sum, between 0 and 100. Tiers: strong 40+, medium 20-39, weak below 20.

  A chat the sync holds on a separate record (a WhatsApp contact never joined to the person's LinkedIn record) does
  not count for that person until the two records are merged (merge_leads.py, pair_decisions.py). The dry run reports
  how many 1:1 chats sit on people outside the network, as a measure of that gap.

Writes (only with --write; the default is a dry run in a read-only transaction that writes nothing, and it reports how
many rows a write would supersede, retire and insert):
  one assertion per person, namespace `network`, key `relationship_strength:<knower lead id>` (schema 112), value =
  the score, notes = JSON {rules, tier, parts, why}, asserted_by relationship_strength@rs-1.1. A person whose score
  and notes are unchanged is left alone; otherwise the active row is soft-removed by id (rowcount asserted) and a new
  row inserted, with the run's inputs and counts as its evidence (one enrichment_calls row, api relationship_strength).
  A person no longer in the network has their active row soft-removed ("no longer in the network"). Inside the same
  transaction, before commit, every person in the network must hold exactly one active row under the key and nobody
  else any, or the run rolls back. Who may see which part is decided by the reading view, not here.

  python3 relationship_strength.py --client "Northwind" --knower <lead id> --operator "Ada Operator" \\
      --network-label "Ada Operator 1st-degree connections" --dry-run --sample 20 [--exclude <lead id>,...]
  python3 relationship_strength.py ... --write
"""
from __future__ import annotations

import argparse
import collections
import json
import random
import re
import sys
import uuid
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

RULES = "rs-1.1"
TOOL = f"relationship_strength@{RULES}"
KEY_PREFIX = "relationship_strength:"
TIERS = (("strong", 40), ("medium", 20), ("weak", 0))
DEFAULT_MARKS = (("connector:willing", 20), ("connector:maxed", 20), ("connector:warm", 15),
                 ("connector:pass_on_exploration", 10), ("connector:cold", -15))
SMALL_GROUP = 30          # fallback when the instance has no in_touch_small_group_size()
PART_ORDER = ("whatsapp", "email", "linkedin_dm", "meetings", "events", "groups", "engagement", "history", "marks")
OLD_DAYS = 3 * 365        # a chat whose last message is older than this counts half


@dataclass
class Rules:
    marks: dict = field(default_factory=lambda: dict(DEFAULT_MARKS))
    small_group: int = SMALL_GROUP


# ── pure helpers ───────────────────────────────────────────────────────────────
def _d(s) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def _recent(last, today: date) -> bool:
    d = _d(last)
    return bool(d and (today - d).days < 365)


def _old(last, today: date) -> bool:
    d = _d(last)
    return bool(d and (today - d).days > OLD_DAYS)


def tier(score: int) -> str:
    return next(name for name, low in TIERS if score >= low)


CHAT_RULES = {  # two-way points by message count (highest step first), one-way points, recency bonus, label
    "whatsapp": (((100, 35), (20, 25), (5, 15), (1, 8)), 2, 5, "WhatsApp messages"),
    "email": (((20, 20), (5, 12), (1, 6)), 1, 3, "emails"),
    "linkedin_dm": (((50, 18), (20, 12), (5, 6), (1, 3)), 0, 2, "LinkedIn messages"),
}


def part_chat(kind: str, from_them: int, from_op: int, last, today: date) -> tuple[int, str | None]:
    """Two-way chats count by volume and recency; a chat only one side wrote in barely counts."""
    steps, one, rec, label = CHAT_RULES[kind]
    them, op = from_them or 0, from_op or 0
    n = them + op
    if not n:
        return 0, None
    why = f"{n} {label} ({them} from them), last {str(last)[:10] if last else 'unknown'}"
    if not (them and op):
        return one, why + (", only from them" if them else ", only from the operator")
    p = next(pts for at, pts in steps if n >= at)
    if _recent(last, today):
        p += rec
    elif _old(last, today):
        p //= 2
        why += ", over 3 years ago"
    return p, why


def part_meetings(n: int, last, today: date) -> tuple[int, str | None]:
    if not n:
        return 0, None
    p = 15 if n == 1 else 25 if n <= 3 else 35
    p += 5 if _recent(last, today) else 0
    return p, f"{n} meeting{'' if n == 1 else 's'}, last {str(last)[:10] if last else 'unknown'}"


def part_events(checked_in: int) -> tuple[int, str | None]:
    """Only a check-in counts; registering for an event shows no contact."""
    if checked_in:
        return (5 if checked_in == 1 else 10), f"checked in at {checked_in} event{'' if checked_in == 1 else 's'}"
    return 0, None


def part_groups(smallest: int | None, n: int, small_limit: int) -> tuple[int, str | None]:
    if not n or not smallest:
        return 0, None
    p = 12 if smallest <= 10 else 6 if smallest < small_limit else 0
    return p, f"{n} shared group{'' if n == 1 else 's'}, smallest {smallest} members"


def part_engagement(likes_them: int, comments_them: int, likes_op: int, comments_op: int) -> tuple[int, str | None]:
    """Their comments on the operator's posts count most; a like is weak evidence and the operator's own likes none."""
    p, why = 0, []
    if comments_them:
        p += 3 if comments_them == 1 else 6 if comments_them <= 4 else 10
        why.append(f"{comments_them} comments on the operator's posts")
    if likes_them:
        p += 0 if likes_them == 1 else 1 if likes_them <= 5 else 3 if likes_them <= 19 else 5
        why.append(f"{likes_them} likes of the operator's posts")
    if comments_op:
        p += 2 if comments_op == 1 else 4
        why.append(f"the operator commented {comments_op} times on theirs")
    if likes_op:
        why.append(f"the operator liked {likes_op} of theirs")
    return min(15, p), ("; ".join(why) or None)


def part_shared_history(points: int, why: list, worked_together: bool) -> tuple[int, str | None]:
    if points:
        return min(30, points), "; ".join(why)
    if worked_together:
        return 20, "worked together (earlier finding)"
    return 0, None


def part_marks(tags: set, weights: dict) -> tuple[int, str | None]:
    hit = sorted(t for t in tags if t in weights)
    if not hit:
        return 0, None
    return max(-15, min(25, sum(weights[t] for t in hit))), "marked " + ", ".join(hit)


def parse_meetings(s) -> tuple[int, str | None]:
    m = re.match(r"(\d+) meetings?, last (\d{4}-\d{2}-\d{2})", s or "")
    return (int(m.group(1)), m.group(2)) if m else (0, None)


def parse_chat(s) -> tuple[int, int, str | None] | None:
    """'12 messages (5 from you), last 2026-05-08' -> (from them, from the operator, last)."""
    m = re.match(r"(\d+) messages? \((\d+) from you\), last (\d{4}-\d{2}-\d{2})", s or "")
    if not m:
        return None
    n, mine = int(m.group(1)), int(m.group(2))
    return n - mine, mine, m.group(3)


def _bigger_chat(a, b):
    """Two records of the same chat: the one with more messages counts."""
    if not a:
        return b
    if not b:
        return a
    return a if sum(a[:2]) >= sum(b[:2]) else b


def score_person(f: dict, today: date, rules: Rules) -> dict:
    """f: the stored facts of one person (see load_facts). Returns score, tier, parts and why."""
    parts, why = {}, []

    def put(name, res):
        p, w = res
        if p:
            parts[name] = p
            if w:
                why.append(w)
    for kind, older in (("whatsapp", "ties_whatsapp"), ("linkedin_dm", "ties_linkedin"), ("email", None)):
        c = _bigger_chat(f.get(kind), f.get(older) if older else None)
        if c:
            put(kind, part_chat(kind, c[0], c[1], c[2], today))
    n, last = f.get("meetings") or (0, None)
    put("meetings", part_meetings(n, last, today))
    put("events", part_events(f.get("events_checked_in", 0)))
    put("groups", part_groups(f.get("group_smallest"), f.get("groups", 0), rules.small_group))
    put("engagement", part_engagement(max(f.get("likes_from_them", 0), f.get("post_likes_from_them", 0)),
                                      max(f.get("comments_from_them", 0), f.get("post_comments_from_them", 0)),
                                      f.get("likes_from_operator", 0), f.get("comments_from_operator", 0)))
    put("history", part_shared_history(f.get("history_points", 0), f.get("history_why") or [],
                                       bool(f.get("worked_together"))))
    put("marks", part_marks(set(f.get("marks") or ()), rules.marks))
    total = max(0, min(100, sum(parts.values())))
    return {"score": total, "tier": tier(total), "parts": parts, "why": why}


def notes_for(r: dict) -> str:
    return json.dumps({"rules": RULES, "tier": r["tier"], "parts": r["parts"], "why": r["why"]},
                      sort_keys=True, ensure_ascii=False)


def live_id(lid, merged: dict):
    seen = set()
    while lid in merged and lid not in seen:
        seen.add(lid)
        lid = merged[lid]
    return lid


def add_fact(facts: dict, lid, name: str, n: int) -> None:
    d = facts.setdefault(lid, {})
    d[name] = d.get(name, 0) + (n or 0)


def add_chat(facts: dict, lid, kind: str, rec) -> None:
    """A chat (from them, from the operator, last); two chats of one merged person add up."""
    d = facts.setdefault(lid, {})
    old = d.get(kind)
    if not old:
        d[kind] = tuple(rec)
        return
    last = max((x for x in (old[2], rec[2]) if x), default=None, key=str)
    d[kind] = (old[0] + rec[0], old[1] + rec[1], last)


# ── writing ────────────────────────────────────────────────────────────────────
def write_plan(results: dict, active: list) -> tuple[list, list]:
    """results {lead id: {score, notes}}; active [(row id, lead id, value, notes)] under the key.
    Returns (row ids to soft-remove, [(lead id, value, notes)] to insert). A person with exactly one active row whose
    value and notes are unchanged is left alone."""
    by = collections.defaultdict(list)
    for row_id, lid, value, notes in active:
        by[lid].append((row_id, value, notes))
    remove, insert = [], []
    for lid, r in results.items():
        value, notes = str(r["score"]), r["notes"]
        rows = by.get(lid, [])
        if len(rows) == 1 and rows[0][1] == value and rows[0][2] == notes:
            continue
        remove += [row[0] for row in rows]
        insert.append((lid, value, notes))
    return remove, insert


def leavers(people: list, active: list) -> list:
    """Row ids of active rows under the key whose person is no longer in the network: their score is retired."""
    keep = set(people)
    return [row_id for row_id, lid, _, _ in active if lid not in keep]


def assert_one_active(people: list, counts: list) -> None:
    """counts [(lead id, active rows under the key)] for every subject holding one. Every person exactly one; no
    row on anyone else."""
    got = dict(counts)
    missing = [p for p in people if got.get(p, 0) == 0]
    many = [p for p, n in got.items() if n != 1]
    outside = set(got) - set(people)
    if missing or many or outside:
        raise RuntimeError(f"invariant broken: {len(missing)} people without an active row, {len(many)} with more "
                           f"than one, {len(outside)} rows on people outside the network")


# ── reporting ──────────────────────────────────────────────────────────────────
def report(results: dict) -> dict:
    scores = [r["score"] for r in results.values()]
    bands = collections.Counter()
    for s in scores:
        bands["100" if s == 100 else f"{s // 10 * 10}-{s // 10 * 10 + 9}"] += 1
    by_source = collections.Counter()
    for r in results.values():
        for p in r["parts"]:
            by_source[p] += 1
    return {"people": len(results), "unscored": sum(1 for r in results.values() if r.get("score") is None),
            "tiers": dict(collections.Counter(r["tier"] for r in results.values())),
            "bands": dict(sorted(bands.items(), key=lambda kv: int(kv[0].split("-")[0]))),
            "by_source": {k: by_source[k] for k in PART_ORDER if by_source[k]},
            "min": min(scores, default=None), "max": max(scores, default=None),
            "median": sorted(scores)[len(scores) // 2] if scores else None}


DIRECT = {"whatsapp", "email", "linkedin_dm", "meetings"}


def surprising(r: dict) -> str | None:
    """Why a person is worth a second look, or None."""
    p = r["parts"]
    if r["tier"] == "strong" and not DIRECT & set(p):
        return "strong without any direct message or meeting"
    if p.get("marks", 0) > 0 and r["tier"] == "weak":
        return "marked by the operator, still weak"
    if p.get("marks", 0) < 0 and r["tier"] != "weak":
        return "marked cold, still above weak"
    if r["tier"] == "weak" and p.get("history", 0) >= 10:
        return "worked or studied together, still weak"
    if r["tier"] != "strong" and p.get("whatsapp", 0) >= 25:
        return "20+ two-way WhatsApp messages, not strong"
    return None


def mix(r: dict) -> str:
    """The set of parts a score is made of, e.g. 'engagement+linkedin_dm'; 'none' for no stored contact."""
    return "+".join(sorted(r["parts"])) or "none"


def sample(results: dict, n: int = 20, seed: int = 1, exclude=()) -> list:
    """n people spread across the tiers (about a third each) and, inside each tier, across source mixes (one person
    per mix before a second of any, the biggest mix first), a few of them surprising. People in `exclude` (an earlier check) are never
    picked. Deterministic per seed."""
    rng = random.Random(seed)
    skip = {str(x) for x in exclude}
    ids = sorted((i for i in results if str(i) not in skip), key=str)
    by_reason = collections.defaultdict(list)
    for i in ids:
        if (why := surprising(results[i])):
            by_reason[why].append(i)
    for pool in by_reason.values():
        rng.shuffle(pool)
    picks, want = [], max(3, n // 6)
    while len(picks) < want and any(by_reason.values()):   # one of each kind of surprise before a second of any
        for why in sorted(by_reason):
            if by_reason[why] and len(picks) < want:
                picks.append(by_reason[why].pop())
    taken = set(picks)
    quota = {"strong": n * 3 // 10, "medium": n * 3 // 10}
    quota["weak"] = n - len(picks) - quota["strong"] - quota["medium"]
    for t, _ in TIERS:
        by_mix = collections.defaultdict(list)
        for i in ids:
            if results[i]["tier"] == t and i not in taken:
                by_mix[mix(results[i])].append(i)
        mixes = sorted(by_mix)
        rng.shuffle(mixes)
        mixes.sort(key=lambda m: -len(by_mix[m]))   # the biggest mix first (in the weak tier, usually 'none')
        for m in mixes:
            rng.shuffle(by_mix[m])
        got = 0
        while got < quota[t] and any(by_mix.values()):
            for m in mixes:
                if by_mix[m] and got < quota[t]:
                    i = by_mix[m].pop()
                    picks.append(i)
                    taken.add(i)
                    got += 1
    rest = [i for i in ids if i not in taken]
    picks += rng.sample(rest, min(len(rest), n - len(picks)))
    return sorted(picks[:n], key=lambda i: (-results[i]["score"], str(i)))


# ── database side ──────────────────────────────────────────────────────────────
def _merged(cur) -> dict:
    cur.execute("SELECT id, merged_into FROM leads WHERE merged_into IS NOT NULL")
    return dict(cur.fetchall())


def load_network(cur, labels: list, merged: dict, knower) -> list:
    cur.execute("SELECT DISTINCT lead_id FROM lead_sources WHERE source_label = ANY(%s)", (labels,))
    return sorted({live_id(r[0], merged) for r in cur.fetchall()} - {knower}, key=str)


def _has(cur, relation: str) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL", (relation,))
    return bool(cur.fetchone()[0])


def load_facts(cur, knower, operator: str, people: list, merged: dict) -> tuple[dict, int]:
    """Every stored fact per live person in `people`. Returns (facts, small-group size)."""
    want = set(people)
    facts: dict = {}

    def mine(lid):
        lid = live_id(lid, merged)
        return lid if lid in want else None
    cur.execute("SELECT id FROM outbound_operators WHERE display_name = %s", (operator,))
    ops = [r[0] for r in cur.fetchall()]
    if not ops:
        raise SystemExit(f"no outbound_operators rows named {operator!r}")

    # LinkedIn messages
    cur.execute("""SELECT c.lead_id, count(*) FILTER (WHERE m.direction = 'inbound'),
                          count(*) FILTER (WHERE m.direction = 'outbound'), max(m.sent_at)::date::text
                     FROM lead_conversations c JOIN lead_messages m ON m.conversation_id = c.id
                    WHERE c.channel = 'linkedin' AND c.operator_id = ANY(%s) GROUP BY 1""", (ops,))
    for lid, a, b, last in cur.fetchall():
        if (lid := mine(lid)):
            add_chat(facts, lid, "linkedin_dm", (a, b, last))

    # WhatsApp 1:1 chats
    if _has(cur, "operator_chats"):
        cur.execute("""WITH who AS (
                          SELECT DISTINCT ch.id AS chat_id, i.lead_id
                            FROM operator_chats ch
                            JOIN operator_chat_members m ON m.chat_id = ch.id AND NOT m.is_self
                            JOIN lead_identities i ON (i.kind = 'whatsapp_lid' AND i.value = m.provider_member_id)
                                                   OR (i.kind = 'whatsapp' AND i.value = m.phone)
                           WHERE ch.kind = 'direct' AND ch.operator_id = ANY(%s))
                       SELECT who.lead_id, count(*) FILTER (WHERE NOT mm.from_operator),
                              count(*) FILTER (WHERE mm.from_operator), max(mm.sent_at)::date::text
                         FROM who JOIN operator_chat_messages mm ON mm.chat_id = who.chat_id AND NOT mm.is_event
                        GROUP BY 1""", (ops,))
        for lid, a, b, last in cur.fetchall():
            if (lid := mine(lid)):
                add_chat(facts, lid, "whatsapp", (a, b, last))

    # email (the in-touch signal's email channel), newest signal per lead
    cur.execute("""SELECT DISTINCT ON (subject_lead_id) subject_lead_id, payload->'channels'->'email'
                     FROM signals WHERE enricher_name = 'operator_in_touch' AND payload->>'operator' = %s
                      AND payload->'channels' ? 'email' AND subject_lead_id IS NOT NULL
                    ORDER BY subject_lead_id, enriched_at DESC""", (operator,))
    for lid, e in cur.fetchall():
        if (lid := mine(lid)) and e:
            add_chat(facts, lid, "email", (int(e.get("from_them") or 0), int(e.get("from_operator") or 0),
                                           e.get("last")))

    # the earlier ties snapshot: calendar meetings, chats as of then, worked together
    cur.execute("""SELECT DISTINCT ON (subject_lead_id) subject_lead_id, payload->'signals'
                     FROM signals WHERE enricher_name = 'operator_ties' AND payload->>'operator' = %s
                      AND subject_lead_id IS NOT NULL ORDER BY subject_lead_id, enriched_at DESC""", (operator,))
    for lid, s in cur.fetchall():
        if not (lid := mine(lid)) or not s:
            continue
        d = facts.setdefault(lid, {})
        # two merged records can each hold a snapshot of the same history: the larger one counts, never the sum
        n, last = parse_meetings(s.get("calendar"))
        old_n, old_last = d.get("meetings") or (0, None)
        if n and (n, last or "") > (old_n, old_last or ""):    # more meetings win; on a tie, the later date
            d["meetings"] = (n, last)
        for k, name in (("whatsapp", "ties_whatsapp"), ("linkedin", "ties_linkedin")):
            c = parse_chat(s.get(k))
            if c:
                d[name] = _bigger_chat(d.get(name), c)
        if s.get("worked_together"):
            d["worked_together"] = True

    # likes and comments, both ways
    names = {"unipile:linkedin_post_reaction": "likes_from_them", "unipile:linkedin_post_comment": "comments_from_them",
             "unipile:linkedin_reaction_made": "likes_from_operator",
             "unipile:linkedin_comment_made": "comments_from_operator"}
    cur.execute("""SELECT lead_id, source, count(*) FROM lead_touches WHERE source = ANY(%s) AND rep = %s
                    GROUP BY 1, 2""", (list(names), operator))
    for lid, src, n in cur.fetchall():
        if (lid := mine(lid)):
            add_fact(facts, lid, names[src], n)
    cur.execute("""SELECT pe.lead_id, pe.engagement_type::text, count(*) FROM post_engagements pe
                     JOIN posts p ON p.id = pe.post_id WHERE p.poster_lead_id = %s GROUP BY 1, 2""", (knower,))
    for lid, kind, n in cur.fetchall():
        if (lid := mine(lid)) and kind in ("reaction", "comment"):
            add_fact(facts, lid, "post_likes_from_them" if kind == "reaction" else "post_comments_from_them", n)

    # shared messaging groups
    small = SMALL_GROUP
    cur.execute("SELECT to_regproc('in_touch_small_group_size') IS NOT NULL")
    if cur.fetchone()[0]:
        cur.execute("SELECT in_touch_small_group_size()")
        small = int(cur.fetchone()[0])
    if _has(cur, "collectives") and _has(cur, "operator_chats"):
        cur.execute("""WITH g AS (
                          SELECT c.id, (SELECT count(*) FROM collective_memberships x
                                         WHERE x.collective_id = c.id AND x.member_state = 'member') + 1 AS size
                            FROM collectives c JOIN operator_chats oc ON oc.id = c.operator_chat_id
                           WHERE c.kind = 'group' AND oc.operator_id = ANY(%s))
                       SELECT i.lead_id, count(DISTINCT g.id), min(g.size)
                         FROM g JOIN collective_memberships m ON m.collective_id = g.id AND m.member_state = 'member'
                         JOIN lead_identities i ON i.kind = m.member_kind AND i.value = m.member_value
                        GROUP BY 1""", (ops,))
        for lid, n, smallest in cur.fetchall():
            if (lid := mine(lid)):
                d = facts.setdefault(lid, {})
                d["groups"] = d.get("groups", 0) + n
                d["group_smallest"] = min(d.get("group_smallest") or smallest, smallest)

    # events
    cur.execute("""SELECT lead_id,
                          count(DISTINCT source_label) FILTER (WHERE raw_data->>'checked_in_at' IS NOT NULL
                                                                 OR raw_data->>'Checked in' = 'Yes')
                     FROM lead_sources WHERE source_type IN ('luma_event_guest', 'partiful_event_guest')
                    GROUP BY 1""")
    for lid, ci in cur.fetchall():
        if (lid := mine(lid)):
            add_fact(facts, lid, "events_checked_in", ci)

    # the operator's marks, read from lead_tags (only the tags named in the rules count)
    cur.execute("SELECT lead_id, tag FROM lead_tags")
    for lid, tag in cur.fetchall():
        if (lid := mine(lid)):
            facts.setdefault(lid, {}).setdefault("marks", set()).add(tag)

    load_history(cur, knower, facts, want, merged)
    return facts, small


def load_history(cur, knower, facts: dict, want: set, merged: dict) -> None:
    """Shared jobs and schools from stored profiles, scored by estimate_relationship_strength.shared_context."""
    import estimate_relationship_strength as E
    cur.execute("""SELECT DISTINCT ON (subject_lead_id, enricher_name) subject_lead_id, enricher_name,
                          jsonb_build_object('experiences', payload->'experiences', 'education', payload->'education',
                                             'positions', payload->'positions')
                     FROM signals WHERE enricher_name IN ('up2data_profile', 'blitz_person')
                      AND subject_lead_id = ANY(%s)
                    ORDER BY subject_lead_id, enricher_name, enriched_at DESC""", ([knower] + sorted(want, key=str),))
    sig = collections.defaultdict(dict)
    for lid, en, p in cur.fetchall():
        sig[live_id(lid, merged)][en] = p
    hkind, hp = E._signal(sig.get(knower, {}))
    if not hp:
        print("warning: no stored profile for the knower; shared jobs and schools are left out", file=sys.stderr)
        return
    hx, he = E.jobs(hp, hkind), E.schools(hp, hkind)
    E.load_orgs(cur, hx)
    for lid in want:
        ckind, cp = E._signal(sig.get(lid, {}))
        if not cp:
            continue
        pts, why, _ = E.shared_context(hx, he, E.jobs(cp, ckind), E.schools(cp, ckind))
        if pts:
            d = facts.setdefault(lid, {})
            d["history_points"], d["history_why"] = pts, why
        facts.setdefault(lid, {})["has_profile"] = True


def compute(cur, knower, operator: str, labels: list, rules: Rules, today: date) -> tuple:
    """Returns (the knower's live lead id, the people, their results, their facts)."""
    merged = _merged(cur)
    knower = live_id(uuid.UUID(str(knower)), merged)
    people = load_network(cur, labels, merged, knower)
    if not people:
        raise SystemExit(f"nobody in the network labels {labels}")
    facts, rules.small_group = load_facts(cur, knower, operator, people, merged)
    results = {}
    for lid in people:
        r = score_person(facts.get(lid, {}), today, rules)
        r["notes"] = notes_for(r)
        results[lid] = r
    return knower, people, results, facts


def _supersede(cur, ids: list, reason: str) -> None:
    for i in range(0, len(ids), 1000):
        chunk = ids[i:i + 1000]
        cur.execute("""UPDATE assertions SET removed_at = now(), removed_by = %s, removed_reason = %s
                        WHERE id = ANY(%s) AND removed_at IS NULL""", (TOOL, reason, chunk))
        if cur.rowcount != len(chunk):
            raise RuntimeError(f"{reason}: expected {len(chunk)} rows, got {cur.rowcount}")


def plan(cur, knower, people: list, results: dict) -> tuple[list, list, list]:
    """What a write would do, read only: (row ids to supersede, row ids to retire because the person left the network,
    [(lead id, value, notes)] to insert). The dry run reports the counts; write() carries them out."""
    key = KEY_PREFIX + str(knower)
    cur.execute("""SELECT id, subject_lead_id, value, notes FROM assertions
                    WHERE namespace = 'network' AND key = %s AND removed_at IS NULL""", (key,))
    active = cur.fetchall()
    gone = leavers(people, active)
    gone_set = set(gone)
    remove, insert = write_plan(results, [a for a in active if a[0] not in gone_set])
    return remove, gone, insert


def outside_chats(cur, operator: str, people: list, merged: dict) -> dict:
    """1:1 chats of the operator whose other side is not a person in the network: their messages count for nobody
    here. Some are people the operator never connected with on LinkedIn; others are the same person on a record never
    joined to their LinkedIn record (merge_leads.py, pair_decisions.py). Read only."""
    if not _has(cur, "operator_chats"):
        return {"chats": 0, "chats_20_plus": 0}
    want = set(people)
    cur.execute("""SELECT ch.id, array_agg(DISTINCT i.lead_id) FILTER (WHERE i.lead_id IS NOT NULL),
                          (SELECT count(*) FROM operator_chat_messages mm WHERE mm.chat_id = ch.id AND NOT mm.is_event)
                     FROM operator_chats ch
                     JOIN outbound_operators o ON o.id = ch.operator_id AND o.display_name = %s
                     JOIN operator_chat_members m ON m.chat_id = ch.id AND NOT m.is_self
                     LEFT JOIN lead_identities i ON (i.kind = 'whatsapp_lid' AND i.value = m.provider_member_id)
                                                 OR (i.kind = 'whatsapp' AND i.value = m.phone)
                    WHERE ch.kind = 'direct' GROUP BY ch.id""", (operator,))
    chats = big = 0
    for _, leads, n in cur.fetchall():
        if not any(live_id(x, merged) in want for x in (leads or [])):
            chats += 1
            big += 1 if n >= 20 else 0
    return {"chats": chats, "chats_20_plus": big}


def write(cur, knower, people: list, results: dict, run: dict) -> tuple[int, int, int]:
    """knower: the live lead id compute() returned. run: {labels, as_of, report}, kept as the run's evidence row.
    Returns (superseded, retired because no longer in the network, inserted)."""
    key = KEY_PREFIX + str(knower)
    remove, gone, insert = plan(cur, knower, people, results)
    _supersede(cur, remove, "superseded")
    _supersede(cur, gone, "no longer in the network")
    if insert:
        # an observation needs evidence (schema 072): one enrichment_calls row records this run's inputs and counts
        cur.execute("""INSERT INTO enrichment_calls (lead_id, api, endpoint, params, success, response, cost)
                       VALUES (%s, 'relationship_strength', 'run', %s::jsonb, true, %s::jsonb, 0) RETURNING id""",
                    (knower, json.dumps({"rules": RULES, "knower": str(knower), "network_labels": run["labels"],
                                         "as_of": run["as_of"]}),
                     json.dumps(run["report"], default=str)))
        evidence = cur.fetchone()[0]
    for i in range(0, len(insert), 1000):
        chunk = insert[i:i + 1000]
        cur.execute("""INSERT INTO assertions (subject_lead_id, namespace, key, value, notes, kind, asserted_by,
                                               evidence_enrichment_call_id)
                       SELECT s, 'network', %s, v, n, 'observation', %s, %s
                         FROM unnest(%s::uuid[], %s::text[], %s::text[]) AS t(s, v, n)""",
                    (key, TOOL, evidence, [c[0] for c in chunk], [c[1] for c in chunk], [c[2] for c in chunk]))
        if cur.rowcount != len(chunk):
            raise RuntimeError(f"inserting: expected {len(chunk)} rows, got {cur.rowcount}")
    cur.execute("""SELECT subject_lead_id, count(*) FROM assertions
                    WHERE namespace = 'network' AND key = %s AND removed_at IS NULL GROUP BY 1""", (key,))
    assert_one_active(people, cur.fetchall())
    return len(remove), len(gone), len(insert)


def _weights(pairs: list) -> dict:
    out = {}
    for s in pairs or []:
        tag, _, n = s.rpartition("=")
        if not tag:
            raise SystemExit(f"expected TAG=POINTS, got {s!r}")
        out[tag] = int(n)
    return out


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from lib import connect
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--client", required=True)
    ap.add_argument("--knower", required=True, help="lead id of the operator who knows them (the key's suffix)")
    ap.add_argument("--operator", required=True, help="outbound_operators.display_name of the same operator")
    ap.add_argument("--network-label", action="append", required=True,
                    help="lead_sources label of the operator's connection list (repeatable)")
    ap.add_argument("--mark", action="append", default=[], help="an extra operator mark, TAG=POINTS (repeatable)")
    ap.add_argument("--as-of", default=None, help="the date recency is measured from (default today)")
    ap.add_argument("--sample", type=int, default=0, help="print N sample people with their parts")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--exclude", action="append", default=[],
                    help="lead ids never to sample, comma-separated or repeated (the people of an earlier check)")
    ap.add_argument("--show", action="append", default=[],
                    help="lead ids to print with their parts, comma-separated or repeated (to follow a check's people)")
    ap.add_argument("--json", action="store_true", help="print the report (and sample) as JSON")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", help="the default: read-only transaction, nothing written")
    g.add_argument("--write", action="store_true", help="write the scores")
    a = ap.parse_args()
    rules = Rules(marks={**dict(DEFAULT_MARKS), **_weights(a.mark)})
    today = date.fromisoformat(a.as_of) if a.as_of else date.today()
    conn = connect(a.client)
    cur = conn.cursor()
    if not a.write:
        cur.execute("SET TRANSACTION READ ONLY")
    knower, people, results, facts = compute(cur, a.knower, a.operator, a.network_label, rules, today)
    rep = report(results)
    rep.update(rules=RULES, as_of=today.isoformat(), with_profile=sum(1 for f in facts.values() if f.get("has_profile")))
    rep["outside_chats"] = outside_chats(cur, a.operator, people, _merged(cur))
    out = {"report": rep}
    split = lambda vals: [x.strip() for v in vals for x in v.split(",") if x.strip()]  # noqa: E731

    def describe(ids):
        cur.execute("SELECT id, name, current_company, current_title, linkedin_url FROM leads WHERE id = ANY(%s)",
                    (ids,))
        info = {r[0]: r[1:] for r in cur.fetchall()}
        return [{"lead_id": str(i), "name": info[i][0], "company": info[i][1], "title": info[i][2],
                 "linkedin_url": info[i][3], "score": results[i]["score"], "tier": results[i]["tier"],
                 "parts": results[i]["parts"], "why": results[i]["why"],
                 "surprising": surprising(results[i])} for i in ids]
    if a.sample:
        merged = _merged(cur)
        exclude = []
        for x in split(a.exclude):   # an id merged away since the earlier check stands for the person it became
            try:
                exclude.append(str(live_id(uuid.UUID(x), merged)))
            except ValueError:
                raise SystemExit(f"--exclude: not a lead id: {x!r}")
        outside = [x for x in exclude if x not in {str(i) for i in results}]
        if outside:
            print(f"warning: --exclude ids not in the network: {', '.join(outside)}", file=sys.stderr)
        out["sample"] = describe(sample(results, a.sample, a.seed, exclude))
    if a.show:
        by_str = {str(i): i for i in results}
        missing = [x for x in split(a.show) if x not in by_str]
        if missing:
            print(f"warning: not in the network (merged away or left): {', '.join(missing)}", file=sys.stderr)
        out["show"] = describe([by_str[x] for x in split(a.show) if x in by_str])
    if not a.write:
        sup, gone, ins = plan(cur, knower, people, results)
        rep["would_write"] = {"supersede": len(sup), "retire": len(gone), "insert": len(ins)}
    if a.write:
        removed, retired, inserted = write(cur, knower, people, results,
                                           {"labels": a.network_label, "as_of": rep["as_of"], "report": rep})
        conn.commit()
        rep.update(removed=removed, retired=retired, inserted=inserted)
    else:
        conn.rollback()
    if a.json:
        print(json.dumps(out, indent=1, default=str, ensure_ascii=False))
    else:
        print(f"Relationship Strength {RULES}, as of {rep['as_of']}: {rep['people']} people, unscored {rep['unscored']}")
        print(f"  score min {rep['min']}, median {rep['median']}, max {rep['max']}")
        print("  tiers:", ", ".join(f"{k} {v}" for k, v in sorted(rep["tiers"].items())))
        print("  bands:", ", ".join(f"{k}: {v}" for k, v in rep["bands"].items()))
        print("  people scored from each source:")
        for k, v in rep["by_source"].items():
            print(f"    {k:<12} {v}")
        oc = rep["outside_chats"]
        print(f"  1:1 chats with someone outside the network: {oc['chats']} ({oc['chats_20_plus']} with 20+ messages)")
        for s in out.get("sample", []) + out.get("show", []):
            print(f"  {s['score']:>3} {s['tier']:<6} {(s['name'] or '')[:28]:<28} {s['parts']}")
        if a.write:
            print(f"wrote: {rep['removed']} superseded, {rep['retired']} retired (left the network), "
                  f"{rep['inserted']} inserted")
        else:
            w = rep["would_write"]
            print(f"dry run: nothing written. --write would supersede {w['supersede']}, retire {w['retire']} "
                  f"and insert {w['insert']} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
