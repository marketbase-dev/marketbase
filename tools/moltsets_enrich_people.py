#!/usr/bin/env python3
"""Enrich leads with MoltSets profiles, then write them onto the leads. Counts only; no personal data is printed.

MoltSets `/reverse_linkedin_lookup` turns a LinkedIn profile URL into the person's current role, headline,
summary, location, a business email (with a deliverability grade) and the employer's firmographics. It
replaces Blitz's person enrichment (tools/moltsets.py is the client; this is the fetch-and-apply step, shaped
like blitz_enrich_people.py).

    python3 moltsets_enrich_people.py --client "<instance>" --tier 1 --plan
    python3 moltsets_enrich_people.py --client "<instance>" --tier 1 --tier 2 --execute [--max-records N]
    python3 moltsets_enrich_people.py --client "<instance>" --leads-file leads.txt --execute [--include-experience]

Targets: `--tier N` (repeatable) takes the priority queue of tools/moltsets_queue.py, in its order; `--leads-file`
is a text file with one lead id or LinkedIn profile URL per line. A lead is "done" when it has a
`moltsets_person` signal; a lead whose lookup is already in the cache costs nothing and is applied without a call.

--plan   prints counts and the tokens that WOULD be used. Writes nothing and calls nothing but /get_account (free).
--execute fetches (cache first, batches of up to 100, sized from /get_account every time) and applies each batch
         as it arrives. --max-records caps the records CHARGED in this run; the default is the token balance
         minus the 5-token reserve, read from /get_account (no cap on an unlimited plan).

APPLY, per found profile, every write keyed by the lead's id with the row count asserted:
  signals          enricher `moltsets_person`, payload = the profile as MoltSets returned it (it carries the email's
                   risk grade). Append-only: a new row only when the profile differs from the lead's latest one.
  leads            current_title, headline, bio (the LinkedIn summary), current_company, current_company_url, city,
                   country (a 2-letter code, only when the name is known) -- FILL-ONLY: a field that already holds a
                   value is never overwritten.
  companies        the employer, through lib.upsert_company_from_qualification (matched on the LinkedIn slug,
                   fill-only); a company without a LinkedIn page is not written.
  lead_identities  the business email, ADDITIVE, only through lead_identity_claim (non-primary, no verified_at:
                   the grade measures deliverability, not that the address is theirs). An address another lead
                   already holds is counted and left alone. leads.email is never touched.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api_cache  # noqa: E402,F401  (imported so a missing module fails before any API call)
import moltsets  # noqa: E402
from lib import connect, lead_id_for_linkedin_url, member_urn_token, normalize_linkedin_url, upsert_company_from_qualification  # noqa: E402

try:                                                       # the public lib may lag the toolkit's
    from lib import live_lead_id                           # noqa: E402
except ImportError:                                        # pragma: no cover
    def live_lead_id(cur, lead_id):
        seen = set()
        while lead_id is not None and lead_id not in seen:
            seen.add(lead_id)
            cur.execute("SELECT merged_into FROM leads WHERE id = %s", (lead_id,))
            row = cur.fetchone()
            if not row or row[0] is None:
                return lead_id
            lead_id = row[0]
        return lead_id

ENRICHER, VERSION, ASSERTED_BY = "moltsets_person", "moltsets_person_v1", "moltsets_enrich_people.py"
VANITY_RE = re.compile(r"^https://www\.linkedin\.com/in/[^/?#]+$")
COMPANY_RE = re.compile(r"linkedin\.com/company/([^/?#]+)", re.I)

# MoltSets names the country in full; leads.country holds ISO 3166 alpha-2. Only these are mapped; any other
# name leaves the field empty (a wrong code is worse than none).
COUNTRY_CODES = {
    "united states": "US", "united states of america": "US", "usa": "US", "israel": "IL", "india": "IN",
    "united kingdom": "GB", "uk": "GB", "canada": "CA", "france": "FR", "pakistan": "PK", "germany": "DE",
    "australia": "AU", "netherlands": "NL", "spain": "ES", "italy": "IT", "brazil": "BR", "mexico": "MX",
    "ireland": "IE", "switzerland": "CH", "sweden": "SE", "norway": "NO", "denmark": "DK", "finland": "FI",
    "belgium": "BE", "austria": "AT", "poland": "PL", "portugal": "PT", "singapore": "SG", "japan": "JP",
    "china": "CN", "south korea": "KR", "united arab emirates": "AE", "south africa": "ZA", "nigeria": "NG",
    "argentina": "AR", "colombia": "CO", "chile": "CL", "turkey": "TR", "ukraine": "UA", "romania": "RO",
    "greece": "GR", "czechia": "CZ", "czech republic": "CZ", "hungary": "HU", "new zealand": "NZ",
    "philippines": "PH", "indonesia": "ID", "vietnam": "VN", "thailand": "TH", "malaysia": "MY",
    "egypt": "EG", "kenya": "KE", "saudi arabia": "SA", "bangladesh": "BD", "sri lanka": "LK", "russia": "RU",
}


def country_code(name: str | None) -> str | None:
    n = (name or "").strip()
    if len(n) == 2 and n.isalpha():
        return n.upper()
    return COUNTRY_CODES.get(n.lower())


def company_url(u: str | None) -> str | None:
    m = COMPANY_RE.search(u or "")
    return f"https://www.linkedin.com/company/{m.group(1).lower()}" if m else None


# ------------------------------------------------------------------------------------------- targets

def vanity_urls(cur, lead_ids: list) -> dict:
    """{lead id: the vanity profile URL to look up}. The lead's own URL when it is a /in/<handle> one; else a
    vanity URL held in lead_identities; a lead with neither is absent (a member-URN URL cannot be looked up)."""
    out = {}
    if not lead_ids:
        return out
    cur.execute("SELECT id, linkedin_url FROM leads WHERE id = ANY(%s) AND merged_into IS NULL", (list(lead_ids),))
    rows = cur.fetchall()
    missing = []
    for lid, url in rows:
        u = normalize_linkedin_url(url)
        if VANITY_RE.match(u) and not member_urn_token(u):
            out[lid] = u
        else:
            missing.append(lid)
    if missing:
        cur.execute("""SELECT lead_id, value FROM lead_identities WHERE kind = 'linkedin_url' AND lead_id = ANY(%s)
                       ORDER BY is_primary DESC, created_at""", (missing,))
        for lid, value in cur.fetchall():
            u = normalize_linkedin_url(value)
            if lid not in out and VANITY_RE.match(u) and not member_urn_token(u):
                out[lid] = u
    return out


def read_leads_file(cur, path: str) -> list[dict]:
    """One lead id or LinkedIn URL per line -> [{lead_id, url}] in file order, unknown lines counted by the caller."""
    ids, bad = [], 0
    for line in Path(path).read_text().splitlines():
        t = line.strip()
        if not t or t.startswith("#"):
            continue
        if re.fullmatch(r"[0-9a-fA-F-]{36}", t):
            cur.execute("SELECT id FROM leads WHERE id = %s", (t,))
            row = cur.fetchone()
            lid = row[0] if row else None
        else:
            lid = lead_id_for_linkedin_url(cur, t)
        lid = live_lead_id(cur, lid) if lid else None
        if lid is None:
            bad += 1
        elif lid not in ids:
            ids.append(lid)
    urls = vanity_urls(cur, ids)
    return [{"lead_id": i, "url": urls.get(i)} for i in ids], bad


def classify(conn, leads: list[dict], include_experience: bool = False) -> dict:
    """Split targets into: done (a moltsets_person signal exists), missed (looked up, MoltSets holds no profile, or
    refused the URL as invalid input: nothing more to do), cached (a found profile is cached, no signal yet: applied for free), todo (needs a call), no_url (no
    vanity URL to look up). Order is kept."""
    cur = conn.cursor()
    ids = [l["lead_id"] for l in leads]
    done = set()
    if ids:
        cur.execute("SELECT DISTINCT subject_lead_id FROM signals WHERE enricher_name = %s AND subject_lead_id = ANY(%s)",
                    (ENRICHER, ids))
        done = {r[0] for r in cur.fetchall()}
    urls = [l["url"] for l in leads if l["url"] and l["lead_id"] not in done]
    cached = moltsets.cached_status(conn, urls, include_experience)
    out = {"done": [], "missed": [], "cached": [], "todo": [], "no_url": []}
    for l in leads:
        if l["lead_id"] in done:
            out["done"].append(l)
        elif not l["url"]:
            out["no_url"].append(l)
        elif cached.get(l["url"]) in ("not_found", "invalid_input"):
            out["missed"].append(l)
        elif l["url"] in cached:
            out["cached"].append(l)
        else:
            out["todo"].append(l)
    return out


# --------------------------------------------------------------------------------------------- apply

def _fills(current: dict, wanted: dict) -> dict:
    return {c: v for c, v in wanted.items() if v and not (current.get(c) or "").strip()}


def apply_profile(cur, lead_id, rec: dict, stats: dict) -> None:
    """Write one found profile onto its lead. Everything is keyed by the lead's id and every write asserts its rowcount."""
    lead_id = live_lead_id(cur, lead_id)          # merge_leads --auto may have merged this lead since it was selected
    company = rec.get("company") or {}
    # 1. signal: append-only, a new row only when the profile differs from the lead's latest one
    payload = json.dumps(rec, sort_keys=True)
    cur.execute("""SELECT payload = %s::jsonb FROM signals WHERE subject_lead_id = %s AND enricher_name = %s
                    ORDER BY enriched_at DESC, id DESC LIMIT 1""", (payload, lead_id, ENRICHER))
    row = cur.fetchone()
    if row is None or not row[0]:
        cur.execute("INSERT INTO signals (subject_lead_id, enricher_name, enricher_version, payload) VALUES (%s, %s, %s, %s::jsonb)",
                    (lead_id, ENRICHER, VERSION, payload))
        if cur.rowcount != 1:
            raise RuntimeError(f"signal insert for lead {lead_id}: expected 1 row, got {cur.rowcount}")
        stats["signals_new"] += 1
    # 2. leads: fill-only, id-keyed; the UPDATE repeats the emptiness test so it can only fill
    cols = ("current_title", "headline", "bio", "current_company", "current_company_url", "city", "country")
    cur.execute(f"SELECT {', '.join(cols)} FROM leads WHERE id = %s FOR UPDATE", (lead_id,))
    cur_row = dict(zip(cols, cur.fetchone()))
    wanted = {"current_title": rec.get("title"), "headline": rec.get("headline"), "bio": rec.get("summary"),
              "current_company": company.get("name"), "current_company_url": company_url(company.get("linkedin_url")),
              "city": rec.get("city"), "country": country_code(rec.get("country"))}
    fills = _fills(cur_row, {k: (v.strip() if isinstance(v, str) else v) for k, v in wanted.items()})
    if fills:
        sets = ", ".join(f"{c} = %s" for c in fills)
        guards = " AND ".join(f"COALESCE(NULLIF(btrim({c}), ''), '') = ''" for c in fills)
        cur.execute(f"UPDATE leads SET {sets}, updated_at = now() WHERE id = %s AND {guards}", (*fills.values(), lead_id))
        if cur.rowcount != 1:
            raise RuntimeError(f"lead {lead_id}: expected 1 fill-only row, got {cur.rowcount}")
        stats["leads_written"] += 1
        for c in fills:
            stats["filled_" + c] += 1
    # 3. employer through the existing helper (fill-only, matched on the LinkedIn slug)
    curl = company_url(company.get("linkedin_url"))
    if curl and company.get("name"):
        slug = curl.rsplit("/", 1)[-1]
        cur.execute("SELECT 1 FROM companies WHERE linkedin_slug = %s", (slug,))
        existed = cur.fetchone() is not None
        emp = company.get("employee_count")
        cid = upsert_company_from_qualification(cur, {
            "current_company": company.get("name"), "company_linkedin_url": curl, "company_linkedin_slug": slug,
            "company_industry": company.get("industry"), "company_website": company.get("website_url"),
            "employee_count": emp if isinstance(emp, int) else None, "employee_range": company.get("employee_range")})
        if not cid:
            raise RuntimeError(f"company {slug}: helper wrote nothing")
        stats["companies_touched" if existed else "companies_new"] += 1
    elif company.get("name"):
        stats["company_without_linkedin_page"] += 1
    # 4. business email: additive identity, only through lead_identity_claim
    email = (rec.get("business_email") or "").strip().lower()
    if email:
        cur.execute("SELECT lead_id FROM lead_identities WHERE kind = 'email' AND value = %s", (email,))
        owner = cur.fetchone()
        if owner is not None and owner[0] != lead_id:
            stats["email_held_by_another_lead"] += 1      # left with its owner: no flag, no merge
        else:
            cur.execute("SELECT lead_identity_claim(%s, 'email', %s, %s, false, NULL)", (lead_id, email, ASSERTED_BY))
            out = cur.fetchone()[0]
            stats["email_attached" if out == "inserted" else "email_already_on_lead"] += 1
    else:
        stats["no_business_email"] += 1


def new_stats() -> dict:
    s = {k: 0 for k in ("applied", "signals_new", "leads_written", "companies_new", "companies_touched",
                        "company_without_linkedin_page", "email_attached", "email_already_on_lead",
                        "email_held_by_another_lead", "no_business_email", "not_found", "rejected_url",
                        "skipped_merged_or_missing")}
    for c in ("current_title", "headline", "bio", "current_company", "current_company_url", "city", "country"):
        s["filled_" + c] = 0
    return s


def apply_leads(conn, leads: list[dict], include_experience: bool, stats: dict) -> None:
    """Apply the cached lookup of each lead (found profiles are written, cached misses are counted). One commit per call."""
    cur = conn.cursor()
    for l in leads:
        resp = moltsets.cached_lookup(conn, l["url"], include_experience)
        if resp is None:
            stats["skipped_merged_or_missing"] += 1
            continue
        if resp.get("status") != "ok" or not resp.get("results"):
            stats["not_found" if resp.get("status") == "not_found" else "rejected_url"] += 1
            continue
        apply_profile(cur, l["lead_id"], resp["results"], stats)
        stats["applied"] += 1
    conn.commit()


# --------------------------------------------------------------------------------------------- run

def resolve_targets(cur, a) -> tuple[list[dict], dict]:
    info = {}
    if a.leads_file:
        leads, bad = read_leads_file(cur, a.leads_file)
        info["unresolved_lines"] = bad
        return leads, info
    import moltsets_queue                                  # noqa: E402  (lazy: the queue imports this module)
    return moltsets_queue.tier_leads(cur, a.tier), info


def run(conn, a, log=print, leads: list[dict] | None = None) -> dict:
    """Plan or execute. `leads` (already in queue order) replaces --tier / --leads-file when a caller has them."""
    cur = conn.cursor()
    info = {}
    if leads is None:
        leads, info = resolve_targets(cur, a)
    cls = classify(conn, leads, a.include_experience)
    conn.commit()
    acct = moltsets.account(conn)
    usable = acct.usable_tokens()
    cap = a.max_records if a.max_records is not None else usable
    would = len(cls["todo"]) if cap is None else min(len(cls["todo"]), cap)
    out = {"targets": len(leads), "already_enriched": len(cls["done"]), "looked_up_not_found": len(cls["missed"]),
           "cached_to_apply": len(cls["cached"]),
           "to_fetch": len(cls["todo"]), "no_vanity_url": len(cls["no_url"]), **info,
           "plan": acct.plan, "token_balance": acct.token_balance,
           "tokens_that_would_be_used_at_most": would, "cap_records": cap}
    log(json.dumps(out))
    if not a.execute:
        return out
    stats = new_stats()
    apply_leads(conn, cls["cached"], a.include_experience, stats)
    log(f"  applied {len(cls['cached'])} cached lookups at 0 tokens")
    by_url: dict[str, list] = {}
    for l in cls["todo"]:
        by_url.setdefault(l["url"], []).append(l)                # two live leads can share one URL: both get the profile

    def on_batch(res):
        apply_leads(conn, [l for u in res["found"] for l in by_url[u]], a.include_experience, stats)
        stats["not_found"] += len(res["not_found"])
        stats["rejected_url"] += len(res["rejected"])
        log(f"  batch: found {len(res['found'])}, not found {len(res['not_found'])}, rejected URL {len(res['rejected'])}, "
            f"deferred {len(res['deferred'])}, "
            f"tokens used {res['tokens_used']}, balance {res['tokens_remaining']}")

    fetch = moltsets.enrich_linkedin(conn, [l["url"] for l in cls["todo"]], a.include_experience,
                                     max_charged=cap, log=log, on_batch=on_batch)
    acct = moltsets.account(conn)
    out.update(fetch=fetch, apply=stats, balance_after=acct.token_balance, plan_after=acct.plan)
    log(json.dumps({"fetch": fetch, "apply": stats, "balance_after": acct.token_balance}))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--client", required=True)
    ap.add_argument("--tier", type=int, action="append", choices=range(1, 6), help="queue tier 1-5 (repeatable)")
    ap.add_argument("--leads-file")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="the default")
    mode.add_argument("--execute", action="store_true")
    ap.add_argument("--max-records", type=int, help="cap on records charged this run (default: balance minus reserve)")
    ap.add_argument("--include-experience", action="store_true")
    a = ap.parse_args(argv)
    if bool(a.tier) == bool(a.leads_file):
        ap.error("give --tier N (repeatable) or --leads-file, not both and not neither")
    conn = connect(a.client)
    run(conn, a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
