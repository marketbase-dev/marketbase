#!/usr/bin/env python3
"""estimate-relationship-strength

Estimated relationship strength (ERS, version 0.1-draft): a 0-100 estimate of how well a HELPER knows each person in
the helper's network. Reads stored data only: the helper's cached post activity and the reactors and commenters of
their posts (enrichment_calls, api 'up2data'), and the people's stored employment and education (signals).
It spends nothing and calls no API. Weights are Claude's defaults, not the operator's; change them only by bumping
VERSION.

  interaction (cap 100 with the rest)
    reactions to the helper's posts   1 post 8, 2 posts 12, 3-5 posts 16, 6+ posts 20
    comments on the helper's posts    1 comment 15, 2+ comments 25 (each comment and each reply in a thread is one)
    the helper's own engagement with them: commented on their posts 20, else reposted them 15, else reacted 10
  shared context (cap 35 for employers, then school and batch on top)
    same employer at the same time    8 + months//4 per employer (max 25); a huge employer 0 unless the same city (0.3)
    same school, years within 24 months  6;   same YC batch  15;   headline names the helper's companies  +15
  0.2 changes (from the helper's own answers, 2026-12-06; nine labels, so a structural fix and an override, not a refit)
    an employer the helper founded or runs counts 1.5x (the person worked for them)
    shared context that is only institutional (large employer, army, school) and has no interaction is capped at 8
    --labels FILE: the helper's own known / dormant / weak per person overrides the estimate (known >= 40,
    dormant >= 25, weak <= 5)
  0.3 change (2026-12-14, the user: "IDF at the same time should not count as knowing each other ... downscore every huge
  organization - unless specifically at the same city")
    a huge employer (more than 10,000 employees on its LinkedIn page in MarketBase `companies`, or a name in BIG)
    scores 0 unless both positions there name the same city, and then it counts in full. It stays in `why`, marked
    "not counted". Every shared employer is also returned in `orgs` ({name, url, months, counted}), its LinkedIn page
    from either person's position, else the one MarketBase company of that exact name.
  0.3.1 (2026-12-14) an `up2data_profile` position takes its city from its own `location.city`; before, only
    `blitz_person` positions had a city, so the same-city exception never fired for that work history. Weights unchanged.

Dry run by default: prints the ranked table. `--write` records one assertion per person at or above --min-score:
namespace `network`, key `relationship_strength:<helper lead id>`, value = the score, notes = version, components and
evidence. A prior active row for the same key is soft-removed (never deleted). Every write is id-keyed and its rowcount
is asserted.

Usage:
  python3 estimate_relationship_strength.py --client "Impact 11" --helper https://www.linkedin.com/in/someone
  python3 estimate_relationship_strength.py --client "Impact 11" --helper <url> --min-score 25 --write
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

VERSION = "0.3.1-draft"
TOOL = f"estimate_relationship_strength@{VERSION}"
KEY_PREFIX = "relationship_strength:"
NOW = 2026 * 12 + 12          # open-ended positions end "now"; only used for month arithmetic
# Employers so large that a shared one says little; the defaults are global, anything region- or client-specific
# comes in through --large-employers. OWN_COMPANIES matches nothing until --helper-companies names the helper's own.
BIG_TERMS = ("microsoft|google|amazon|ibm|oracle|intel|cisco|meta|facebook|apple|salesforce|sap|"
             "armed forces|defense forces|ministry|university|college")


def big_regex(extra: str = "") -> re.Pattern:
    """Whole words only, so a company whose name merely contains a term (Sapling, Metalworks) is not huge.
    extra: more terms, '|'-separated (--large-employers)."""
    return re.compile(r"\b(" + BIG_TERMS + ("|" + extra if extra else "") + r")\b", re.I)


BIG = big_regex()
OWN_COMPANIES = re.compile(r"(?!)")
HUGE = 10_000                 # employees on the LinkedIn page; more than this is a huge organization
SIZES: dict[str, int] = {}    # lowercased LinkedIn company URL -> employee count (load_orgs)
NAME_URL: dict[str, str] = {} # lowercased company name -> its one LinkedIn URL in MarketBase (load_orgs)


# ── pure helpers (tested without a database) ───────────────────────────────────
def slug(u):
    m = re.search(r"linkedin\.com/in/([^/?#]+)", u or "")
    return m.group(1).lower() if m else None


def toks(*vals) -> set[str]:
    """Every identifier a person can be matched by: vanity slug, member URN, URN-form slug."""
    out = set()
    for v in vals:
        if not v:
            continue
        v = str(v)
        out.add((slug(v) or v).lower().replace("urn:li:member:", "").replace("urn:li:fsd_profile:", ""))
    return out


def ym(s):
    if not s:
        return None
    m = re.match(r"(\d{4})(?:-(\d{2}))?", str(s))
    return int(m.group(1)) * 12 + (int(m.group(2)) if m.group(2) else 6) if m else None


def norm(n):
    n = re.sub(r"[^a-z0-9 ]", " ", (n or "").lower())
    n = re.sub(r"\b(inc|ltd|llc|corp|the|ai|labs|technologies|technology|israel|il|global|group|co)\b", " ", n)
    return " ".join(n.split())


def jobs(p: dict, kind: str):
    """(normalised name, start, end, name, LinkedIn company URL, city) per position."""
    if kind == "up2data_profile":
        # This payload's position carries its own place: location {raw, city, region, country} (0.3.1; it was read as
        # None, so the huge-employer same-city exception never fired for work history of this kind).
        return [(norm(e.get("company")), ym(e.get("started_at")), ym(e.get("ended_at")) or NOW, e.get("company"),
                 e.get("company_linkedin_url") or e.get("company_url"), (e.get("location") or {}).get("city"))
                for e in p.get("positions") or []]
    return [(norm(e.get("company_name")), ym(e.get("job_start_date")), ym(e.get("job_end_date")) or NOW,
             e.get("company_name"), e.get("company_linkedin_url"), (e.get("job_location") or {}).get("city"))
            for e in p.get("experiences") or []]


def _key(u):
    return (u or "").lower().split("?")[0].rstrip("/")


def org_url(name, *urls):
    return next((u for u in urls if u), None) or NAME_URL.get((name or "").lower())


def is_huge(name, *urls):
    """A name in BIG, or more than HUGE employees on any of the employer's LinkedIn pages (either person's URL, or the
    one MarketBase company of that name: the two positions may name the same page by slug and by numeric id)."""
    urls = urls + (NAME_URL.get((name or "").lower()),)
    return bool(BIG.search(name or "")) or any((SIZES.get(_key(u)) or 0) > HUGE for u in urls if u)


def schools(p: dict, kind: str):
    if kind == "up2data_profile":
        return [(norm(e.get("school")), ym(e.get("started_at")), ym(e.get("ended_at")), e.get("degree") or "")
                for e in p.get("education") or []]
    return [(norm(e.get("school_name")), ym(e.get("start_date")), ym(e.get("end_date")), e.get("degree") or "")
            for e in p.get("education") or []]


def interaction(c: collections.Counter) -> tuple[int, list[str]]:
    pts, why = 0, []
    r, cm = c["reacted_to_helper"], c["commented_on_helper"]
    if r:
        pts += 8 if r == 1 else 12 if r == 2 else 16 if r <= 5 else 20
        why.append(f"reacted to {r} of the helper's posts")
    if cm:
        pts += 15 if cm == 1 else 25
        why.append(f"left {cm} comment{'' if cm == 1 else 's'} on the helper's posts")   # comments and replies, one by one
    if c["helper_commented_on"]:
        pts += 20
        why.append(f"the helper commented on their posts ({c['helper_commented_on']})")
    elif c["helper_reposted"]:
        pts += 15
        why.append("the helper reposted them")
    elif c["helper_reacted_to"]:
        pts += 10
        why.append(f"the helper reacted to their posts ({c['helper_reacted_to']})")
    return pts, why


def shared_context(hx, he, cx, ce) -> tuple[int, list[str], list[dict]]:
    pts, why, seen, orgs = 0, [], set(), []
    institutional = True              # stays True while no counted employer is an ordinary one and no school is a YC batch
    for cn, cs, cend, craw, *cr in cx:
        for hn, hs, hend, hraw, *hr in hx:
            if cn and hn and (cn == hn or (len(cn) > 3 and (cn in hn or hn in cn))) and cs and hs \
                    and (cn, hn) not in seen:
                ov = min(cend, hend) - max(cs, hs)
                if ov >= 6:
                    seen.add((cn, hn))
                    p, tag = min(25, 8 + ov // 4), ""
                    url = org_url(craw, *(cr[:1] + hr[:1]))
                    cc, hc = (cr[1:2] or [None])[0], (hr[1:2] or [None])[0]
                    same_city = bool(cc and hc and cc.strip().lower() == hc.strip().lower())
                    if is_huge(craw, *(cr[:1] + hr[:1])):
                        if same_city:
                            institutional, tag = False, ", same city"
                        else:
                            p, tag = 0, " (large organization, not counted)"
                    else:
                        institutional = False
                        if OWN_COMPANIES.search(craw or ""):
                            p = min(35, p * 3 // 2)
                    pts += p
                    why.append(f"{craw} {ov} months together{tag}")
                    orgs.append({"name": craw, "url": url, "months": ov, "counted": p > 0})
    sch = 0
    for sn, ss, se, deg in ce:
        for hn, hs, hse, hdeg in he:
            if sn and sn == hn:
                if "combinator" in sn:
                    if deg and deg == hdeg:
                        institutional = False
                        sch = max(sch, 15)
                        why.append(deg)
                elif ss and hs and se and hse and abs(se - hse) <= 24 and sch < 6:
                    sch = 6
                    why.append("same school, same years")
    total = min(pts, 35) + sch
    if institutional and total:
        total = min(total, 8)         # a shared army unit or school alone does not make two people close
    return total, why, orgs


def score(c: collections.Counter, hx, he, cx, ce, headline: str | None) -> dict:
    ip, iw = interaction(c)
    sp, sw, orgs = shared_context(hx, he, cx, ce)
    if OWN_COMPANIES.search(headline or ""):
        sp = min(35, sp + 15)
        sw.append("headline names the helper's companies")
    return {"ers": min(100, ip + sp), "interaction": ip, "shared": sp, "why": iw + sw, "orgs": orgs}


def apply_label(r: dict, label: str | None) -> dict:
    """The helper's own answer outranks the estimate: known >= 40, dormant (knew them, not in touch) >= 25,
    weak <= 5. The estimate stays in `ers_estimated`."""
    if not label:
        return r
    r = dict(r, ers_estimated=r["ers"])
    if label == "known":
        r["ers"], r["why"] = max(r["ers"], 40), r["why"] + ["helper confirmed they know them"]
    elif label == "dormant":
        r["ers"], r["why"] = max(r["ers"], 25), r["why"] + ["helper knows them, not in touch"]
    elif label == "weak":
        r["ers"], r["why"] = min(r["ers"], 5), r["why"] + ["helper says they do not know them well"]
    return r


def engagement_counts(activity: dict, reactions_by_post: dict, comments_by_post: dict) -> dict[str, collections.Counter]:
    """Per identifier, how the person and the helper engaged with each other's posts."""
    cnt: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)

    def ident(a):
        return toks((a or {}).get("url"), (a or {}).get("urn"), (a or {}).get("linkedin_id"))
    for post_urn, items in reactions_by_post.items():
        for r in items:
            for t in ident(r.get("reactor")):
                cnt[t]["reacted_to_helper"] += 1
    for post_urn, items in comments_by_post.items():
        for cm in items:
            for t in ident(cm.get("commenter")):
                cnt[t]["commented_on_helper"] += 1
            for rp in cm.get("replies") or []:
                for t in ident(rp.get("commenter")):
                    cnt[t]["commented_on_helper"] += 1
    for it in (activity.get("comments") or {}).get("items", []):
        for t in toks(((it.get("target_post") or {}).get("author") or {}).get("url")):
            cnt[t]["helper_commented_on"] += 1
    for it in (activity.get("reactions") or {}).get("items", []):
        for t in toks(((it.get("target_post") or {}).get("author") or {}).get("url")):
            cnt[t]["helper_reacted_to"] += 1
    for it in (activity.get("reposts") or {}).get("items", []):
        for t in toks((it.get("author") or {}).get("url")):
            cnt[t]["helper_reposted"] += 1
    return cnt


def counts_for(keys: set[str], cnt) -> collections.Counter:
    out: collections.Counter = collections.Counter()
    for k in keys:
        for f, v in cnt.get(k, {}).items():
            out[f] = max(out[f], v)
    return out


# ── database side ──────────────────────────────────────────────────────────────
def load_orgs(cur, hx) -> None:
    """Fill SIZES and NAME_URL for the helper's employers from MarketBase `companies` (reads only). Only the
    helper's employers can be shared, so only they are looked up."""
    urls = sorted({_key(j[4]) for j in hx if len(j) > 4 and j[4]})
    names = sorted({(j[3] or "").lower() for j in hx if j[3]})
    cur.execute("""SELECT lower(rtrim(linkedin_url, '/')), lower(name), linkedin_url, employee_count FROM companies
                    WHERE lower(rtrim(linkedin_url, '/')) = ANY(%s) OR lower(name) = ANY(%s)""", (urls, names))
    by_name = collections.defaultdict(set)
    for lu, ln, u, n in cur.fetchall():
        if lu in urls and n:
            SIZES[lu] = max(SIZES.get(lu, 0), n)
        if ln in names and u:
            by_name[ln].add((u, n))
    for ln, v in by_name.items():
        if len(v) == 1:
            (u, n), = v
            NAME_URL[ln] = u
            if n:
                SIZES.setdefault(_key(u), n)



def _signal(sigs: dict) -> tuple[str, dict] | tuple[None, None]:
    for kind in ("up2data_profile", "blitz_person"):
        if kind in sigs:
            return kind, sigs[kind]
    return None, None


def load(cur, helper_url: str):
    from lib import lead_id_for_linkedin_url
    hid = lead_id_for_linkedin_url(cur, helper_url)
    if not hid:
        raise SystemExit(f"no lead for {helper_url}")
    cur.execute("SELECT name FROM leads WHERE id = %s", (hid,))
    hname = cur.fetchone()[0]
    cur.execute("""SELECT id, response FROM enrichment_calls WHERE api = 'up2data' AND endpoint = '/v1/profiles/activity'
                      AND success AND params->>'url' = %s ORDER BY fetched_at DESC LIMIT 1""", (helper_url,))
    row = cur.fetchone()
    if not row:
        raise SystemExit("no cached up2data activity for the helper: fetch /v1/profiles/activity first (kind all)")
    call_id, activity = row[0], row[1]["data"]
    urns = [p["urn"] for p in (activity.get("posts") or {}).get("items", []) if p.get("urn")]
    by = {"reactions": {}, "comments": {}}
    for kind in by:
        cur.execute(f"""SELECT DISTINCT ON (params->>'urn') params->>'urn', response FROM enrichment_calls
                          WHERE api = 'up2data' AND endpoint = '/v1/posts/engagement/{kind}' AND success
                            AND params->>'urn' = ANY(%s) ORDER BY params->>'urn', fetched_at DESC""", (urns,))
        for urn, resp in cur.fetchall():
            by[kind][urn] = (resp.get("data") or {}).get(kind) or []
    cur.execute("""SELECT DISTINCT l.id, l.name, l.headline, l.current_title, l.current_company, l.linkedin_url,
                          l.member_urn, l.public_id
                     FROM leads l JOIN lead_sources ls ON ls.lead_id = l.id
                    WHERE ls.source_label LIKE %s AND l.merged_into IS NULL AND l.id <> %s""",
                (f"%connections of {hname}%", hid))
    cands = cur.fetchall()
    ids = [r[0] for r in cands]
    idt = collections.defaultdict(set)
    cur.execute("""SELECT lead_id, value FROM lead_identities WHERE lead_id = ANY(%s)
                      AND kind IN ('linkedin_urn', 'linkedin_urn_search', 'linkedin_url')""", (ids,))
    for lid, v in cur.fetchall():
        idt[lid] |= toks(v)
    sig = collections.defaultdict(dict)
    cur.execute("""SELECT subject_lead_id, enricher_name, payload FROM signals
                    WHERE subject_lead_id = ANY(%s) AND enricher_name IN ('blitz_person', 'up2data_profile', 'getleads_person')
                    ORDER BY enriched_at""", (ids + [hid],))
    for lid, en, p in cur.fetchall():
        sig[lid][en] = p
    return hid, hname, call_id, activity, by, cands, idt, sig


def compute(cur, helper_url: str, labels: dict | None = None):
    hid, hname, call_id, activity, by, cands, idt, sig = load(cur, helper_url)
    cnt = engagement_counts(activity, by["reactions"], by["comments"])
    hkind, hp = _signal(sig[hid])
    hx, he = (jobs(hp, hkind), schools(hp, hkind)) if hp else ([], [])
    load_orgs(cur, hx)
    try:
        from sales_nav_network_search import buyer_role
    except ImportError:
        print("warning: sales_nav_network_search is not importable; every buyer role is unknown, so the seniority "
              "part of the light company fit is left out", file=sys.stderr)
        buyer_role = lambda t: None            # noqa: E731
    from company_fit_light import light
    rows = []
    for lid, name, hl, title, co, url, mu, pid in cands:
        keys = toks(url, mu, pid) | idt[lid]
        ckind, cp = _signal(sig[lid])
        cx, ce = (jobs(cp, ckind), schools(cp, ckind)) if cp else ([], [])
        s = apply_label(score(counts_for(keys, cnt), hx, he, cx, ce, hl), (labels or {}).get(slug(url) or ""))
        gl = sig[lid].get("getleads_person")
        buyer = buyer_role(title or (gl or {}).get("current_title") or hl)
        fit, _, _ = light(gl, buyer, title)
        rows.append({"lead_id": lid, "name": name, "title": title, "company": co, "buyer": buyer,
                     "light_fit": fit, **s})
    return hid, hname, call_id, rows


def render(rows, min_score: int, top: int) -> None:
    shown = sorted((r for r in rows if r["ers"] >= min_score), key=lambda r: -r["ers"])[:top]
    print(f"{len(rows)} people, {sum(1 for r in rows if r['ers'] >= min_score)} at ERS >= {min_score}, "
          f"{sum(1 for r in rows if r['interaction'] > 0)} with any interaction (ERS {VERSION})")
    print(f"{'ERS':>4} {'fit':>4}  {'person':<28} {'title':<34} evidence")
    for r in shown:
        print(f"{r['ers']:>4} {str(r['light_fit'] if r['light_fit'] is not None else '-'):>4}  {r['name'][:27]:<28} "
              f"{(r['title'] or '')[:33]:<34} {'; '.join(r['why'])[:90]}")


def write(cur, hid, call_id, rows, min_score: int) -> int:
    key = KEY_PREFIX + str(hid)
    n = 0
    for r in rows:
        if r["ers"] < min_score:
            # a person who fell below the threshold must not keep an older, higher score
            cur.execute("""SELECT id FROM assertions WHERE subject_lead_id = %s AND namespace = 'network'
                              AND key = %s AND removed_at IS NULL""", (r["lead_id"], key))
            for (aid,) in cur.fetchall():
                cur.execute("""UPDATE assertions SET removed_at = now(), removed_by = %s,
                                  removed_reason = 'superseded: now below the minimum score'
                                WHERE id = %s AND removed_at IS NULL""", (TOOL, aid))
                if cur.rowcount != 1:
                    raise RuntimeError(f"superseding {aid}: expected 1 row, got {cur.rowcount}")
            continue
        value = str(r["ers"])
        notes = (f"ERS {VERSION}: interaction {r['interaction']} + shared context {r['shared']}; "
                 + "; ".join(r["why"]))
        cur.execute("""SELECT id, value, notes FROM assertions WHERE subject_lead_id = %s AND namespace = 'network'
                          AND key = %s AND removed_at IS NULL""", (r["lead_id"], key))
        active = cur.fetchall()
        if len(active) == 1 and active[0][1] == value and active[0][2] == notes:
            continue
        for aid, _, _ in active:
            cur.execute("""UPDATE assertions SET removed_at = now(), removed_by = %s, removed_reason = 'superseded'
                            WHERE id = %s AND removed_at IS NULL""", (TOOL, aid))
            if cur.rowcount != 1:
                raise RuntimeError(f"superseding {aid}: expected 1 row, got {cur.rowcount}")
        cur.execute("""INSERT INTO assertions (subject_lead_id, namespace, key, value, notes, kind, asserted_by,
                                               evidence_enrichment_call_id)
                       VALUES (%s, 'network', %s, %s, %s, 'observation', %s, %s)""",
                    (r["lead_id"], key, value, notes, TOOL, call_id))
        if cur.rowcount != 1:
            raise RuntimeError(f"inserting for lead {r['lead_id']}: expected 1 row, got {cur.rowcount}")
        n += 1
    return n


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from lib import connect
    ap = argparse.ArgumentParser(description="Estimated relationship strength of a helper with each person in their network.")
    ap.add_argument("--client", required=True)
    ap.add_argument("--helper", required=True, help="the helper's LinkedIn URL, exactly as the cached activity call used it")
    ap.add_argument("--helper-companies", default="", help="regex of the helper's own companies, e.g. 'acme|globex'")
    ap.add_argument("--large-employers", default="", help="extra regex of employers too large to count as shared context")
    ap.add_argument("--labels", default="", help="JSON file {linkedin url or slug: known|dormant|weak} from the helper")
    ap.add_argument("--min-score", type=int, default=25)
    ap.add_argument("--top", type=int, default=40)
    ap.add_argument("--write", action="store_true", help="record assertions (default: dry run, table only)")
    a = ap.parse_args()
    global BIG, OWN_COMPANIES
    if a.helper_companies:
        OWN_COMPANIES = re.compile(a.helper_companies, re.I)
    if a.large_employers:
        BIG = big_regex(a.large_employers)
    conn = connect(a.client)
    cur = conn.cursor()
    labels = {(slug(k) or k.lower()): v for k, v in json.load(open(a.labels)).items()} if a.labels else None
    hid, hname, call_id, rows = compute(cur, a.helper, labels)
    print(f"helper: {hname} ({hid})")
    render(rows, a.min_score, a.top)
    if a.write:
        n = write(cur, hid, call_id, rows, a.min_score)
        conn.commit()
        print(f"wrote {n} assertions network/{KEY_PREFIX}{hid}")
    else:
        conn.rollback()
        print("dry run: nothing written (pass --write)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
