#!/usr/bin/env python3
"""Tests for estimate_relationship_strength.py and company_fit_light.py: pure functions, no database, no network.
Every name and URL is invented.

  python3 tools/test_estimate_relationship_strength.py
"""
from __future__ import annotations

import collections
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import company_fit_light as F  # noqa: E402
import estimate_relationship_strength as E  # noqa: E402

LI = "https://www.linkedin.com/in/"


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def counter(**kw):
    c = collections.Counter()
    c.update(kw)
    return c


# interaction
check(E.interaction(counter())[0] == 0, "no interaction scores 0")
check(E.interaction(counter(reacted_to_helper=1))[0] == 8, "one reaction is 8")
check(E.interaction(counter(reacted_to_helper=10, commented_on_helper=2, helper_commented_on=1))[0] == 65,
      "20 + 25 + 20")
check(E.interaction(counter(helper_reposted=1, helper_reacted_to=3))[0] == 15, "a repost beats a reaction, no stacking")

# shared context: same small employer for 24 months, a big one is halved
acme = [(E.norm("Acme Labs"), E.ym("2020-01"), E.ym("2022-01"), "Acme Labs")]
check(E.shared_context(acme, [], acme, [])[0] == 8 + 24 // 4, "small employer overlap")
big = [(E.norm("Microsoft"), E.ym("2020-01"), E.ym("2022-01"), "Microsoft")]
check(E.shared_context(big, [], big, [])[0] == 0, "a huge employer with no city counts nothing (0.3)")
_, why, orgs = E.shared_context(big, [], big, [])
check(why == ["Microsoft 24 months together (large organization, not counted)"] and orgs[0]["counted"] is False, f"marked, {why}")
# 0.3: size from MarketBase decides "huge"; the same city on both positions counts it in full; the org carries its URL
army = [(E.norm("Example Defense"), E.ym("2010-01"), E.ym("2012-01"), "Example Defense", "https://www.linkedin.com/company/exdef/", "Haifa")]
E.SIZES["https://www.linkedin.com/company/exdef"] = 12000
check(E.shared_context(army, [], [army[0][:5] + ("Eilat",)], [])[0] == 0, "huge employer, different cities: 0")
pts, why, orgs = E.shared_context(army, [], [army[0][:5] + ("haifa ",)], [])
check(pts == 8 + 24 // 4 and why[0].endswith("same city") and orgs[0]["url"] == army[0][4], f"same city counts in full, {pts} {why}")
E.SIZES["https://www.linkedin.com/company/exdef"] = 9000
check(E.shared_context(army, [], [army[0][:4]], [])[0] == 8 + 24 // 4, "10,000 or fewer employees: an ordinary employer")
other = [army[0][:4] + ("https://www.linkedin.com/company/12345", "Eilat")]   # the same employer by another URL form
E.SIZES["https://www.linkedin.com/company/exdef"] = 12000
check(E.shared_context(army, [], other, [])[0] == 0, "huge by the helper's URL when the candidate's URL differs")
for small in ("Sapling Works", "Metalworks Example", "Intelligent Widgets", "Pineapple Labs"):
    j = [(E.norm(small), E.ym("2010-01"), E.ym("2012-01"), small)]
    check(E.shared_context(j, [], j, [])[0] == 8 + 24 // 4, f"{small} is not a huge employer (whole words only)")
check(E.is_huge("Israel Defense Forces") and E.is_huge("Intel Corporation") and E.is_huge("SAP"), "BIG still matches whole names")
_big = E.BIG
E.BIG = E.big_regex("acme giant|example corp")          # --large-employers extends the list and keeps whole words
check(E.is_huge("Acme Giant Inc") and E.is_huge("Microsoft") and not E.is_huge("Sapling Works"), "--large-employers terms")
E.BIG = _big
E.SIZES.clear()
E.NAME_URL["acme labs"] = "https://www.linkedin.com/company/acme-labs"
check(E.shared_context(acme, [], acme, [])[2][0]["url"] == "https://www.linkedin.com/company/acme-labs", "URL by the one MarketBase name")
E.NAME_URL.clear()
apart = [(E.norm("Acme Labs"), E.ym("2023-01"), E.ym("2024-01"), "Acme Labs")]
check(E.shared_context(acme, [], apart, [])[0] == 0, "no overlap in time, no points")
sch = [(E.norm("Example University"), E.ym("2007"), E.ym("2011"), "BSc")]
sch2 = [(E.norm("Example University"), E.ym("2008"), E.ym("2012"), "BSc")]
check(E.shared_context([], sch, [], sch2)[0] == 6, "same school, same years")

# 0.3.1: an Up2Data position carries its city in location.city, so the same-city exception works for it too
up = {"positions": [{"company": "Gamma Widgets", "started_at": "2010-01", "ended_at": "2012-01",
                     "company_url": "https://www.linkedin.com/company/gamma-widgets/",
                     "location": {"raw": "Springfield, Example State", "city": "Springfield", "country": "Exampleland"}},
                    {"company": "Acme Labs", "started_at": "2020-01", "ended_at": None}]}
uj = E.jobs(up, "up2data_profile")
check(uj[0][5] == "Springfield" and uj[1][5] is None, f"city from the position's location, None when absent: {uj}")
E.SIZES["https://www.linkedin.com/company/gamma-widgets"] = 12000
gw = [(E.norm("Gamma Widgets"), E.ym("2010-01"), E.ym("2012-01"), "Gamma Widgets", "https://www.linkedin.com/company/gamma-widgets/", "springfield")]
pts, why, _ = E.shared_context(gw, [], uj[:1], [])
check(pts == 8 + 24 // 4 and why[0].endswith("same city"), f"an Up2Data position in the same city counts in full, {pts} {why}")
E.SIZES.clear()

# load_orgs: sizes by LinkedIn URL, and a URL for a name only when exactly one MarketBase company has it
class FakeCur:
    def __init__(self, rows):
        self.rows, self.sql, self.args = rows, None, None

    def execute(self, sql, args):
        self.sql, self.args = sql, args

    def fetchall(self):
        return self.rows


hx_orgs = [(E.norm("Gamma Widgets"), 1, 2, "Gamma Widgets", "https://www.linkedin.com/company/Gamma-Widgets/"),
           (E.norm("Acme Labs"), 1, 2, "Acme Labs"),                          # a position with no URL at all
           (E.norm("Twin Widgets"), 1, 2, "Twin Widgets", None, "Springfield")]
cur = FakeCur([
    ("https://www.linkedin.com/company/gamma-widgets", "gamma widgets", "https://www.linkedin.com/company/gamma-widgets/", 12000),
    ("https://www.linkedin.com/company/gamma-widgets", "gamma widgets", "https://www.linkedin.com/company/gamma-widgets/", 9000),
    ("https://www.linkedin.com/company/acme-labs", "acme labs", "https://www.linkedin.com/company/acme-labs", 40),
    ("https://www.linkedin.com/company/twin-a", "twin widgets", "https://www.linkedin.com/company/twin-a", 20000),
    ("https://www.linkedin.com/company/twin-b", "twin widgets", "https://www.linkedin.com/company/twin-b", 30),
])
E.SIZES.clear(); E.NAME_URL.clear()
E.load_orgs(cur, hx_orgs)
check(cur.args == (["https://www.linkedin.com/company/gamma-widgets"], ["acme labs", "gamma widgets", "twin widgets"]),
      f"looks up the helper's URLs (normalised) and names (lowercased): {cur.args}")
check(E.SIZES["https://www.linkedin.com/company/gamma-widgets"] == 12000, f"the largest count of a URL wins: {E.SIZES}")
check(E.NAME_URL.get("acme labs") == "https://www.linkedin.com/company/acme-labs"
      and E.SIZES.get("https://www.linkedin.com/company/acme-labs") == 40, "one company of that name: its URL and size")
check("twin widgets" not in E.NAME_URL and not any("twin" in k for k in E.SIZES), "two companies of one name: neither is used")
check(E.is_huge("Gamma Widgets", "https://www.linkedin.com/company/gamma-widgets/") and not E.is_huge("Acme Labs"),
      "is_huge reads what load_orgs filled")
E.SIZES.clear(); E.NAME_URL.clear()
E.load_orgs(FakeCur([]), [])
check(E.SIZES == {} and E.NAME_URL == {}, "a helper with no positions fills nothing")

# identifiers: a vanity URL and a URN match the same person only through shared tokens
check(E.toks(LI + "Jane-Doe") == {"jane-doe"}, "slug lowercased")
check("acoaaa123" in E.toks("ACoAAA123"), "URN lowercased")

# engagement counting
activity = {"comments": {"items": [{"target_post": {"author": {"url": LI + "dana-example"}}}]},
            "reactions": {"items": []}, "reposts": {"items": []}}
cnt = E.engagement_counts(activity,
                          {"p1": [{"reactor": {"url": LI + "dana-example"}}, {"reactor": {"url": LI + "lee-sample"}}]},
                          {"p1": [{"commenter": {"url": LI + "dana-example"}, "replies": []}]})
c = E.counts_for({"dana-example"}, cnt)
check(c["reacted_to_helper"] == 1 and c["commented_on_helper"] == 1 and c["helper_commented_on"] == 1, str(dict(c)))
check(E.counts_for({"nobody"}, cnt) == collections.Counter(), "unknown person has no counts")

# score caps at 100 and carries evidence
s = E.score(counter(reacted_to_helper=9, commented_on_helper=3, helper_commented_on=1), acme, [], acme, [], "")
check(s["ers"] == 20 + 25 + 20 + 14 and s["why"], str(s))

# light company fit
gl = {"current_company_industry": "Computer Software", "employee_count_range": "201 to 500", "location_country": "Israel"}
sc, comp, unk = F.light(gl, "founder/CEO", "Co-Founder & CEO")
check(sc == 98 and unk == ["entry_motion"], f"founder scores 8 of 10 on gtm, got {sc} {comp}")
check(F.light({"location_country": "Israel"}, "CRO", "CRO")[0] is None, "two unknowns withhold the score")
check(F.light({"current_company_industry": "Computer Software", "location_country": "Israel"}, None, "Engineer")[2] == ["size", "entry_motion"],
      "a missing input is unknown, not zero")
# self-serve gate: product-led companies are out, an unchecked motion is flagged not passed
for m in ("self_serve_paid", "free_trial", "freemium"):
    g = F.light(gl, "founder/CEO", "Co-Founder & CEO", m)
    check(g[0] == 0 and "gate" in g[1], f"{m} is gated out, got {g}")
check(F.light(gl, "founder/CEO", "Co-Founder & CEO", "demo_only")[0] == 98, "demo_only passes")
check("entry_motion" in F.light(gl, "founder/CEO", "Co-Founder & CEO")[2], "unchecked motion is listed as unknown")
# no-employer gate and the place check
for c in (None, "", "Stealth Startup", "Stealth", "Self-employed", "Freelance", "Builder"):
    g = F.light(gl, "founder/CEO", "Co-Founder & CEO", "demo_only", c)
    check(g[0] == 0 and "gate" in g[1], f"employer {c!r} is gated out, got {g}")
check(F.light(gl, "founder/CEO", "Co-Founder & CEO", "demo_only", "Acme Corp")[0] == 98, "a real employer passes")
check(F.geo_bucket("Tel Aviv District", "IL") == "IL" and F.geo_bucket("New York", "US") == "NYC"
      and F.geo_bucket("Brooklyn, New York", None) == "NYC" and F.geo_bucket("Austin, Texas", "US") == ""
      and F.geo_bucket(None, None) == "", "geo bucket")
# size, website, role and service-provider rules
g = F.light(gl, "founder/CEO", "CEO", "demo_only", "Acme", 10, "https://acme.example")
check(g[0] == 0 and "10 or fewer" in g[1]["gate"], f"size gate {g}")
check(F.light(gl, "founder/CEO", "CEO", "demo_only", "Acme", 50, "")[0] == 0, "no website is a gate")
check(F.light(gl, "founder/CEO", "CEO", "demo_only", "Acme", 50, "https://acme.example")[0] == 98, "50 with a site passes")
check(F.classify_role("Partner", "", "Acme Ventures", "Venture Capital & Private Equity") == "investor", "vc partner")
check(F.classify_role("Head of Platform", "", "Acme Capital", None) == "investor", "value creation at a fund")
check(F.classify_role("Founder & CEO", "", "Acme", "Computer Software") == "founder", "founder")
check(F.classify_role("VP Sales", "", "Acme", "Computer Software") == "operator", "operator")
check(F.category("founder", "gtm_service_provider") == "gtm_service_provider" and F.category("founder", "product_company") == "founder", "service tag")
check(F.summary([{"category": "investor", "name": "a", "title": "t", "company": "c"}]).count("B. Investors") == 1, "summary")
# ERS 0.2: institutional-only cap, own-company multiplier, helper labels
hx = [("peer", 2020 * 12 + 1, 2022 * 12 + 1, "Peer"), ("idf", 2010 * 12, 2013 * 12, "Israel Defense Forces")]
E.OWN_COMPANIES = E.re.compile("peer", E.re.I)
cx_army = [("idf", 2010 * 12, 2013 * 12, "Israel Defense Forces")]
pts, *_ = E.shared_context(hx, [], cx_army, [])
check(pts <= 8, f"army overlap alone is capped at 8, got {pts}")
pts_own, *_ = E.shared_context(hx, [], [("peer", 2020 * 12 + 1, 2022 * 12 + 1, "Peer")], [])
check(pts_own == 22 * 3 // 2 or pts_own == min(35, (8 + 24 // 4) * 3 // 2), f"own-company overlap counts 1.5x, got {pts_own}")
E.OWN_COMPANIES = E.re.compile(r"(?!)")
r = {"ers": 14, "why": ["x"]}
check(E.apply_label(r, "known")["ers"] == 40 and E.apply_label(r, "weak")["ers"] == 5
      and E.apply_label(r, "dormant")["ers"] == 25 and E.apply_label(r, None)["ers"] == 14, "labels override")
print("ok")
