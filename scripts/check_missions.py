#!/usr/bin/env python3
"""Prove missions, attempts, touchpoints and their stage history (schema/124) on a fixture,
inside ONE transaction that is always rolled back.

What it proves:
  * opening a mission or an attempt writes its first stage_changes row;
  * moving a stage writes one row with the old stage, the new one, the time, the author,
    the reason and the causing touchpoint, and never carries the previous stage's reason;
  * an update that does not move the stage writes nothing;
  * stage_changes refuses UPDATE and DELETE;
  * a stage that is not defined for the kind is refused, and a new one is one INSERT away;
  * an attempt must try a prospect mission and go through a connector mission;
  * one mission per person and kind; the same person can hold both kinds;
  * a planned touchpoint is 'planned' until a done one fulfils it; a removed touchpoint
    leaves v_touchpoints, and a sync key cannot be written twice, removed or not;
  * v_touchpoints files each touchpoint under the right one of the three directions.

Usage:
  python3 scripts/check_missions.py                 # MARKETBASE_URL (CI)
  python3 scripts/check_missions.py --url postgresql://...
  python3 scripts/check_missions.py --instance <name>
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
IN = "https://www.linkedin.com/in/"


def _connect(args):
    if args.instance:
        import lib
        return lib.connect(args.instance)
    url = args.url or os.environ.get("MARKETBASE_URL")
    if not url:
        sys.exit("No database. Pass --url, --instance, or set MARKETBASE_URL.")
    try:
        import psycopg
        return psycopg.connect(url, autocommit=False)
    except ImportError:
        import psycopg2
        conn = psycopg2.connect(url)
        conn.autocommit = False
        return conn


def _sqlstate(e) -> str | None:
    return getattr(e, "sqlstate", None) or getattr(e, "pgcode", None)


def run(conn) -> tuple[int, list[str]]:
    cur = conn.cursor()
    fails: list[str] = []
    total = 0

    def check(name, cond, detail=""):
        nonlocal total
        total += 1
        print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(detail)}")
        if not cond:
            fails.append(name)

    def one(sql, params=()):
        cur.execute(sql, params)
        return cur.fetchone()[0]

    def raises(sql, params=()):
        cur.execute("SAVEPOINT sp")
        try:
            cur.execute(sql, params)
        except Exception as e:  # noqa: BLE001
            cur.execute("ROLLBACK TO SAVEPOINT sp")
            return _sqlstate(e)
        cur.execute("RELEASE SAVEPOINT sp")
        return None

    def lead(handle, name):
        return one("INSERT INTO leads (linkedin_url, name) VALUES (%s, %s) RETURNING id", (IN + handle, name))

    def history(col, rid):
        cur.execute(f"SELECT from_stage, to_stage, changed_by, reason, touchpoint_id FROM stage_changes "
                    f"WHERE {col} = %s ORDER BY recorded_at", (rid,))
        return cur.fetchall()

    cur.execute("SELECT set_config('marketbase.actor', 'check_missions', true)")
    dana = lead("missions-fixture-dana", "Dana Fixture")     # a prospect
    sam = lead("missions-fixture-sam", "Sam Fixture")        # a connector, and also a prospect

    # ── missions ──────────────────────────────────────────────────────────────
    m_dana = one("INSERT INTO missions (lead_id, kind, stage, opened_by) "
                 "VALUES (%s, 'prospect', 'found', 'fixture') RETURNING id", (dana,))
    check("opening a mission writes its first stage change",
          history("mission_id", m_dana) == [(None, "found", "fixture", None, None)], history("mission_id", m_dana))
    m_sam = one("INSERT INTO missions (lead_id, kind, stage, opened_by, stage_reason) "
                "VALUES (%s, 'connector', 'willing', 'fixture', 'said yes over coffee') RETURNING id", (sam,))
    m_sam_p = one("INSERT INTO missions (lead_id, kind, stage, opened_by) "
                  "VALUES (%s, 'prospect', 'found', 'fixture') RETURNING id", (sam,))
    check("the same person can hold a connector mission and a prospect mission", m_sam != m_sam_p)
    check("a second mission of the same kind for one person is refused",
          raises("INSERT INTO missions (lead_id, kind, stage, opened_by) "
                 "VALUES (%s, 'prospect', 'found', 'fixture')", (dana,)) == "23505")
    check("a stage not defined for the kind is refused",
          raises("UPDATE missions SET stage = 'willing' WHERE id = %s", (m_dana,)) == "23503")

    # ── touchpoints ───────────────────────────────────────────────────────────
    tp = one("INSERT INTO touchpoints (mission_id, kind, channel, occurred_at, source, recorded_by) "
             "VALUES (%s, 'messaged', 'email', now(), 'dictated', 'fixture') RETURNING id", (m_dana,))
    cur.execute("UPDATE missions SET stage = 'contacted', stage_reason = 'first note sent', "
                "stage_touchpoint_id = %s, stage_changed_by = 'operator' WHERE id = %s", (tp, m_dana))
    check("moving a stage records old, new, author, reason and the causing touchpoint",
          history("mission_id", m_dana)[-1] == ("found", "contacted", "operator", "first note sent", tp),
          history("mission_id", m_dana)[-1])
    cur.execute("UPDATE missions SET stage = 'replied' WHERE id = %s", (m_dana,))
    check("a move that restates nothing gets the connection's actor and no stale reason or touchpoint",
          history("mission_id", m_dana)[-1] == ("contacted", "replied", "check_missions", None, None),
          history("mission_id", m_dana)[-1])
    cur.execute("UPDATE missions SET notes = 'x', stage = 'replied' WHERE id = %s", (m_dana,))
    check("an update that does not move the stage records nothing", len(history("mission_id", m_dana)) == 3)
    # ── restating the same author, reason, touchpoint and time on two moves running ──
    same = "stage_reason = 'same words', stage_touchpoint_id = %s, stage_changed_by = 'operator', " \
           "stage_changed_at = '2026-01-05 10:00+00'"
    cur.execute(f"UPDATE missions SET stage = 'meeting_booked', {same} WHERE id = %s", (tp, m_dana))
    cur.execute(f"UPDATE missions SET stage = 'met', {same} WHERE id = %s", (tp, m_dana))
    cur.execute("SELECT to_stage, changed_by, reason, touchpoint_id, changed_at = '2026-01-05 10:00+00' "
                "FROM stage_changes WHERE mission_id = %s ORDER BY recorded_at DESC LIMIT 2", (m_dana,))
    check("an author, reason, touchpoint and time restated unchanged on the next move are kept as stated",
          cur.fetchall() == [("met", "operator", "same words", tp, True),
                             ("meeting_booked", "operator", "same words", tp, True)])
    cur.execute("UPDATE missions SET stage = 'qualifying' WHERE id = %s", (m_dana,))
    check("the move after that, restating nothing, still inherits nothing",
          history("mission_id", m_dana)[-1] == ("met", "qualifying", "check_missions", None, None),
          history("mission_id", m_dana)[-1])
    check("several moves in one transaction keep distinct, ordered record times",
          one("SELECT count(DISTINCT recorded_at) = count(*) FROM stage_changes WHERE mission_id = %s", (m_dana,)))
    check("a stage's reason, author or time cannot be edited without a stage move",
          [raises("UPDATE missions SET stage_reason = 'rewritten' WHERE id = %s", (m_dana,)),
           raises("UPDATE missions SET stage_changed_by = 'someone else' WHERE id = %s", (m_dana,)),
           raises("UPDATE missions SET stage_changed_at = now() WHERE id = %s", (m_dana,))] == ["0A000"] * 3)
    check("a mission never changes kind",
          raises("UPDATE missions SET kind = 'connector' WHERE id = %s", (m_sam_p,)) == "0A000")
    check("missions and touchpoints refuse DELETE",
          [raises("DELETE FROM missions WHERE id = %s", (m_sam_p,)),
           raises("DELETE FROM touchpoints WHERE id = %s", (tp,))] == ["0A000"] * 2)
    check("stage_changes refuses UPDATE",
          raises("UPDATE stage_changes SET reason = 'rewritten' WHERE mission_id = %s", (m_dana,)) == "0A000")
    check("stage_changes refuses DELETE",
          raises("DELETE FROM stage_changes WHERE mission_id = %s", (m_dana,)) == "0A000")
    check("a stage change that names a touchpoint that does not exist is refused",
          raises("UPDATE missions SET stage = 'met', stage_touchpoint_id = gen_random_uuid() WHERE id = %s",
                 (m_dana,)) == "23503")

    cur.execute("INSERT INTO mission_stages (kind, stage, position, description) "
                "VALUES ('prospect', 'fixture_stage', 55, 'added by the check')")
    check("a new stage is one INSERT away",
          raises("UPDATE missions SET stage = 'fixture_stage' WHERE id = %s", (m_dana,)) is None)

    # ── attempts ──────────────────────────────────────────────────────────────
    a1 = one("INSERT INTO attempts (mission_id, via_mission_id, stage, opened_by) "
             "VALUES (%s, %s, 'planned', 'fixture') RETURNING id", (m_dana, m_sam))
    check("opening an attempt writes its first stage change",
          history("attempt_id", a1) == [(None, "planned", "fixture", None, None)], history("attempt_id", a1))
    check("an attempt on a connector mission is refused",
          raises("INSERT INTO attempts (mission_id, stage, opened_by) VALUES (%s, 'planned', 'fixture')",
                 (m_sam,)) == "23514")
    check("an attempt through a prospect mission is refused",
          raises("INSERT INTO attempts (mission_id, via_mission_id, stage, opened_by) "
                 "VALUES (%s, %s, 'planned', 'fixture')", (m_dana, m_sam_p)) == "23514")
    cur.execute("UPDATE attempts SET stage = 'declined', stage_reason = 'connector does not know her well' "
                "WHERE id = %s", (a1,))
    a2 = one("INSERT INTO attempts (mission_id, stage, opened_by) VALUES (%s, 'planned', 'fixture') RETURNING id",
             (m_dana,))
    check("after a failed attempt a new one opens on the same mission, here a direct one",
          one("SELECT count(*) FROM v_attempts WHERE mission_id = %s", (m_dana,)) == 2
          and one("SELECT connector_name FROM v_attempts WHERE attempt_id = %s", (a2,)) is None
          and one("SELECT connector_name FROM v_attempts WHERE attempt_id = %s", (a1,)) == "Sam Fixture")
    check("v_missions counts the open attempts on both sides",
          one("SELECT open_attempts FROM v_missions WHERE mission_id = %s", (m_dana,)) == 1
          and one("SELECT open_attempts FROM v_missions WHERE mission_id = %s", (m_sam,)) == 0)

    # ── planned, fulfilled, removed ───────────────────────────────────────────
    plan = one("INSERT INTO touchpoints (mission_id, kind, due_at, source, recorded_by) "
               "VALUES (%s, 'messaged', now() + interval '2 days', 'dictated', 'fixture') RETURNING id", (m_sam,))
    check("a touchpoint with neither a time nor a due date is refused",
          raises("INSERT INTO touchpoints (mission_id, kind, source, recorded_by) "
                 "VALUES (%s, 'messaged', 'dictated', 'fixture')", (m_sam,)) == "23514")
    check("a planned touchpoint shows as planned and as the mission's next due",
          one("SELECT status FROM v_touchpoints WHERE touchpoint_id = %s", (plan,)) == "planned"
          and one("SELECT next_due_at IS NOT NULL FROM v_missions WHERE mission_id = %s", (m_sam,)))
    done = one("INSERT INTO touchpoints (mission_id, kind, occurred_at, fulfills_id, source, recorded_by) "
               "VALUES (%s, 'messaged', now(), %s, 'dictated', 'fixture') RETURNING id", (m_sam, plan))
    check("the done touchpoint that names it closes it",
          one("SELECT status FROM v_touchpoints WHERE touchpoint_id = %s", (plan,)) == "fulfilled"
          and one("SELECT next_due_at IS NULL FROM v_missions WHERE mission_id = %s", (m_sam,)))

    intro = one("INSERT INTO touchpoints (mission_id, attempt_id, kind, actor, occurred_at, source, source_ref, "
                "recorded_by) VALUES (%s, %s, 'intro_made', 'connector', now(), 'fixture_sync', 'k1', 'fixture') "
                "RETURNING id", (m_dana, a1))
    cur.execute("SELECT touchpoint_id, direction FROM v_touchpoints WHERE touchpoint_id IN (%s, %s, %s)",
                (tp, done, intro))
    check("each touchpoint is filed under the right direction",
          dict(cur.fetchall()) == {tp: "operator_to_prospect", done: "operator_to_connector",
                                   intro: "connector_to_prospect"})
    cur.execute("UPDATE touchpoints SET removed_at = now(), removed_by = 'fixture', removed_reason = 'wrong person' "
                "WHERE id = %s", (intro,))
    check("a removed touchpoint leaves v_touchpoints",
          one("SELECT count(*) FROM v_touchpoints WHERE touchpoint_id = %s", (intro,)) == 0)
    check("its sync key cannot be written again, so a sync does not bring it back",
          raises("INSERT INTO touchpoints (mission_id, kind, occurred_at, source, source_ref, recorded_by) "
                 "VALUES (%s, 'intro_made', now(), 'fixture_sync', 'k1', 'fixture')", (m_dana,)) == "23505")
    check("a kind that is not defined is refused",
          raises("INSERT INTO touchpoints (mission_id, kind, occurred_at, source, recorded_by) "
                 "VALUES (%s, 'waved', now(), 'dictated', 'fixture')", (m_dana,)) == "23503")

    # ── history view, goals ───────────────────────────────────────────────────
    check("v_stage_history shows mission and attempt changes under the person",
          one("SELECT count(*) FROM v_stage_history WHERE lead_id = %s", (dana,)) == 7 + 2 + 1)
    cur.execute("INSERT INTO activity_goals (metric, period, target, starts_on, set_by) VALUES "
                "('touchpoints', 'day', 5, current_date - 30, 'fixture'), "
                "('touchpoints', 'day', 10, current_date - 1, 'fixture')")
    check("the goal in force is the latest one that has started",
          one("SELECT target FROM activity_goals WHERE metric = 'touchpoints' AND period = 'day' "
              "AND starts_on <= current_date ORDER BY starts_on DESC LIMIT 1") == 10)
    return total, fails


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url")
    ap.add_argument("--instance")
    args = ap.parse_args()
    conn = _connect(args)
    try:
        total, fails = run(conn)
    finally:
        conn.rollback()
        conn.close()
    print(f"\n{total - len(fails)}/{total} passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
