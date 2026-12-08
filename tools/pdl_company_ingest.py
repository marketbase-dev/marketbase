#!/usr/bin/env python3
"""Load a People Data Labs company dataset file into pdl_companies, then link MarketBase companies to it.

  pdl_company_ingest.py --client "Northwind" --file companies.jsonl.gz --version 2026-12 [--dry-run] [--limit N] [--matching-only]

Input: JSONL or CSV, optionally gzipped, any extension. PDL's flat and nested layouts are both read (name, website,
linkedin_url, id, employee_count, size, industry, founded, type, and country/region/locality either flat or under
`location`). The file is only read, never copied; nothing is written to disk. Rows are upserted by pdl_id in batches of
5,000, so a killed run resumes by being run again (idempotent). Linking sets companies.pdl_id only where exactly one PDL
row matches a company's LinkedIn slug, else exactly one matches its website domain; ambiguous matches stay null.
--matching-only keeps only rows whose LinkedIn slug or website domain matches a company already in the database (domains shared
by more than 3 of its companies are ignored), because the free dataset is about 36M rows. Tested on the free dataset of 2026-08-31:
176k rows kept, 92% of 23.8k companies linked. Prints counts for every step (loaded, linked by slug, linked by domain, ambiguous, unmatched).
"""
import argparse, csv, gzip, io, json, re, sys
sys.path.insert(0, __import__("os").path.dirname(__file__)); sys.path.insert(0, __import__("os").path.dirname(__file__) + "/..")
from marketbase.lib import connect

BATCH = 5000
COLS = ("pdl_id", "name", "website", "domain", "linkedin_url", "linkedin_slug", "employee_count", "size_bucket", "industry",
        "country", "region", "locality", "founded", "company_type", "dataset_version")


def host(u):
    if not u: return None
    h = re.sub(r"^https?://", "", u.strip().lower()).split("/")[0].split("?")[0]
    return re.sub(r"^www\.", "", h) or None


def slug(u):
    m = re.search(r"linkedin\.com/company/([^/?#]+)", u or "", re.I)
    return m.group(1).lower() if m else None


def num(x):
    try: return int(float(x))
    except (TypeError, ValueError): return None


def rows(path):
    op = gzip.open if path.endswith(".gz") else open
    with op(path, "rt", encoding="utf-8", newline="") as f:
        head = f.read(1); f.seek(0)
        it = (json.loads(l) for l in f if l.strip()) if head in "{[" else csv.DictReader(f)
        for r in it:
            yield r


def norm(r, ver):
    loc = r.get("location") if isinstance(r.get("location"), dict) else {}
    w = r.get("website") or r.get("domain")
    li = r.get("linkedin_url") or r.get("linkedin")
    pid = r.get("id") or r.get("pdl_id")
    if not pid: return None
    g = lambda k: (r.get(k) or loc.get(k) or None)
    return (str(pid), r.get("name"), w, host(w), li, slug(li), num(r.get("employee_count") or r.get("employees")), r.get("size"),
            r.get("industry"), g("country"), g("region"), g("locality"), num(r.get("founded")), r.get("type"), ver)


def main():
    a = argparse.ArgumentParser(); a.add_argument("--client", required=True); a.add_argument("--file", required=True)
    a.add_argument("--version", required=True); a.add_argument("--dry-run", action="store_true"); a.add_argument("--limit", type=int)
    a.add_argument("--matching-only", action="store_true", help="load only rows whose LinkedIn slug or website domain matches a company already in this database (the full free dataset is ~36M rows, ~5.6 GB as CSV)")
    a = a.parse_args()
    c = connect(a.client); cur = c.cursor(); n = bad = skipped = 0; batch = []
    keep_slug = keep_dom = None
    if a.matching_only:
        cur.execute("select lower(linkedin_slug), lower(regexp_replace(split_part(regexp_replace(website,'^https?://',''),'/',1),'^www\\.','')) from companies")
        have = cur.fetchall(); keep_slug = {x[0] for x in have if x[0]}
        # a domain several of our companies share (instagram.com, linktr.ee, a parent's site) identifies none of them:
        # skip it, or the load would pull in hundreds of thousands of unrelated rows
        from collections import Counter
        n_dom = Counter(x[1] for x in have if x[1]); keep_dom = {d for d, k in n_dom.items() if k <= 3}
    sql = (f"insert into pdl_companies ({','.join(COLS)}) values ({','.join(['%s'] * len(COLS))}) on conflict (pdl_id) do update set "
           + ",".join(f"{k}=excluded.{k}" for k in COLS[1:]) + ", loaded_at=now()")
    for r in rows(a.file):
        t = norm(r, a.version)
        if t is None: bad += 1; continue
        if keep_slug is not None and t[5] not in keep_slug and t[3] not in keep_dom: skipped += 1; continue
        batch.append(t); n += 1
        if len(batch) >= BATCH:
            if not a.dry_run: cur.executemany(sql, batch); c.commit()
            batch = []
        if a.limit and n >= a.limit: break
    if batch and not a.dry_run: cur.executemany(sql, batch); c.commit()
    print(f"kept {n} rows ({bad} without an id, {skipped} not matching a company here){' [dry run: nothing written]' if a.dry_run else ''}")
    if a.dry_run: return
    # unique-match linking, by slug first, then by domain; each statement reports its rowcount
    cur.execute("""with m as (select c.id cid, min(p.pdl_id) pid from companies c join pdl_companies p on p.linkedin_slug = lower(c.linkedin_slug)
                   where c.pdl_id is null and c.linkedin_slug is not null group by c.id having count(*) = 1)
                   update companies c set pdl_id = m.pid from m where c.id = m.cid""")
    by_slug = cur.rowcount
    cur.execute("""with m as (select c.id cid, min(p.pdl_id) pid from companies c
                   join pdl_companies p on p.domain = regexp_replace(lower(split_part(regexp_replace(c.website,'^https?://',''),'/',1)),'^www\\.','')
                   where c.pdl_id is null and c.website is not null group by c.id having count(*) = 1)
                   update companies c set pdl_id = m.pid from m where c.id = m.cid""")
    by_dom = cur.rowcount; c.commit()
    cur.execute("select count(*) filter (where pdl_id is not null), count(*) from companies"); linked, total = cur.fetchone()
    print(f"linked by LinkedIn slug {by_slug}, by domain {by_dom}; {linked} of {total} companies now linked, {total - linked} unmatched or ambiguous")


if __name__ == "__main__":
    main()
