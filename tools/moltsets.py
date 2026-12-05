#!/usr/bin/env python3
"""MoltSets client for a MarketBase instance: account, LinkedIn enrichment, people search.

MoltSets (https://developer.moltsets.com) is a B2B contact-data API. This module is the one door to
it: every response is stored in the instance's `enrichment_calls` (api `moltsets`) before anything
reads it, and the cache is checked first, so nothing is requested twice and nothing is paid for twice.
It never writes fetched data to a file.

    account(conn)                          live balance and fair-use windows (free; each call is logged)
    enrich_linkedin(conn, urls, ...)       /reverse_linkedin_lookup in batches of up to 100, cache first
    search_people(conn, **filters)         /search_people, cached

How a lookup is cached. One `enrichment_calls` row per profile URL, params `{"linkedin_url": url}`
(plus `"include_experience": "True"` when job history was asked for), response
`{"status": "ok" | "not_found", "results": <the profile, or {}>, "metadata": {...}}`. A miss is a
successful lookup: it is cached as one, so the same URL is not requested again inside the endpoint's
`enrichment_source_policy` window (schema 108). A batch's responses are written in ONE transaction,
before any caller reads them. Calls that fail (HTTP error, a profile the API dropped for a fair-use
limit or a token shortfall) are not cached, so the next run asks again.

Limits are never hard-coded. The plan, the token balance and every fair-use window come from
`/get_account` at run time, so a plan change (free, 1,000 records per 5 hours, unlimited ...) needs no
edit here. Before each batch the client reads them, sizes the batch so a found record can never take
the balance below the reserve (5 tokens), and when a fair-use window is used up it waits for the time
the API names instead of failing.

    python3 moltsets.py account --client "<instance>"
    python3 moltsets.py enrich  --client "<instance>" --url <profile url> [--url ...] [--include-experience] [--json]
    python3 moltsets.py search  --client "<instance>" --title "VP Sales" --company-domain acme.example [--limit 10] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api_cache  # noqa: E402

API = "moltsets"
BASE = "https://api.moltsets.com/api/v1/tools"
EP_ACCOUNT, EP_LOOKUP, EP_SEARCH = "/get_account", "/reverse_linkedin_lookup", "/search_people"
USER_AGENT = "marketbase-moltsets/1.0"          # a missing User-Agent is answered 403
MAX_BATCH = 100                                  # the endpoint's own maximum (openapi: maxItems 100)
RESERVE = 5                                      # tokens a run never spends
RETRY_DELAYS = (1, 2, 5, 15, 30)                 # seconds before each retry of a 429 burst guard or a 5xx
WAIT_MARGIN = 5                                  # seconds added to a window reset before asking again


class MoltsetsError(Exception):
    """An HTTP error answer. `code` is the API's error code, `retry_after` seconds when it named one."""

    def __init__(self, status: int, code: str, message: str = "", retry_after: float | None = None):
        super().__init__(f"HTTP {status} {code}: {message}")
        self.status, self.code, self.message, self.retry_after = status, code, message, retry_after


class FairUseLimit(MoltsetsError):
    """A fair-use window is used up (429 fair_use_limit_exceeded / fair_use_requests_exceeded)."""


class InsufficientTokens(MoltsetsError):
    """402 insufficient_tokens: the balance cannot cover the call."""


# ---------------------------------------------------------------------------------------------- HTTP

def api_key() -> str:
    """The key from $MOLTSETS_API_KEY, else the secret store ($MARKETBASE_SECRETS_DIR). Never printed or logged."""
    key = os.environ.get("MOLTSETS_API_KEY")
    if key:
        return key
    try:
        import lib
        lib._use_secret_tools()                             # $MARKETBASE_SECRETS_DIR or the plugin layout
        from secret_store import secret                     # noqa: E402
        key = secret("MOLTSETS_API_KEY")
    except Exception as exc:                                # noqa: BLE001
        raise SystemExit(f"MOLTSETS_API_KEY is not set and the secret store could not supply it ({type(exc).__name__})")
    if not key:
        raise SystemExit("MOLTSETS_API_KEY is not available")
    return key


def _http(url: str, body: bytes, headers: dict) -> tuple[int, dict, str]:
    """One POST. Returns (status, response headers, body text) for every HTTP status. Tests replace this."""
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, dict(r.getheaders()), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


def _retry_after(headers: dict, data) -> float | None:
    h = {k.lower(): v for k, v in (headers or {}).items()}
    for raw in (h.get("retry-after"), ((data or {}).get("metadata") or {}).get("retry_after") if isinstance(data, dict) else None):
        try:
            if raw is not None:
                return float(raw)
        except (TypeError, ValueError):
            pass
    return None


def post(tool: str, body: dict, *, key: str | None = None, sleep=time.sleep) -> dict:
    """POST one tool call and return the parsed JSON envelope (HTTP 200 only).

    Retries a 429 burst guard (`rate_limited`) and 5xx answers with backoff, and nothing else. A fair-use
    429 raises FairUseLimit carrying the seconds to wait; 402 raises InsufficientTokens; any other
    status raises MoltsetsError. HTTP 200 is returned whatever its `status` field says: a miss is not an error."""
    key = key or api_key()
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": USER_AGENT}
    payload = json.dumps(body).encode()
    attempt = 0
    while True:
        status, resp_headers, text = _http(f"{BASE}/{tool}", payload, headers)
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            data = {"_raw": text[:200]}
        if status == 200:
            return data
        err = (data.get("error") or {}) if isinstance(data, dict) else {}
        code, message = err.get("code") or f"http_{status}", str(err.get("message") or "")[:200]
        wait = _retry_after(resp_headers, data)
        if status == 429 and code in ("fair_use_limit_exceeded", "fair_use_requests_exceeded"):
            raise FairUseLimit(status, code, message, wait)
        if status == 402:
            raise InsufficientTokens(status, code, message, wait)
        if (status == 429 or status in (500, 502, 503, 504)) and attempt < len(RETRY_DELAYS):
            sleep(max(RETRY_DELAYS[attempt], wait or 0) if status == 429 else RETRY_DELAYS[attempt])
            attempt += 1
            continue
        raise MoltsetsError(status, code, message, wait)


# ------------------------------------------------------------------------------------------- account

class Account:
    """What /get_account says now. Nothing here is a constant of this module."""

    def __init__(self, envelope: dict):
        self.raw = envelope
        r = envelope.get("results") or {}
        self.plan = r.get("plan")
        self.unlimited = bool(r.get("unlimited")) or r.get("token_balance") == -1
        self.token_balance = None if self.unlimited else r.get("token_balance")
        self.search_trial = r.get("search_trial") or {}
        self.windows = self._windows((r.get("fair_use") or {}).get("enrich") or {})

    @staticmethod
    def _windows(enrich: dict) -> list[dict]:
        """Every enrichment window the account has: [{name, remaining, limit, used, resets_at}]. The free plan
        reports requests only; a paid plan adds record windows. Read generically so a new window is honoured."""
        out = []
        for kind, per in sorted(enrich.items()):
            for span, w in sorted((per or {}).items()):
                if isinstance(w, dict) and w.get("remaining") is not None:
                    out.append({"name": f"{kind}/{span}", "remaining": w["remaining"], "limit": w.get("limit"),
                                "used": w.get("used"), "resets_at": w.get("resets_at")})
        return out

    def usable_tokens(self, reserve: int = RESERVE) -> int | None:
        """Tokens a run may still spend: balance minus the reserve; None when the plan is unlimited."""
        if self.unlimited or self.token_balance is None:
            return None
        return max(0, int(self.token_balance) - reserve)

    def tightest_window(self) -> dict | None:
        return min(self.windows, key=lambda w: w["remaining"], default=None)

    def summary(self) -> dict:
        return {"plan": self.plan, "unlimited": self.unlimited, "token_balance": self.token_balance,
                "windows": self.windows, "search_trial": self.search_trial,
                "personal_email_available": (self.raw.get("results") or {}).get("personal_email_available")}


def account(conn, *, key: str | None = None, sleep=time.sleep) -> Account:
    """Live account state. Never read from the cache (a balance is only true now), but the answer is logged
    to `enrichment_calls` like every other call, so the balance history is on record."""
    env, _ = api_cache.cached_call(conn, API, EP_ACCOUNT, {}, lambda: post("get_account", {}, key=key, sleep=sleep),
                                   use_cache=False, cost=0)
    return Account(env)


def _parse_ts(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


# ------------------------------------------------------------------------------------ cache plumbing

# A cached success counts only inside its endpoint's enrichment_source_policy window; no row = never expires.
FRESH = """e.fetched_at > now() - make_interval(days => COALESCE(
             (SELECT p.fresh_days FROM enrichment_source_policy p WHERE p.api = e.api AND p.endpoint = e.endpoint),
             36500))"""


def lookup_params(url: str, include_experience: bool = False) -> dict:
    p = {"linkedin_url": url}
    if include_experience:
        p["include_experience"] = True
    return p


def cached_status(conn, urls: list[str], include_experience: bool = False) -> dict[str, str]:
    """{url: 'ok' | 'not_found'} for every URL that already holds a fresh successful lookup (a found profile or a
    cached miss), by its newest row. A lookup made WITH experience also answers one without it."""
    if not urls:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT DISTINCT ON (e.params->>'linkedin_url') e.params->>'linkedin_url', e.response->>'status'
                  FROM enrichment_calls e
                 WHERE e.api = %s AND e.endpoint = %s AND e.success AND {FRESH}
                   AND e.params->>'linkedin_url' = ANY(%s)
                   AND (NOT %s OR e.params->>'include_experience' = 'True')
                 ORDER BY e.params->>'linkedin_url', e.fetched_at DESC""",
            (API, EP_LOOKUP, list(urls), include_experience))
        out = {r[0]: r[1] for r in cur.fetchall()}
    conn.commit()
    return out


def cached_urls(conn, urls: list[str], include_experience: bool = False) -> set[str]:
    """The URLs that already hold a fresh successful lookup (see cached_status)."""
    return set(cached_status(conn, urls, include_experience))


def cached_lookup(conn, url: str, include_experience: bool = False) -> dict | None:
    """The newest cached success for this URL, or None when there is none."""
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT e.response FROM enrichment_calls e
                 WHERE e.api = %s AND e.endpoint = %s AND e.success AND {FRESH}
                   AND e.params->>'linkedin_url' = %s
                   AND (NOT %s OR e.params->>'include_experience' = 'True')
                 ORDER BY e.fetched_at DESC LIMIT 1""",
            (API, EP_LOOKUP, url, include_experience))
        row = cur.fetchone()
    conn.commit()
    return row[0] if row else None


def _store(conn, rows: list[tuple[dict, dict, float]]) -> None:
    """Write (params, response, cost) rows to enrichment_calls in ONE transaction: a batch is paid for as a
    whole, so it is recorded as a whole. Same SQL and the same params canonicalisation as api_cache.put."""
    safe = getattr(api_cache, "_pg_safe_json", None) or json.dumps
    with conn.cursor() as cur:
        for params, response, cost in rows:
            cur.execute(
                """INSERT INTO enrichment_calls (api, endpoint, params, success, response, cost, error_message, fetched_at)
                   VALUES (%s, %s, %s::jsonb, true, %s::jsonb, %s, NULL, now())""",
                (API, EP_LOOKUP, api_cache._canon(params), safe(response), cost))
    conn.commit()


# ------------------------------------------------------------------------------------------ enrichment

def lookup_batch(conn, urls: list[str], include_experience: bool = False, *, key: str | None = None,
                 sleep=time.sleep) -> dict:
    """ONE /reverse_linkedin_lookup call for up to 100 URLs, stored per URL before it is returned.

    Returns {"found": [...urls], "not_found": [...], "rejected": [...], "deferred": [...], "tokens_used": n,
    "tokens_remaining": n, "retry_after": seconds | None}. `rejected` holds URLs the API refuses as input
    (`invalid_input`, "Invalid LinkedIn URL": a slug with non-ASCII letters or a leading hyphen, for one): its answer
    about that string is final, so it is cached like a miss, with status 'invalid_input'. `deferred` holds URLs the API
    did not answer (dropped for a fair-use limit or a token shortfall, or any other error): not cached, asked again later."""
    if not 1 <= len(urls) <= MAX_BATCH:
        raise ValueError(f"a batch holds 1 to {MAX_BATCH} URLs, got {len(urls)}")
    body = {"linkedin_urls": list(urls)}
    if include_experience:
        body["include_experience"] = True
    env = post("reverse_linkedin_lookup", body, key=key, sleep=sleep)
    meta = env.get("metadata") or {}
    results = env.get("results")
    entries = results if isinstance(results, list) else []
    by_input = {e.get("input"): e for e in entries if isinstance(e, dict)}
    if len(by_input) != len(urls) and len(entries) == len(urls):          # inputs not echoed back: positional
        by_input = dict(zip(urls, entries))
    found, miss, rejected, deferred, rows = [], [], [], [], []
    tokens_used = meta.get("tokens_used") or 0
    slim = {k: meta[k] for k in ("tokens_used", "tokens_remaining") if k in meta}
    n_ok = sum(1 for u in urls if (by_input.get(u) or {}).get("status") == "ok")
    unit = (tokens_used / n_ok) if n_ok and tokens_used else (1 if n_ok else 0)
    for u in urls:
        e = by_input.get(u)
        st = (e or {}).get("status")
        if st == "ok":
            found.append(u)
            rows.append((lookup_params(u, include_experience),
                         {"status": "ok", "results": e.get("data") or {}, "metadata": slim}, unit))
        elif st == "not_found":
            miss.append(u)
            rows.append((lookup_params(u, include_experience), {"status": "not_found", "results": {}, "metadata": slim}, 0))
        elif ((e or {}).get("error") or {}).get("code") == "invalid_input":
            rejected.append(u)
            rows.append((lookup_params(u, include_experience),
                         {"status": "invalid_input", "results": {}, "error": e["error"], "metadata": slim}, 0))
        else:
            deferred.append(u)
    if rows:
        _store(conn, rows)
    return {"found": found, "not_found": miss, "rejected": rejected, "deferred": deferred, "tokens_used": tokens_used,
            "tokens_remaining": meta.get("tokens_remaining"), "retry_after": _retry_after({}, env)}


def _wait_for(window: dict, now_fn, sleep, log) -> bool:
    """Sleep until a used-up window resets. False when the API names no reset time (nothing to wait for)."""
    ts = _parse_ts(window.get("resets_at"))
    if ts is None:
        return False
    secs = max(0.0, ts - now_fn()) + WAIT_MARGIN
    log(f"  window {window['name']} is used up; waiting {secs / 60:.0f} min for its reset at {window['resets_at']}")
    sleep(secs)
    return True


def enrich_linkedin(conn, urls: list[str], include_experience: bool = False, *, reserve: int = RESERVE,
                    max_charged: int | None = None, key: str | None = None, sleep=time.sleep, now_fn=time.time,
                    log=print, on_batch=None) -> dict:
    """Look up every URL that has no fresh cached lookup yet, in batches of up to 100.

    Before each batch the account is re-read: the batch is sized to the tokens left above `reserve`, to the
    tightest fair-use window, and to `max_charged` (a cap on records charged this run); when a window is used up
    the call waits for its reset. Stops when the work is done, a cap or the reserve is reached, or progress stalls.
    `on_batch(result)` is called after each batch is stored (the apply step hooks in here).

    Returns the counts: requested, cached, found, not_found, deferred, tokens_spent, batches, stopped (why), plus
    `balance` (tokens after the last batch, from the API, None on an unlimited plan) and `remaining_urls`."""
    seen, ordered = set(), []
    for u in urls:
        if u and u not in seen:
            seen.add(u)
            ordered.append(u)
    have = cached_urls(conn, ordered, include_experience)
    todo = [u for u in ordered if u not in have]
    stats = {"requested": len(ordered), "cached": len(have), "found": 0, "not_found": 0, "rejected": 0, "deferred": 0,
             "tokens_spent": 0, "batches": 0, "stopped": "done", "balance": None}
    stalled = 0
    while todo:
        acct = account(conn, key=key, sleep=sleep)
        stats["balance"] = acct.token_balance
        tw = acct.tightest_window()
        log(f"  account: plan {acct.plan}, tokens {'unlimited' if acct.unlimited else acct.token_balance}"
            + (f", tightest window {tw['name']} {tw['remaining']} left" if tw else ""))
        size = MAX_BATCH
        usable = acct.usable_tokens(reserve)
        if usable is not None:
            size = min(size, usable)
        if max_charged is not None:
            size = min(size, max_charged - stats["tokens_spent"])
        tight = acct.tightest_window()
        if size <= 0:
            stats["stopped"] = ("token reserve reached" if usable is not None and usable <= 0 else "max records reached")
            break
        if tight and tight["remaining"] <= 0:
            if not _wait_for(tight, now_fn, sleep, log):
                stats["stopped"] = f"window {tight['name']} used up, no reset time given"
                break
            continue
        if tight:
            size = min(size, tight["remaining"])
        batch = todo[:size]
        try:
            res = lookup_batch(conn, batch, include_experience, key=key, sleep=sleep)
        except FairUseLimit as exc:
            if exc.retry_after is None:
                stats["stopped"] = f"fair use: {exc.code}"
                break
            log(f"  fair use limit ({exc.code}); waiting {exc.retry_after:.0f}s")
            sleep(exc.retry_after + WAIT_MARGIN)
            continue
        except InsufficientTokens:
            stats["stopped"] = "insufficient tokens"
            break
        done = set(res["found"]) | set(res["not_found"]) | set(res["rejected"])
        later = set(res["deferred"])                      # unanswered URLs go to the back, so they cannot hog the front
        todo = [u for u in todo if u not in done and u not in later] + [u for u in todo if u in later]
        stats["batches"] += 1
        stats["found"] += len(res["found"])
        stats["not_found"] += len(res["not_found"])
        stats["rejected"] += len(res["rejected"])
        stats["deferred"] += len(res["deferred"])
        stats["tokens_spent"] += res["tokens_used"]
        if not acct.unlimited and res["tokens_remaining"] is not None:
            stats["balance"] = res["tokens_remaining"]
        if on_batch:
            on_batch(res)
        if done:
            stalled = 0
        else:
            stalled += 1
            if res["retry_after"]:
                log(f"  batch dropped for a limit; waiting {res['retry_after']:.0f}s")
                sleep(res["retry_after"] + WAIT_MARGIN)
            if stalled >= 3:
                stats["stopped"] = "no progress (3 batches answered nothing)"
                break
    stats["remaining_urls"] = len(todo)
    return stats


# ---------------------------------------------------------------------------------------------- search

def search_people(conn, *, key: str | None = None, sleep=time.sleep, **filters) -> dict:
    """/search_people with the given filters (title, company, company_domain, seniority, industry,
    employee_range, limit, offset ... as the API documents them). Cached on the filters. The free plan's
    search allowance is small and not renewed: callers budget it from `account().search_trial`."""
    filters = {k: v for k, v in filters.items() if v not in (None, "", [])}
    if not filters:
        raise ValueError("search_people needs at least one filter")
    env, _ = api_cache.cached_call(conn, API, EP_SEARCH, filters,
                                   lambda: post("search_people", filters, key=key, sleep=sleep), cost=None)
    return env


# ------------------------------------------------------------------------------------------------ CLI

def _connect(client: str):
    from lib import connect                                   # noqa: E402
    return connect(client)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a_acc = sub.add_parser("account", help="plan, token balance and fair-use windows (free)")
    a_enr = sub.add_parser("enrich", help="look up LinkedIn profile URLs (cache first)")
    a_enr.add_argument("--url", action="append", required=True)
    a_enr.add_argument("--include-experience", action="store_true")
    a_enr.add_argument("--json", action="store_true", help="print each profile (personal data) instead of counts")
    a_sea = sub.add_parser("search", help="search people (the free plan has a small, non-renewing allowance)")
    for name in ("title", "company", "company_domain", "seniority", "industry", "employee_range", "query", "country"):
        a_sea.add_argument("--" + name.replace("_", "-"), dest=name)
    a_sea.add_argument("--limit", type=int)
    a_sea.add_argument("--offset", type=int)
    a_sea.add_argument("--json", action="store_true")
    for p in (a_acc, a_enr, a_sea):
        p.add_argument("--client", required=True)
    a = ap.parse_args(argv)
    conn = _connect(a.client)
    if a.cmd == "account":
        print(json.dumps(account(conn).summary(), indent=2))
    elif a.cmd == "enrich":
        urls = [u.strip() for u in a.url]
        stats = enrich_linkedin(conn, urls, a.include_experience)
        print(json.dumps(stats))
        if a.json:
            for u in urls:
                print(json.dumps(cached_lookup(conn, u, a.include_experience)))
    else:
        filt = {k: getattr(a, k) for k in ("title", "company", "company_domain", "seniority", "industry",
                                           "employee_range", "query", "country", "limit", "offset")}
        env = search_people(conn, **filt)
        res = env.get("results")
        print(json.dumps({"status": env.get("status"), "results": len(res) if isinstance(res, list) else 0,
                          "metadata": env.get("metadata")}))
        if a.json:
            print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
