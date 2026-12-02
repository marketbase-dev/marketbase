#!/usr/bin/env python3
"""Exercise tools/moltsets.py, tools/moltsets_enrich_people.py and tools/moltsets_queue.py against a database that
already has every migration applied, on SYNTHETIC leads and a FAKE MoltSets (no network). Everything runs inside
ONE transaction that is always rolled back: the tools' own commits are swallowed by a wrapper, so the rerun checks
still see the first run's rows and nothing survives.

Proves: the three endpoint policy rows exist (108); the tiers hold the right leads, each lead once, in the right
order; --plan writes nothing but the account log; --execute stores every answer (a miss too) before applying, fills
only empty lead fields, appends a signal only when the profile changed, creates the employer through the existing
helper, attaches a business email through lead_identity_claim without flagging anything, and leaves an address another
lead holds alone; a rerun makes no HTTP call and adds nothing; the token reserve is never spent; the run record is
one active harvest/moltsets_enrich row, replaced only with --supersede-previous.

Usage:
  python3 scripts/check_moltsets.py                 # MARKETBASE_URL (CI)
  python3 scripts/check_moltsets.py --url postgresql://...
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import moltsets as M  # noqa: E402
import moltsets_enrich_people as E  # noqa: E402
import moltsets_queue as Q  # noqa: E402
import test_moltsets as FX  # noqa: E402

FAILS: list[str] = []
TOTAL = 0
LI = "https://www.linkedin.com/in/"


def check(name, cond, detail=""):
    global TOTAL
    TOTAL += 1
    if not cond:
        FAILS.append(f"{name} {detail}".strip())


class NoCommit:
    """The tools commit as they go; this keeps everything in the one transaction the check rolls back."""

    def __init__(self, conn):
        self._c = conn

    def cursor(self, *a, **k):
        return self._c.cursor(*a, **k)

    def commit(self):
        pass

    def rollback(self):
        pass

    def __getattr__(self, n):
        return getattr(self._c, n)


def one(cur, sql, *p):
    cur.execute(sql, p)
    return cur.fetchone()[0]


class A:
    """Stands in for the argparse namespace."""

    def __init__(self, **kw):
        self.client, self.tier, self.leads_file = "Northwind", None, None
        self.execute, self.max_records, self.include_experience = False, None, False
        self.__dict__.update(kw)


def run(conn, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        return E.run(conn, A(**kw), log=lambda *_: None, leads=kw.pop("leads", None))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url")
    a = ap.parse_args()
    url = a.url or os.environ.get("MARKETBASE_URL") or sys.exit("No database. Pass --url or set MARKETBASE_URL.")
    import psycopg
    real = psycopg.connect(url, autocommit=False)
    conn = NoCommit(real)
    cur = real.cursor()

    # -- 108: the policy rows
    cur.execute("SELECT endpoint, fresh_days FROM enrichment_source_policy WHERE api = 'moltsets' ORDER BY endpoint")
    check("policy rows (108)", cur.fetchall() == [("/get_account", 1), ("/reverse_linkedin_lookup", 30), ("/search_people", 7)])

    # -- the instance: an operator with their own lead, and synthetic people
    op_urn = "ACoAAfixturefixturefixture1"
    owner = one(cur, "INSERT INTO leads (linkedin_url, name, linkedin_urn) VALUES (%s, 'Casey Northwind', %s) RETURNING id", LI + "casey-northwind", op_urn)
    cur.execute("""INSERT INTO outbound_operators (display_name, channel, channel_identifier, unipile_account_id)
                   VALUES ('Casey Northwind', 'linkedin', %s, 'acct-1')""", (op_urn,))

    def lead(slug, title=None, headline=None, company=None):
        return one(cur, "INSERT INTO leads (linkedin_url, name, current_title, headline, current_company) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                   LI + slug, slug.title(), title, headline, company)

    strong = lead("hit-strong", None, "Fractional advisor")            # tier 1, strong, connector fit
    medium = lead("hit-medium", "CRO")                                  # tier 1, medium, ICP fit
    touch = lead("hit-touch", None, "Head of Growth")                   # tier 3: in touch + ICP title
    net_fit = lead("miss-net-fit", "Director of Marketing")             # tier 4
    net_rest = lead("hit-net-rest", "Software Engineer", "Builder")     # tier 5
    reactor = lead("hit-reactor", "Software Engineer")                  # own posts only, no title: in no tier
    reactor_net = lead("hit-reactor-net", "Accountant")                 # own posts + network: tier 2
    token_only = one(cur, "INSERT INTO leads (linkedin_url, name) VALUES (%s, 'Token Only') RETURNING id", LI + "ACoAAtokenonlyfixture1234")
    cur.execute("INSERT INTO lead_identities (lead_id, kind, value, source) VALUES (%s, 'linkedin_url', %s, 'fixture')", (token_only, LI + "token-vanity"))
    other = lead("hit-other-holder", "Engineer")
    refused = lead("bad-slug-refused", "Engineer")                      # the API refuses the URL itself
    cur.execute("INSERT INTO lead_identities (lead_id, kind, value, source) VALUES (%s, 'email', 'shared@acme.example', 'fixture')", (other,))

    for lid, tier, ms in ((strong, "strong", "1700000000000"), (medium, "medium", "1700000009000")):
        cur.execute("INSERT INTO signals (subject_lead_id, enricher_name, enricher_version, payload) VALUES (%s, 'operator_ties', 'ties-1.0', %s::jsonb)",
                    (lid, json.dumps({"tier": tier, "connected_at": ms})))
    cur.execute("INSERT INTO signals (subject_lead_id, enricher_name, enricher_version, payload) VALUES (%s, 'operator_ties', 'ties-1.0', %s::jsonb)",
                (net_fit, json.dumps({"tier": "weak", "connected_at": "1"})))
    for lid in (touch, net_fit, net_rest, reactor_net, token_only):
        cur.execute("""INSERT INTO lead_sources (lead_id, source_type, source_label, source_date, raw_data)
                       VALUES (%s, 'founder_network_export', 'fixture connections', '2026-12-01', %s::jsonb)""",
                    (lid, json.dumps({"created_at": "1700000005000"})))
    for lid in (reactor, reactor_net):
        cur.execute("INSERT INTO lead_sources (lead_id, source_type, source_label) VALUES (%s, 'engagers_research', 'Casey Northwind (own posts)')", (lid,))
    cur.execute("INSERT INTO lead_tags (lead_id, tag) VALUES (%s, 'operator:in_touch')", (touch,))

    # -- the tiers
    tiers = Q.compute_tiers(cur)
    ids = {t: [r["lead_id"] for r in rows] for t, rows in tiers.items()}
    check("tier 1 holds strong then medium", ids[1] == [strong, medium], ids[1])
    check("tier 2 is the own-post reactor in the network", ids[2] == [reactor_net], ids[2])
    check("tier 3 is in touch + ICP title", ids[3] == [touch], ids[3])
    check("tier 4 is network + title", ids[4] == [net_fit], ids[4])
    check("tier 5 is the rest, token-only lead included", sorted(ids[5]) == sorted([net_rest, token_only]), ids[5])
    check("an own-post reactor with nothing else is in no tier", reactor not in sum(ids.values(), []))
    check("each lead once", len(sum(ids.values(), [])) == len(set(sum(ids.values(), []))))
    urls = {r["lead_id"]: r["url"] for rows in tiers.values() for r in rows}
    check("a token URL resolves to the vanity identity", urls[token_only] == LI + "token-vanity", urls.get(token_only))

    def counts():
        return {t: one(cur, f"SELECT count(*) FROM {t}") for t in ("leads", "signals", "companies", "lead_identities", "lead_tags")}

    # -- the plan writes nothing (the account log row aside)
    api = FX.FakeApi(balance=999)
    M._http = api.http
    leads = [r for rows in tiers.values() for r in rows]
    before = counts()
    plan = run(conn, tier=[1, 2, 3, 4, 5], leads=leads)
    check("plan writes nothing", counts() == before, f"{before} -> {counts()}")
    check("plan makes no lookup call", all(t == "get_account" for t, _ in api.calls), api.calls)
    check("plan counts", plan["targets"] == 7 and plan["to_fetch"] == 7 and plan["tokens_that_would_be_used_at_most"] == 7, plan)

    # -- execute
    api = FX.FakeApi(balance=999)
    api.record = lambda u: {"full_name": "Dana Acme", "title": "VP Sales", "headline": "Selling things", "summary": "About Dana",
                            "city": "New York", "country": "United States",
                            "business_email": ("shared@acme.example" if "hit-strong" in u else f"{u.rsplit('/', 1)[-1]}@acme.example"),
                            "business_email_risk_score": "A", "business_email_validated_at": "2026-11-01",
                            "company": {"name": "Acme Corp", "linkedin_url": "https://www.linkedin.com/company/Acme-Corp/",
                                        "industry": "Software", "website_url": "https://acme.example", "employee_count": 120,
                                        "employee_range": "51-200"}}
    M._http = api.http
    leads2 = leads + [{"lead_id": other, "url": LI + "hit-other-holder", "tier": 5},
                      {"lead_id": refused, "url": LI + "bad-slug-refused", "tier": 5}]
    cur.execute("UPDATE leads SET current_title = 'Kept Title' WHERE id = %s", (medium,))
    before = counts()
    rep = run(conn, tier=[1, 2, 3, 4, 5], leads=leads2, execute=True)
    f, ap = rep["fetch"], rep["apply"]
    check("every lookup answered", f["found"] == 6 and f["not_found"] == 2 and f["rejected"] == 1 and f["tokens_spent"] == 6 and f["stopped"] == "done", f)
    sent = [u for t, b in api.calls if t == "reverse_linkedin_lookup" for u in b["linkedin_urls"]]
    check("a token-URL lead was looked up by its vanity URL, never the token", LI + "token-vanity" in sent and not any("ACoAA" in u for u in sent), sent)
    sigs = one(cur, "SELECT count(*) FROM signals WHERE enricher_name = 'moltsets_person'")
    check("one signal per found profile", sigs == 6 == ap["signals_new"], (sigs, ap))
    cur.execute("SELECT count(*) FROM enrichment_calls WHERE api = 'moltsets' AND endpoint = '/reverse_linkedin_lookup' AND success")
    check("every answer cached, misses included", cur.fetchone()[0] == 9)
    cur.execute("SELECT cost FROM enrichment_calls WHERE api = 'moltsets' AND params->>'linkedin_url' = %s", (LI + "miss-net-fit",))
    check("a miss is cached at cost 0", cur.fetchone()[0] == 0)
    cur.execute("SELECT response->>'status' FROM enrichment_calls WHERE api = 'moltsets' AND params->>'linkedin_url' = %s", (LI + "bad-slug-refused",))
    check("a refused URL is cached as such, so it is not asked again", cur.fetchone() == ("invalid_input",))
    cur.execute("SELECT current_title, headline, bio, current_company, current_company_url, city, country FROM leads WHERE id = %s", (medium,))
    t = cur.fetchone()
    check("fill-only: an existing title is never overwritten", t[0] == "Kept Title", t)
    check("fill-only: empty fields are filled", t[1:] == ("Selling things", "About Dana", "Acme Corp", "https://www.linkedin.com/company/acme-corp", "New York", "US"), t)
    cur.execute("SELECT current_title, headline FROM leads WHERE id = %s", (strong,))
    check("a headline already there is kept", cur.fetchone() == ("VP Sales", "Fractional advisor"))
    check("the employer was created once, through the helper", one(cur, "SELECT count(*) FROM companies WHERE linkedin_slug = 'acme-corp'") == 1)
    check("business email attached additively", one(cur, "SELECT count(*) FROM lead_identities WHERE kind = 'email' AND source = 'moltsets_enrich_people.py' AND NOT is_primary") == 5 == ap["email_attached"], ap)
    check("an email another lead holds stays with its owner", one(cur, "SELECT lead_id FROM lead_identities WHERE kind = 'email' AND value = 'shared@acme.example'") == other and ap["email_held_by_another_lead"] == 1)
    check("no duplicate flag was raised for it", one(cur, "SELECT count(*) FROM lead_tags WHERE tag LIKE 'flag:duplicate%%' OR tag = 'expansion:do_not_push'") == 0)
    check("leads.email untouched", one(cur, "SELECT count(*) FROM leads WHERE email IS NOT NULL") == 0)
    check("the risk grade is in the signal", one(cur, "SELECT count(*) FROM signals WHERE enricher_name = 'moltsets_person' AND payload->>'business_email_risk_score' = 'A'") == 6)

    # -- a rerun asks for nothing and writes nothing
    api.calls.clear()
    after_first = counts()
    rep2 = run(conn, tier=[1, 2, 3, 4, 5], leads=leads2, execute=True)
    check("rerun makes no lookup call", not [c for c in api.calls if c[0] != "get_account"], api.calls)
    check("rerun adds nothing", counts() == after_first and rep2["already_enriched"] == 6 and rep2["looked_up_not_found"] == 3 and rep2["cached_to_apply"] == 0, (after_first, counts(), rep2))

    # -- the profile changed: one new signal row, the old one kept; an unchanged one adds none
    c2 = real.cursor()
    stats = E.new_stats()
    prof = json.loads(json.dumps(M.cached_lookup(conn, LI + "hit-medium")["results"]))
    E.apply_profile(c2, medium, prof, stats)
    check("an unchanged profile adds no signal", stats["signals_new"] == 0 and stats["leads_written"] == 0, stats)
    prof["title"] = "Chief Revenue Officer"
    E.apply_profile(c2, medium, prof, stats)
    check("a changed profile appends a signal", stats["signals_new"] == 1 and one(cur, "SELECT count(*) FROM signals WHERE subject_lead_id = %s AND enricher_name = 'moltsets_person'", medium) == 2)
    check("and still never overwrites the lead", one(cur, "SELECT current_title FROM leads WHERE id = %s", medium) == "Kept Title")

    # -- the token reserve is never spent
    cur.execute("DELETE FROM enrichment_calls WHERE api = 'moltsets' AND endpoint = '/reverse_linkedin_lookup'")
    tight = FX.FakeApi(balance=7)                                         # usable = 2
    M._http = tight.http
    st = M.enrich_linkedin(conn, [LI + f"hit-reserve-{i}" for i in range(10)], log=lambda *_: None)
    check("the reserve of 5 tokens is kept", tight.balance == 5 and st["tokens_spent"] == 2 and st["stopped"] == "token reserve reached", (tight.balance, st))

    # -- the run record
    api = FX.FakeApi(balance=999)
    M._http = api.http
    M.enrich_linkedin(conn, [LI + "hit-evidence"], log=lambda *_: None)
    own = Q.owner_lead(cur)
    check("the operator's lead is found from outbound_operators", own == owner, own)
    prog = {1: {"done": 2, "size": 2}}
    rep3 = {"fetch": {"found": 2, "not_found": 0, "tokens_spent": 2}, "plan_after": "free", "balance_after": 997}
    n1 = Q.record_run(cur, own, rep3, prog, False)
    check("first run recorded", n1.startswith("run recorded"), n1)
    n2 = Q.record_run(cur, own, rep3, prog, False)
    check("a second row is refused without --supersede-previous", n2.startswith("run not recorded") and one(
        cur, "SELECT count(*) FROM assertions WHERE namespace = 'harvest' AND key = 'moltsets_enrich'") == 1, n2)
    n3 = Q.record_run(cur, own, {**rep3, "balance_after": 995}, {1: {"done": 4, "size": 4}}, True)
    cur.execute("SELECT count(*), count(*) FILTER (WHERE removed_at IS NULL) FROM assertions WHERE namespace = 'harvest' AND key = 'moltsets_enrich'")
    check("--supersede-previous keeps both rows, one active", n3.startswith("run recorded") and cur.fetchone() == (2, 1), n3)
    check("the old row says what replaced it", one(cur, "SELECT count(*) FROM assertions WHERE key = 'moltsets_enrich' AND removed_reason LIKE 'superseded by %%'") == 1)
    check("last_run reads the newest row", Q.last_run(cur, own)["tiers"] == {"1": {"done": 4, "of": 4}})

    real.rollback()
    real.close()
    if FAILS:
        print(f"FAIL {len(FAILS)} of {TOTAL} checks")
        for f in FAILS:
            print("  -", f)
        return 1
    print(f"ok {TOTAL} checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
