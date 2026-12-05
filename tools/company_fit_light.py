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
unknowns so a reader sees it was never checked. 0.1 had no such check and ranked Spinach and Anima high.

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

VERSION = "0.2-light"
TECH = re.compile(r"(software|saas|it services|information technology|cyber|security|cloud|data|artificial|internet|"
                  r"computer|telecom|fintech|payments|developer|devops|analytics|marketing technology|ai\b)", re.I)
B2B_OTHER = re.compile(r"(financial services|business consulting|staffing|advertising|professional|insurance|"
                       r"logistics|manufactur|semiconductor|electronic)", re.I)
SIZE = {"1 to 10": 2, "11 to 50": 15, "51 to 200": 25, "201 to 500": 25, "501 to 1000": 25,
        "1001 to 5000": 18, "5001 to 10000": 10, "10001+": 10, "10001 to 50000": 10}
SELF_SERVE = ("self_serve_paid", "free_trial", "freemium")
MAX = {"b2b_tech": 30, "size": 25, "hq": 15, "seniority": 20, "gtm": 10}
HQ_12 = ("United Kingdom", "Canada", "Germany", "France", "Netherlands", "Ireland", "Sweden", "Denmark", "Australia")


def light(gl: dict | None, buyer, title: str | None, entry_motion: str | None = None) -> tuple[int | None, dict, list[str]]:
    """Returns (score or None, components, unknown component names). A self-serve company scores 0 with a gate."""
    gl = gl or {}
    comp: dict = {}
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
        buyer = None
    score, comp, unknown = light(row[0] if row else None, buyer, title)
    print(f"light company fit {VERSION}: {score}  components={comp}  unknown={unknown}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
