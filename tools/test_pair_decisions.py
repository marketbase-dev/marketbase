#!/usr/bin/env python3
"""Tests for tools/pair_decisions.py with an in-memory fake database. Every name here is synthetic.

  - a No files one refusal row
  - a pair already on file keeps its basis; an earlier refusal is never rewritten
  - a Yes only prints a merge_leads.py command, shell-quoted, and never writes
  - answers that carry a comment are listed, not dropped
  - --execute without the matching --expect writes nothing
  - a refusal still holds after one side's lead is merged into a third (identities move, the key stays)

Run: python3 tools/test_pair_decisions.py
"""
from __future__ import annotations

import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pair_decisions as T  # noqa: E402

FAILS: list[str] = []
TOTAL = 0


def check(name, got, want):
    global TOTAL
    TOTAL += 1
    if got != want:
        FAILS.append(f"{name}: got {got!r}, wanted {want!r}")


class Db:
    """leads, lead_identities and lead_possible_matches, as lists; just the statements pair_decisions sends."""

    def __init__(self):
        self.leads = {}          # id -> merged_into
        self.ids = []            # (lead_id, kind, value)
        self.lpm = []            # dicts
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return Cur(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def snapshot(self):
        return [dict(r) for r in self.lpm]


class Cur:
    def __init__(self, db):
        self.db, self.rows, self.rowcount = db, [], 0

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)

    def execute(self, sql, a=None):
        s = " ".join(sql.split())
        d = self.db
        if s.startswith("SELECT (%s::text"):
            self.rows = [((a[0], a[1]) < (a[2], a[3]),)]
        elif s.startswith("SELECT id::text, merged_into::text FROM leads"):
            self.rows = [(i, d.leads[i]) for i in a[0] if i in d.leads]
        elif s.startswith("SELECT kind, value FROM lead_identities"):
            self.rows = [(k, v) for (l, k, v) in d.ids if l == a[0]]
        elif s.startswith("SELECT 1 FROM lead_possible_matches p"):
            lead_a, lead_b = a
            mine = {(k, v) for (l, k, v) in d.ids if l == lead_a}
            theirs = {(k, v) for (l, k, v) in d.ids if l == lead_b}
            hit = any(r["rejected_at"] and ((r["a"] in mine and r["b"] in theirs) or (r["b"] in mine and r["a"] in theirs))
                      for r in d.lpm)
            self.rows = [(1,)] if hit else []
        elif s.startswith("SELECT id::text, basis, rejected_at IS NOT NULL"):
            r = next((r for r in d.lpm if r["a"] == (a[0], a[1]) and r["b"] == (a[2], a[3])), None)
            self.rows = [(r["id"], r["basis"], bool(r["rejected_at"]), r["rejected_by"])] if r else []
        elif s.startswith("SELECT count(*) FROM lead_possible_matches"):
            self.rows = [(sum(1 for r in d.lpm if r["rejected_at"]),)]
        elif s.startswith("INSERT INTO lead_possible_matches"):
            assert (a[0], a[1]) < (a[2], a[3]), "pair must be ordered"
            d.lpm.append(dict(id=f"p{len(d.lpm)}", a=(a[0], a[1]), b=(a[2], a[3]), basis=a[4], evidence=a[5],
                              rejected_by=a[6], rejected_at=a[7] or "now"))
            self.rowcount = 1
        elif s.startswith("UPDATE lead_possible_matches SET rejected_by"):
            r = next(r for r in d.lpm if r["id"] == a[3] and not r["rejected_at"])
            r.update(rejected_by=a[0], rejected_at=a[1] or "now", evidence=r["evidence"] + "|" + a[2])
            self.rowcount = 1
        else:
            raise AssertionError("unexpected statement: " + s)


def world():
    d = Db()
    d.leads = {"wa1": None, "li1": None, "wa2": None, "li2": None, "other": None}
    d.ids = [("wa1", "whatsapp", "+1555"), ("li1", "linkedin_url", "https://x/in/a"),
             ("wa2", "whatsapp", "+1666"), ("li2", "linkedin_url", "https://x/in/b")]
    return d


def doc(pid, wa, li, decision, comment="", name="Dana Roe"):
    return dict(pairId=pid, waLeadId=wa, liLeadId=li, decision=decision, comment=comment, contactName=name,
                liName=name, liUrl="https://x/in/a", updatedAt="2026-12-23T00:00:00Z")


def go(d, docs, **kw):
    out = []
    cur = d.cursor()
    try:
        rc = T.run(d, cur, docs, client="Test Co", by="tester", out=out.append, **kw)
    except SystemExit as e:
        return "exit", out, str(e)
    return rc, out, ""


def main() -> int:
    # a No files one ordered refusal
    d = world()
    rc, out, _ = go(d, [doc("p1", "wa1", "li1", "no")], execute=True, expect=1)
    check("no: ran", rc, 0)
    check("no: one row", len(d.lpm), 1)
    check("no: refused, with basis", (d.lpm[0]["basis"], bool(d.lpm[0]["rejected_at"])), (T.BASIS, True))
    check("no: committed once", d.commits, 1)
    # dry run writes nothing
    d = world()
    go(d, [doc("p1", "wa1", "li1", "no")], execute=False, expect=None)
    check("dry run: nothing written", (len(d.lpm), d.commits), (0, 0))

    # an open pair from another proposer keeps its basis; the refusal is added
    d = world()
    d.lpm.append(dict(id="old", a=("linkedin_url", "https://x/in/a"), b=("whatsapp", "+1555"), basis="same_name_same_group",
                      evidence="e", rejected_by=None, rejected_at=None))
    go(d, [doc("p1", "wa1", "li1", "no")], execute=True, expect=1)
    check("open pair: basis kept", d.lpm[0]["basis"], "same_name_same_group")
    check("open pair: now refused", (d.lpm[0]["rejected_by"], len(d.lpm)), ("tester", 1))

    # an earlier refusal is not overwritten
    d = world()
    d.lpm.append(dict(id="old", a=("linkedin_url", "https://x/in/a"), b=("whatsapp", "+1555"), basis="first_basis",
                      evidence="e", rejected_by="someone earlier", rejected_at="2026-01-01"))
    before = d.snapshot()
    rc, out, _ = go(d, [doc("p1", "wa1", "li1", "no")], execute=True, expect=1)
    check("refused earlier: untouched", d.snapshot(), before)
    check("refused earlier: reported", any("kept" in line for line in out), True)

    # the refusal holds after one side is merged into a third lead (identities move, the key stays)
    d = world()
    go(d, [doc("p1", "wa1", "li1", "no")], execute=True, expect=1)
    cur = d.cursor()
    check("holds before merge", T.is_not_same_person(cur, "wa1", "li1"), True)
    d.ids = [("other" if l == "wa1" else l, k, v) for (l, k, v) in d.ids]
    check("holds after merge into a third lead", T.is_not_same_person(cur, "other", "li1"), True)
    check("other pairs unaffected", T.is_not_same_person(cur, "wa2", "li1"), False)

    # a Yes only prints a quoted merge command and writes nothing
    d = world()
    tricky = 'Dana "$(x)" `y` Roe'
    rc, out, _ = go(d, [doc("p2", "wa2", "li2", "yes", name=tricky)], execute=True, expect=0)
    line = next(x for x in out if "YES" in x)
    cmd = line[line.index("python3"):]
    parts = shlex.split(cmd)
    check("yes: one command, name stays one word", parts[parts.index("--reason") + 1].endswith(f"= {tricky}"), True)
    check("yes: pair order dup:keeper", parts[parts.index("--confirm") + 1], "wa2:li2")
    check("yes: nothing written", len(d.lpm), 0)

    # a Yes on a refused pair is not offered
    d = world()
    go(d, [doc("p1", "wa1", "li1", "no")], execute=True, expect=1)
    rc, out, _ = go(d, [doc("p1", "wa1", "li1", "yes")], execute=False, expect=None)
    check("yes on refused pair: skipped", (any("SKIP" in x for x in out), any("YES" in x for x in out)), (True, False))

    # comments are listed, with or without an answer
    d = world()
    rc, out, _ = go(d, [doc("p3", "wa1", "li1", None, comment="ask Dana first"),
                        doc("p4", "wa2", "li2", "no", comment="different city")], execute=False, expect=None)
    check("comments listed", sum("COMMENT" in x for x in out), 2)
    check("comment text shown", any("ask Dana first" in x for x in out), True)

    # --expect mismatch aborts and writes nothing
    d = world()
    rc, out, msg = go(d, [doc("p1", "wa1", "li1", "no")], execute=True, expect=5)
    check("expect mismatch: aborts", rc, "exit")
    check("expect mismatch: nothing written", (len(d.lpm), d.commits, d.rollbacks), (0, 0, 1))
    rc, out, msg = go(d, [doc("p1", "wa1", "li1", "no")], execute=True, expect=None)
    check("expect missing: aborts", (rc, len(d.lpm)), ("exit", 0))

    # a merged lead is skipped
    d = world()
    d.leads["li1"] = "other"
    rc, out, _ = go(d, [doc("p1", "wa1", "li1", "no")], execute=False, expect=None)
    check("merged lead skipped", any("already merged" in x for x in out), True)

    print(f"{TOTAL - len(FAILS)}/{TOTAL} checks passed")
    for f in FAILS:
        print("FAIL", f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
