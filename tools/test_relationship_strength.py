#!/usr/bin/env python3
"""Tests for relationship_strength.py: pure functions, no database, no network. Every name, id and value is invented.

  python3 tools/test_relationship_strength.py
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import relationship_strength as R  # noqa: E402

TODAY = date(2030, 6, 1)
RECENT = "2030-03-01"
OLD = "2025-01-01"        # over 3 years before TODAY
MID = "2028-06-01"        # two years before TODAY


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def pts(part):
    return part[0]


# ── the parts, one rule each ────────────────────────────────────────────────────
def test_chat_parts():
    check(pts(R.part_chat("whatsapp", 0, 0, None, TODAY)) == 0, "no messages, no points")
    check(pts(R.part_chat("whatsapp", 1, 2, MID, TODAY)) == 8, "two-way WhatsApp, 1-4 messages: 8")
    check(pts(R.part_chat("whatsapp", 1, 2, RECENT, TODAY)) == 13, "and recent: 8+5")
    check(pts(R.part_chat("whatsapp", 10, 10, MID, TODAY)) == 25, "20-99: 25")
    check(pts(R.part_chat("whatsapp", 300, 290, RECENT, TODAY)) == 40, "100+, recent: 35+5")
    check(pts(R.part_chat("whatsapp", 10, 10, OLD, TODAY)) == 12, "over 3 years old: halved, 25 -> 12")
    check(pts(R.part_chat("whatsapp", 0, 4, RECENT, TODAY)) == 2, "one-way WhatsApp: 2, no bonus")
    check(pts(R.part_chat("email", 6, 6, RECENT, TODAY)) == 15, "two-way email 5-19, recent: 12+3")
    check(pts(R.part_chat("email", 3, 0, RECENT, TODAY)) == 1, "one-way email: 1")
    check(pts(R.part_chat("linkedin_dm", 1, 1, OLD, TODAY)) == 1, "two old LinkedIn messages: 3 halved")
    check(pts(R.part_chat("linkedin_dm", 20, 19, RECENT, TODAY)) == 14, "LinkedIn 20-49, recent: 12+2")
    check(pts(R.part_chat("linkedin_dm", 0, 2, RECENT, TODAY)) == 0, "one-way LinkedIn (unanswered outreach): 0")
    p, why = R.part_chat("whatsapp", 3, 4, OLD, TODAY)
    check("7 WhatsApp messages" in why and "3 from them" in why and "over 3 years" in why,
          f"evidence names the counts and the age: {why}")
    check("only from the operator" in R.part_chat("whatsapp", 0, 2, RECENT, TODAY)[1], "one-way says which way")


def test_meetings():
    check(pts(R.part_meetings(0, None, TODAY)) == 0, "no meetings")
    check(pts(R.part_meetings(1, OLD, TODAY)) == 15, "one meeting 15")
    check(pts(R.part_meetings(3, OLD, TODAY)) == 25, "2-3 meetings 25")
    check(pts(R.part_meetings(6, RECENT, TODAY)) == 40, "4+ meetings and recent 35+5")


def test_parse_ties_calendar():
    check(R.parse_meetings("3 meetings, last 2026-01-22") == (3, "2026-01-22"), "parses count and date")
    check(R.parse_meetings("1 meeting, last 2025-05-02") == (1, "2025-05-02"), "singular")
    check(R.parse_meetings(None) == (0, None), "absent")
    check(R.parse_chat("12 messages (5 from you), last 2026-05-08") == (7, 5, "2026-05-08"),
          "a ties chat string: from them = total - from you")


def test_groups():
    check(pts(R.part_groups(None, 0, 30)) == 0, "no shared group")
    check(pts(R.part_groups(8, 1, 30)) == 12, "a group of 10 or fewer: 12")
    check(pts(R.part_groups(25, 2, 30)) == 6, "a small group under the limit: 6")
    check(pts(R.part_groups(400, 1, 30)) == 0, "only big groups: nothing")


def test_engagement():
    check(pts(R.part_engagement(0, 0, 0, 0)) == 0, "nothing")
    check(pts(R.part_engagement(1, 0, 0, 0)) == 0, "one like from them: nothing")
    check(pts(R.part_engagement(4, 1, 0, 0)) == 1 + 3, "likes 2-5 and one comment")
    check(pts(R.part_engagement(30, 9, 5, 4)) == 15, "capped at 15")
    check(pts(R.part_engagement(0, 0, 5, 0)) == 0, "the operator's own likes count nothing")
    check(pts(R.part_engagement(0, 0, 0, 1)) == 2, "the operator commented on theirs once: 2")


def test_events():
    check(pts(R.part_events(0, 0)) == 0, "none")
    check(pts(R.part_events(0, 2)) == 0, "registered, never checked in: nothing")
    check(pts(R.part_events(1, 1)) == 5, "checked in once: 5")
    check(pts(R.part_events(3, 3)) == 10, "checked in 2+: 10")


def test_marks_are_a_part_not_an_override():
    w = dict(R.DEFAULT_MARKS)
    check(pts(R.part_marks({"connector:willing"}, w)) == 20, "willing adds 20")
    check(pts(R.part_marks({"connector:cold"}, w)) == -15, "cold takes 15 away")
    check(pts(R.part_marks({"connector:willing", "connector:warm", "connector:maxed"}, w)) == 25, "marks cap at 25")
    check(pts(R.part_marks({"some:other"}, w)) == 0, "unlisted tags are not marks")
    r = R.score_person({"marks": {"connector:willing"}}, TODAY, R.Rules())
    check(r["score"] == 20 and r["tier"] == "medium",
          f"a willing mark with nothing else is its 20 points, not a forced score: {r}")


def test_shared_history_uses_worked_together_when_no_profile_overlap():
    check(pts(R.part_shared_history(0, [], False)) == 0, "nothing shared")
    check(pts(R.part_shared_history(12, ["Acme 30 months together"], False)) == 12, "the overlap points")
    check(pts(R.part_shared_history(60, ["x"], False)) == 30, "capped at 30")
    check(pts(R.part_shared_history(0, [], True)) == 20, "an earlier worked-together finding counts 20")


# ── the whole score ─────────────────────────────────────────────────────────────
def test_everyone_gets_a_number():
    r = R.score_person({}, TODAY, R.Rules())
    check(r["score"] == 0 and r["tier"] == "weak", f"no stored contact at all is scored 0, not left blank: {r}")
    check(r["parts"] == {}, f"no parts: {r['parts']}")


def test_passive_facts_score_nothing():
    # rs-1.1: the operator's first check marked people with only these "too high" ("I don't know that person")
    facts = {"connected_on": "2010-01-01", "tags": {"audience:crm"}, "mutuals": 400, "events_registered": 2,
             "likes_from_operator": 3, "likes_from_them": 1, "group_smallest": 300, "groups": 2}
    r = R.score_person(facts, TODAY, R.Rules())
    check(r["score"] == 0, f"being connected, tags, shared connections, big groups and single likes: 0: {r}")


def test_cold_floors_at_zero_and_is_still_scored():
    r = R.score_person({"marks": {"connector:cold"}}, TODAY, R.Rules())
    check(r["score"] == 0 and r["tier"] == "weak", f"cold with nothing else: 0, weak, scored: {r}")


def test_total_caps_at_100_and_tiers():
    facts = {"whatsapp": (80, 80, RECENT), "email": (10, 10, RECENT), "linkedin_dm": (10, 10, RECENT),
             "meetings": (5, RECENT)}
    r = R.score_person(facts, TODAY, R.Rules())
    check(r["score"] == 100 and r["tier"] == "strong", f"caps at 100: {r}")
    check(R.tier(40) == "strong" and R.tier(39) == "medium" and R.tier(20) == "medium" and R.tier(19) == "weak",
          "tier boundaries 40 and 20")


def test_sources_take_the_larger_of_two_records():
    # chats synced later win over an older snapshot, and the older one still counts when the sync holds nothing
    facts = {"whatsapp": (0, 0, None), "ties_whatsapp": (2, 3, OLD)}
    r = R.score_person(facts, TODAY, R.Rules())
    check(r["parts"].get("whatsapp") == 7, f"the older snapshot fills a chat the sync does not hold (5 messages 15, halved): {r}")
    facts = {"likes_from_them": 2, "post_likes_from_them": 7}
    r = R.score_person(facts, TODAY, R.Rules())
    check(r["parts"].get("engagement") == 3, f"likes: the larger of touches and post engagements (7): {r}")


def test_merge_ids_resolve_to_the_live_person():
    merged = {"b": "a", "c": "b"}
    check(R.live_id("c", merged) == "a" and R.live_id("a", merged) == "a", "chains resolve to the end")
    facts: dict = {}
    R.add_fact(facts, R.live_id("b", merged), "likes_from_them", 2)
    R.add_fact(facts, R.live_id("a", merged), "likes_from_them", 3)
    check(facts == {"a": {"likes_from_them": 5}}, f"counts on merged records add up on the live one: {facts}")
    facts = {}
    R.add_chat(facts, "a", "whatsapp", (1, 2, OLD))
    R.add_chat(facts, "a", "whatsapp", (3, 0, RECENT))
    check(facts["a"]["whatsapp"] == (4, 2, RECENT), f"two chats of one person add, last is the latest: {facts}")


# ── the write plan and its invariant ────────────────────────────────────────────
def test_write_plan():
    results = {"p1": {"score": 30, "notes": "n1"}, "p2": {"score": 10, "notes": "n2"},
               "p3": {"score": 50, "notes": "n3"}, "p4": {"score": 5, "notes": "n4"}}
    active = [("row-p1", "p1", "30", "n1"),                        # unchanged: left alone
              ("row-p2", "p2", "12", "old"),                       # changed: removed, rewritten
              ("row-p4a", "p4", "5", "n4"), ("row-p4b", "p4", "6", "x")]   # two active rows: both go, one comes
    remove, insert = R.write_plan(results, active)
    check(sorted(remove) == ["row-p2", "row-p4a", "row-p4b"], f"removals by row id: {remove}")
    check(sorted(i[0] for i in insert) == ["p2", "p3", "p4"], f"inserts by person: {insert}")


def test_leavers():
    active = [("row-a", "p1", "30", "n"), ("row-b", "gone", "12", "n"), ("row-c", "gone2", "5", "n")]
    check(sorted(R.leavers(["p1", "p2"], active)) == ["row-b", "row-c"],
          "active rows of people no longer in the network are the ones to retire")


def test_invariant():
    R.assert_one_active(["p1", "p2"], [("p1", 1), ("p2", 1)])
    for rows, msg in (([("p1", 1)], "a person without a row"), ([("p1", 1), ("p2", 2)], "a person with two rows"),
                      ([("p1", 1), ("p2", 1), ("p9", 1)], "a row on someone outside the set")):
        try:
            R.assert_one_active(["p1", "p2"], rows)
        except RuntimeError:
            continue
        raise AssertionError(f"the invariant let through {msg}")


# ── reporting and the sample ────────────────────────────────────────────────────
def _people():
    out = {}
    for i in range(200):
        s = i % 100
        parts = {}
        if s >= 20:
            parts["linkedin_dm"] = s - 1
        if i % 17 == 0:
            parts["marks"] = 20
        out[f"p{i}"] = {"score": s, "tier": R.tier(s), "parts": parts, "why": []}
    return out


def test_report_counts():
    rep = R.report(_people())
    check(rep["people"] == 200 and rep["unscored"] == 0, f"everyone scored: {rep}")
    check(sum(rep["tiers"].values()) == 200, f"tiers add up: {rep['tiers']}")
    check("connected" not in rep["by_source"], "being connected is no longer a part")
    check(rep["by_source"]["linkedin_dm"] == sum(1 for p in _people().values() if "linkedin_dm" in p["parts"]),
          "a source counts the people it gave points to")


def test_sample_spreads_across_tiers():
    people = _people()
    picks = R.sample(people, 20, seed=7)
    check(len(picks) == 20 and len(set(picks)) == 20, f"20 distinct people: {picks}")
    tiers = {people[p]["tier"] for p in picks}
    check(tiers == {"strong", "medium", "weak"}, f"every tier present: {tiers}")
    check(picks == R.sample(people, 20, seed=7), "the same seed picks the same people")


def test_sample_takes_one_of_each_surprise_first():
    people = _people()
    people["odd-strong"] = {"score": 60, "tier": "strong", "parts": {"history": 30, "marks": 25, "events": 5},
                            "why": []}
    people["odd-cold"] = {"score": 25, "tier": "medium", "parts": {"linkedin_dm": 40, "marks": -15}, "why": []}
    picks = R.sample(people, 20, seed=3)
    kinds = {R.surprising(people[p]) for p in picks} - {None}
    check({"strong without any direct message or meeting", "marked cold, still above weak",
           "marked by the operator, still weak"} <= kinds, f"one of each kind of surprise: {kinds}")


def test_sample_skips_an_earlier_check_and_spreads_across_mixes():
    people = _people()
    first = R.sample(people, 20, seed=7)
    second = R.sample(people, 20, seed=7, exclude=[str(p) for p in first])
    check(len(second) == 20 and not set(first) & set(second), f"no one from the first check: {set(first) & set(second)}")
    people = {f"w{i}": {"score": 0, "tier": "weak", "parts": {}, "why": []} for i in range(50)}
    people.update({f"e{i}": {"score": 4, "tier": "weak", "parts": {"engagement": 4}, "why": []} for i in range(5)})
    people.update({f"d{i}": {"score": 6, "tier": "weak", "parts": {"linkedin_dm": 6}, "why": []} for i in range(5)})
    picks = R.sample(people, 3, seed=1)
    check({R.mix(people[p]) for p in picks} == {"none", "engagement", "linkedin_dm"},
          f"one of each mix before a second of any: {[R.mix(people[p]) for p in picks]}")
    picks = R.sample(people, 1, seed=5)
    check(R.mix(people[picks[0]]) == "none", "the biggest mix of a tier comes first")


def test_snapshot_of_merged_records_keeps_the_larger():
    check(R._bigger_chat((2, 3, OLD), (10, 10, MID)) == (10, 10, MID), "the bigger snapshot wins")
    check(R._bigger_chat((10, 10, MID), (2, 3, OLD)) == (10, 10, MID), "whichever order they come in")


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
    print(f"ok: {len(tests)} tests")
    return 0


if __name__ == "__main__":
    sys.exit(main())
