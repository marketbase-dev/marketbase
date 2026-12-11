#!/usr/bin/env python3
"""company-fit-light

The cheap slice of the Tipline fit rubric (competitor_targeting/company_fit_rubric.yaml): five components that
can be read from data we already store about a person and their company, with no web reading and no spend.
Version 0.1-light. The weights are Claude's defaults, not the operator's; change them only by bumping VERSION.

  b2b_tech   30  industry is software, cyber, cloud, data, AI, fintech and the like (15 other B2B, 5 other)
  size       25  employee range; the 51-1000 band scores best (Series B/C shape)
  hq         15  Israel and the US 15, other English-speaking and EU markets 12, else 5
  seniority  20  the person's current title passes the Tipline buyer rule (a caller passes buyer=True)
  gtm        10  a revenue, sales, growth or marketing title 10; founder, CEO, president, owner 8

Gate (0.2, 2026-12-05): a company with self-serve signup is product-led, not sales-led, and is out whatever else
it scores. `entry_motion` (the `icp/entry_motion` value: demo_only, mixed, self_serve_paid, free_trial, freemium,
unclear, or None when nobody has looked) of self_serve_paid, free_trial or freemium returns score 0 with a gate
in the components. Nobody having looked is None, not a pass: the score then carries `entry_motion` among the
unknowns so a reader sees it was never checked. 0.1 had no such check and ranked product-led companies high.

Gate 2 (0.3): a profile that names no real employer is out. Anyone customer-facing at a sales-led company shows
their employer on their profile, so a blank company, "stealth", "self-employed", "freelance", "confidential" or
a one-word placeholder is a disqualification, not an unknown. `company` is the employer name on the profile.

Gate 3 (0.4): a company of 1 to 10 employees (LinkedIn company size) is too small to run a sales motion, and a company
whose LinkedIn page lists no website cannot be checked, so both are out. `size_max` is the top of the LinkedIn size
band, `website` the website field of the LinkedIn company page.

Service providers (0.4): a small company that sells sales, marketing, outreach or go-to-market services is not a
prospect. `category()` returns "gtm_service_provider" for it from the website judgment (`service_type`) and such a
person is tagged, never scored. `classify_role()` sorts a profile into founder, operator, investor (VC and PE
people of any function, value-creation included) or other; `summary()` prints the three-way count and then the list.

`geo_bucket(city, country)` is the lightweight place check: "IL" for Israel, "NYC" for the New York metro
(New York, Brooklyn, Manhattan, Queens, Bronx, Staten Island, Jersey City, Hoboken, Newark, Long Island,
Westchester, Stamford), else "". It reads the profile's own location text, so a person with no location gets "".

A component whose input is missing is `None`, never 0 (the rubric's rule: an unseen input is an exception, not a
zero). The score is rescaled over the known components, and is withheld (None) when more than one is unknown.
A full prospect fit score (`fit/score` on the company) supersedes this one when the company has it.

Input `gl` is the `getleads_person` signal payload (current_company_industry, employee_count_range,
location_country). Any dict with those keys works.

Usage:
  python3 company_fit_light.py --client "Impact 11" --lead-url https://www.linkedin.com/in/someone
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

VERSION = "0.4-light"
TECH = re.compile(r"(software|saas|it services|information technology|cyber|security|cloud|data|artificial|internet|"
                  r"computer|telecom|fintech|payments|developer|devops|analytics|marketing technology|ai\b)", re.I)
B2B_OTHER = re.compile(r"(financial services|business consulting|staffing|advertising|professional|insurance|"
                       r"logistics|manufactur|semiconductor|electronic)", re.I)
SIZE = {"1 to 10": 2, "11 to 50": 15, "51 to 200": 25, "201 to 500": 25, "501 to 1000": 25,
        "1001 to 5000": 18, "5001 to 10000": 10, "10001+": 10, "10001 to 50000": 10}
NO_EMPLOYER = re.compile(r"^\s*(|\?|none|n/?a|stealth.*|self[- ]?employed|freelance.*|independent.*|confidential|"
                         r"building|builder|stealth mode|startup|my company|private)\s*$", re.I)
NYC = re.compile(r"(new york|\bnyc\b|brooklyn|manhattan|queens|bronx|staten island|jersey city|hoboken|newark|"
                 r"long island|westchester|stamford)", re.I)


def geo_bucket(city: str | None, country: str | None) -> str:
    c, k = city or "", (country or "")
    if re.search(r"israel", c, re.I) or k in ("IL", "Israel"):
        return "IL"
    return "NYC" if NYC.search(c) else ""


SELF_SERVE = ("self_serve_paid", "free_trial", "freemium")
MAX = {"b2b_tech": 30, "size": 25, "hq": 15, "seniority": 20, "gtm": 10}
HQ_12 = ("United Kingdom", "Canada", "Germany", "France", "Netherlands", "Ireland", "Sweden", "Denmark", "Australia")


def light(gl: dict | None, buyer, title: str | None, entry_motion: str | None = None, company: str | None = "-", size_max: int | None = None, website: str | None = "-") -> tuple[int | None, dict, list[str]]:
    """Returns (score or None, components, unknown component names). A self-serve company scores 0 with a gate."""
    gl = gl or {}
    comp: dict = {}
    if company != "-" and NO_EMPLOYER.match(company or ""):
        return 0, {"gate": "no employer on the profile"}, []
    if website != "-" and not (website or "").strip():
        return 0, {"gate": "no website on the company's LinkedIn page"}, []
    if size_max is not None and size_max <= 10:
        return 0, {"gate": "company has 10 or fewer employees"}, []
    if entry_motion in SELF_SERVE:
        return 0, {"gate": f"self-serve signup ({entry_motion}): product-led, not sales-led"}, []
    ind = gl.get("current_company_industry")
    comp["b2b_tech"] = 30 if ind and TECH.search(ind) else 15 if ind and B2B_OTHER.search(ind) else 5 if ind else None
    sz = gl.get("employee_count_range")
    comp["size"] = SIZE.get(sz, 10) if sz else None
    cc = gl.get("location_country")
    comp["hq"] = None if not cc else 15 if cc in ("Israel", "United States") else 12 if cc in HQ_12 else 5
    comp["seniority"] = 20 if buyer else 0
    t = title or ""
    comp["gtm"] = (10 if re.search(r"(sales|revenue|gtm|go.to.market|growth|marketing|business development|cro|cmo)", t, re.I)
                   else 8 if re.search(r"(ceo|founder|president|owner)", t, re.I) else 0)
    unknown = [k for k in MAX if comp[k] is None]
    if entry_motion is None or entry_motion == "unclear":
        unknown_motion = ["entry_motion"]
    else:
        unknown_motion = []
    if len(unknown) > 1:
        return None, comp, unknown
    known = [k for k in MAX if comp[k] is not None]
    return round(100 * sum(comp[k] for k in known) / sum(MAX[k] for k in known)), comp, unknown + unknown_motion


FUND = re.compile(r"(venture|\bvc\b|private equity|\bpe\b|capital|ventures|investment|growth equity|fund\b|partners\b)", re.I)
INVESTOR_TITLE = re.compile(r"(investor|partner|principal|associate|platform|value creation|operating|scout|"
                            r"portfolio|talent|community|head of (talent|platform|people|network))", re.I)
FOUNDER = re.compile(r"(founder|co-?found|\bceo\b|chief executive|president|owner)", re.I)
OPERATOR = re.compile(r"(sales|revenue|gtm|go.to.market|growth|marketing|business development|biz.?dev|\bcro\b|"
                      r"\bcmo\b|demand|revops|commercial)", re.I)


def classify_role(title: str | None, headline: str | None, company: str | None, industry: str | None) -> str:
    """founder | operator | investor | other. Investor covers VC and PE firms' people of any function."""
    t, h, c, i = title or "", headline or "", company or "", industry or ""
    at_fund = bool(re.search(r"(venture capital|private equity)", i, re.I) or FUND.search(c))
    if at_fund and (INVESTOR_TITLE.search(t) or INVESTOR_TITLE.search(h) or not FOUNDER.search(t)):
        return "investor"
    if re.search(r"\binvestor\b|\bangel\b", t + " " + h, re.I) and not FOUNDER.search(t):
        return "investor"
    if FOUNDER.search(t):
        return "founder"
    return "operator" if OPERATOR.search(t) else "other"


def category(role: str, service_type: str | None) -> str:
    """Tag only: a founder or operator whose company sells GTM services is a service provider, never scored."""
    return "gtm_service_provider" if service_type == "gtm_service_provider" and role in ("founder", "operator") else role


def summary(rows: list[dict]) -> str:
    """rows: dicts with category, name, title, company, fit (None when not scored). High-level counts, then the scored list."""
    n = lambda c: sum(1 for r in rows if r["category"] == c)  # noqa: E731
    scored = sorted((r for r in rows if r.get("fit") is not None), key=lambda r: -(r.get("priority") or 0))
    out = [f"A. Founders or sellers at qualified companies: {len(scored)}",
           f"B. Investors (VC and PE, value creation included): {n('investor')}",
           f"C. GTM service providers, tagged not scored: {n('gtm_service_provider')}", ""]
    out += [f"{r.get('priority', ''):>4}  {r['name']} | {r['title']} | {r['company']}" for r in scored]
    return "\n".join(out)


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from lib import connect, lead_id_for_linkedin_url
    ap = argparse.ArgumentParser(description="Light company fit of one lead, from stored data only.")
    ap.add_argument("--client", required=True)
    ap.add_argument("--lead-url", required=True)
    a = ap.parse_args()
    conn = connect(a.client)
    cur = conn.cursor()
    lid = lead_id_for_linkedin_url(cur, a.lead_url)
    if not lid:
        print("no such lead")
        return 1
    cur.execute("SELECT payload FROM signals WHERE subject_lead_id = %s AND enricher_name = 'getleads_person' "
                "ORDER BY enriched_at DESC LIMIT 1", (lid,))
    row = cur.fetchone()
    cur.execute("SELECT current_title FROM leads WHERE id = %s", (lid,))
    title = cur.fetchone()[0]
    try:
        from sales_nav_network_search import buyer_role
        buyer = buyer_role(title)
    except ImportError:
        print("warning: sales_nav_network_search is not importable; buyer role is unknown", file=sys.stderr)
        buyer = None
    score, comp, unknown = light(row[0] if row else None, buyer, title)
    print(f"light company fit {VERSION}: {score}  components={comp}  unknown={unknown}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
