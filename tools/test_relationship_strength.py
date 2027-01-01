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
OLD = "2025-01-01"


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def pts(part):
    return part[0]


# ── the parts, one rule each ────────────────────────────────────────────────────
def test_chat_parts():
    check(pts(R.part_chat("whatsapp", 0, 0, None, TODAY)) == 0, "no messages, no points")
    check(pts(R.part_chat("whatsapp", 3, 4, OLD, TODAY)) == 30, "two-way WhatsApp, few, old: 30")
    check(pts(R.part_chat("whatsapp", 0, 4, OLD, TODAY)) == 12, "one-way WhatsApp: 12")
    check(pts(R.part_chat("whatsapp", 15, 15, RECENT, TODAY)) == 50, "two-way, 20+, recent: 30+10+10")
    check(pts(R.part_chat("email", 2, 2, OLD, TODAY)) == 20, "two-way email: 20")
    check(pts(R.part_chat("email", 6, 6, RECENT, TODAY)) == 30, "two-way email, 10+, recent: 30")
    check(pts(R.part_chat("linkedin_dm", 1, 0, OLD, TODAY)) == 5, "one-way LinkedIn DM: 5")
    check(pts(R.part_chat("linkedin_dm", 6, 6, RECENT, TODAY)) == 25, "two-way DM, 10+, recent: 25")
    p, why = R.part_chat("whatsapp", 3, 4, OLD, TODAY)
    check("7 WhatsApp messages" in why and "3 from them" in why, f"evidence names the counts: {why}")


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
    check(pts(R.part_groups(25, 2, 30)) == 8, "a small group under the limit: 8")
    check(pts(R.part_groups(400, 1, 30)) == 2, "only big groups: 2")


def test_engagement():
    check(pts(R.part_engagement(0, 0, 0, 0)) == 0, "nothing")
    check(pts(R.part_engagement(1, 0, 0, 0)) == 3, "one like from them")
    check(pts(R.part_engagement(4, 1, 0, 0)) == 6 + 8, "likes 2-5 and one comment")
    check(pts(R.part_engagement(9, 3, 5, 4)) == 25, "capped at 25")
    check(pts(R.part_engagement(0, 0, 1, 0)) == 3, "the operator liked one of theirs")


def test_events():
    check(pts(R.part_events(0, 0)) == 0, "none")
    check(pts(R.part_events(0, 2)) == 3, "registered, never checked in: 3")
    check(pts(R.part_events(1, 1)) == 10, "checked in once: 10")
    check(pts(R.part_events(3, 3)) == 15, "checked in 2+: 15")


def test_mutuals_and_connected():
    check(pts(R.part_mutuals(0)) == 0 and pts(R.part_mutuals(25)) == 1 and pts(R.part_mutuals(150)) == 3
          and pts(R.part_mutuals(900)) == 5, "mutual connection steps 20/100/300")
    check(pts(R.part_connected(None, TODAY)) == 1, "unknown connection date still gives the floor of 1")
    check(pts(R.part_connected("2030-01-01", TODAY)) == 1, "under a year: 1")
    check(pts(R.part_connected("2028-01-01", TODAY)) == 3, "two years: 3")
    check(pts(R.part_connected("2018-01-01", TODAY)) == 5, "ten years or more: 5")


def test_parse_connected():
    check(R.parse_connected_on("22 Apr 2026") == "2026-04-22", "Connections.csv date")
    check(R.parse_connected_on(1776863779000) == "2026-04-22", "epoch milliseconds")
    check(R.parse_connected_on("1776863779000") == "2026-04-22", "epoch milliseconds as text")
    check(R.parse_connected_on("not a date") is None, "garbage is unknown, never an error")
    check(R.parse_connected_on("2019-04-22T10:00:00Z") == "2019-04-22", "an ISO timestamp")
    check(R.parse_connected_on("2019-04-22 10:00:00+00") == "2019-04-22", "a Postgres timestamp")


def test_marks_are_a_part_not_an_override():
    w = dict(R.DEFAULT_MARKS)
    check(pts(R.part_marks({"connector:willing"}, w)) == 20, "willing adds 20")
    check(pts(R.part_marks({"connector:cold"}, w)) == -15, "cold takes 15 away")
    check(pts(R.part_marks({"connector:willing", "connector:warm", "connector:maxed"}, w)) == 25, "marks cap at 25")
    check(pts(R.part_marks({"some:other"}, w)) == 0, "unlisted tags are not marks")
    r = R.score_person({"marks": {"connector:willing"}}, TODAY, R.Rules())
    check(r["score"] == 21 and r["tier"] == "medium",
          f"a willing mark with nothing else is 20 + the floor, not a forced score: {r}")


def test_list_tags():
    rules = R.Rules(tags={"audience:event_guest": 5, "audience:crm": 3})
    check(pts(R.part_tags({"audience:event_guest", "audience:crm"}, rules.tags)) == 8, "tags add up")
    check(pts(R.part_tags({"audience:other"}, rules.tags)) == 0, "unlisted tag: 0")
    check(pts(R.part_tags(set(rules.tags) | {"a", "b"}, {"a": 9, "b": 9, **rules.tags})) == 15, "tags cap at 15")


def test_shared_history_uses_worked_together_when_no_profile_overlap():
    check(pts(R.part_shared_history(0, [], False)) == 0, "nothing shared")
    check(pts(R.part_shared_history(12, ["Acme 30 months together"], False)) == 12, "the overlap points")
    check(pts(R.part_shared_history(60, ["x"], False)) == 30, "capped at 30")
    check(pts(R.part_shared_history(0, [], True)) == 25, "an earlier worked-together finding counts 25")


# ── the whole score ─────────────────────────────────────────────────────────────
def test_everyone_gets_a_number():
    r = R.score_person({}, TODAY, R.Rules())
    check(r["score"] == 1 and r["tier"] == "weak", f"no stored contact at all is still scored: {r}")
    check(r["parts"] == {"connected": 1}, f"the one part is the connection floor: {r['parts']}")


def test_cold_floors_at_zero_and_is_still_scored():
    r = R.score_person({"marks": {"connector:cold"}}, TODAY, R.Rules())
    check(r["score"] == 0 and r["tier"] == "weak", f"cold with nothing else: 0, weak, scored: {r}")


def test_total_caps_at_100_and_tiers():
    facts = {"whatsapp": (30, 30, RECENT), "email": (10, 10, RECENT), "linkedin_dm": (10, 10, RECENT),
             "meetings": (5, RECENT), "connected_on": "2015-01-01"}
    r = R.score_person(facts, TODAY, R.Rules())
    check(r["score"] == 100 and r["tier"] == "strong", f"caps at 100: {r}")
    check(R.tier(40) == "strong" and R.tier(39) == "medium" and R.tier(20) == "medium" and R.tier(19) == "weak",
          "tier boundaries 40 and 20")


def test_sources_take_the_larger_of_two_records():
    # chats synced later win over an older snapshot, and the older one still counts when the sync holds nothing
    facts = {"whatsapp": (0, 0, None), "ties_whatsapp": (2, 3, OLD)}
    r = R.score_person(facts, TODAY, R.Rules())
    check(r["parts"].get("whatsapp") == 30, f"the older snapshot fills a chat the sync does not hold: {r}")
    facts = {"likes_from_them": 2, "post_likes_from_them": 7}
    r = R.score_person(facts, TODAY, R.Rules())
    check(r["parts"].get("engagement") == 10, f"likes: the larger of touches and post engagements (7): {r}")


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
        parts = {"connected": 1}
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
    check(rep["by_source"]["connected"] == 200, "the connection floor is everyone")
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
    people["odd-strong"] = {"score": 60, "tier": "strong", "parts": {"history": 30, "marks": 25, "connected": 5},
                            "why": []}
    people["odd-cold"] = {"score": 25, "tier": "medium", "parts": {"linkedin_dm": 40, "marks": -15}, "why": []}
    picks = R.sample(people, 20, seed=3)
    kinds = {R.surprising(people[p]) for p in picks} - {None}
    check({"strong without any direct message or meeting", "marked cold, still above weak",
           "marked by the operator, still weak"} <= kinds, f"one of each kind of surprise: {kinds}")


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
    print(f"ok: {len(tests)} tests")
    return 0


if __name__ == "__main__":
    sys.exit(main())
