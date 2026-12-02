#!/usr/bin/env python3
"""Tests for moltsets.py, moltsets_enrich_people.py and moltsets_queue.py that need no database and no network.
HTTP is a fake; every name and URL is invented (Acme, Dana, Parker ...). The database half is
scripts/check_moltsets.py.

  python3 tools/test_moltsets.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import moltsets as M  # noqa: E402
import moltsets_enrich_people as E  # noqa: E402
import moltsets_queue as Q  # noqa: E402

LI = "https://www.linkedin.com/in/"
os.environ["MOLTSETS_API_KEY"] = "test-key-not-real"      # the fake HTTP never sees a real key


def _real_network_is_off(url, body, headers):
    raise AssertionError("a test reached the network")


M._http = _real_network_is_off


# ---------------------------------------------------------------------------------- a fake MoltSets

class FakeApi:
    """Answers like the API: a URL containing 'hit' is found (1 token), anything else is a free miss."""

    def __init__(self, balance=1000, unlimited=False, window_remaining=5000, resets_at=None, plan="free"):
        self.balance, self.unlimited, self.plan = balance, unlimited, plan
        self.window_remaining, self.resets_at = window_remaining, resets_at
        self.calls = []                          # (tool, body)
        self.script = []                         # queued (status, headers, body) overrides, consumed first
        self.record = lambda u: {"full_name": "Dana Acme", "title": "VP Sales"}      # what a found profile holds

    def http(self, url, body, headers):
        assert headers["User-Agent"] and headers["Authorization"].startswith("Bearer ")
        tool, payload = url.rsplit("/", 1)[-1], json.loads(body)
        self.calls.append((tool, payload))
        if self.script:
            return self.script.pop(0)
        if tool == "get_account":
            fu = {"enrich": {"requests": {"5h": {"limit": 5000, "used": 0, "remaining": self.window_remaining,
                                                 "resets_at": self.resets_at}}}}
            res = {"plan": self.plan, "unlimited": self.unlimited, "token_balance": -1 if self.unlimited else self.balance,
                   "fair_use": fu, "search_trial": {"results_remaining": 100}}
            return 200, {}, json.dumps({"results": res, "status": "ok", "metadata": {"tokens_used": 0}})
        urls = payload["linkedin_urls"]
        entries, used = [], 0
        for u in urls:
            if "bad" in u:
                entries.append({"input": u, "error": {"code": "invalid_input", "message": "Invalid LinkedIn URL"}})
            elif "drop" in u:
                entries.append({"input": u, "error": {"code": "insufficient_tokens", "message": "dropped"}})
            elif "hit" in u and (self.unlimited or self.balance - used > 0):
                used += 1
                entries.append({"input": u, "data": self.record(u), "status": "ok"})
            else:
                entries.append({"input": u, "data": {}, "status": "not_found"})
        self.window_remaining -= len(urls)
        if not self.unlimited:
            self.balance -= used
        meta = {"total_requested": len(urls), "tokens_used": used, "tokens_remaining": self.balance}
        return 200, {}, json.dumps({"results": entries, "metadata": meta})


class FakeConn:
    """Just enough connection for _store: records the rows written."""

    def __init__(self):
        self.rows, self.commits = [], 0

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        if "INSERT INTO enrichment_calls" in sql:
            self.rows.append(params)

    def commit(self):
        self.commits += 1


def wire(api: FakeApi, cached: set | None = None):
    """Point the client at the fake: HTTP, the account log, and the cache lookups."""
    conn = FakeConn()
    M._http = api.http
    M.api_cache.cached_call = lambda c, a, e, p, fn, **kw: (fn(), False)
    M.cached_urls = lambda c, urls, exp=False: set(u for u in urls if u in (cached or set()))
    return conn


# ----------------------------------------------------------------------------------------- tests

def test_post_retries_only_429_burst_and_5xx():
    api = FakeApi()
    M._http = api.http
    waits = []
    body = json.dumps({"results": {}, "status": "ok"})
    api.script = [(429, {}, json.dumps({"error": {"code": "rate_limited"}})), (503, {}, "{}"), (200, {}, body)]
    assert M.post("get_account", {}, key="k", sleep=waits.append)["status"] == "ok"
    assert len(api.calls) == 3 and len(waits) == 2

    api.calls.clear(), api.script.clear()
    api.script = [(422, {}, json.dumps({"error": {"code": "invalid_input", "message": "x"}}))]
    try:
        M.post("reverse_linkedin_lookup", {}, key="k", sleep=waits.append)
        raise AssertionError("422 must raise")
    except M.MoltsetsError as e:
        assert e.code == "invalid_input" and len(api.calls) == 1            # not retried

    api.calls.clear()
    api.script = [(500, {}, "{}")] * (len(M.RETRY_DELAYS) + 1)
    try:
        M.post("get_account", {}, key="k", sleep=lambda s: None)
        raise AssertionError("persistent 500 must raise")
    except M.MoltsetsError as e:
        assert e.status == 500 and len(api.calls) == len(M.RETRY_DELAYS) + 1

    api.script = [(429, {"Retry-After": "7"}, json.dumps({"error": {"code": "fair_use_limit_exceeded"}}))]
    try:
        M.post("get_account", {}, key="k", sleep=lambda s: None)
        raise AssertionError("fair use must raise")
    except M.FairUseLimit as e:
        assert e.retry_after == 7.0

    api.script = [(402, {}, json.dumps({"error": {"code": "insufficient_tokens"}}))]
    try:
        M.post("get_account", {}, key="k", sleep=lambda s: None)
        raise AssertionError("402 must raise")
    except M.InsufficientTokens:
        pass


def test_account_reads_limits_from_the_api():
    free = M.Account({"results": {"plan": "free", "unlimited": False, "token_balance": 999, "fair_use": {
        "enrich": {"requests": {"5h": {"limit": 5000, "used": 1, "remaining": 4999, "resets_at": "2026-12-02T20:57:05Z"}}}}}})
    assert free.usable_tokens() == 994 and free.usable_tokens(0) == 999 and free.tightest_window()["remaining"] == 4999
    unl = M.Account({"results": {"plan": "unlimited", "unlimited": True, "token_balance": -1, "fair_use": {"enrich": {
        "records": {"5h": {"limit": 15000, "used": 0, "remaining": 15000, "resets_at": None},
                    "1w": {"limit": 75000, "used": 70000, "remaining": 5000, "resets_at": "2026-12-09T00:00:00Z"}}}}}})
    assert unl.usable_tokens() is None and unl.token_balance is None
    assert unl.tightest_window()["name"] == "records/1w"                    # the tightest of several windows
    assert M.Account({"results": {"token_balance": -1}}).unlimited          # -1 alone means unlimited


def test_lookup_batch_stores_every_answer_and_defers_the_unanswered():
    api = FakeApi()
    conn = wire(api)
    urls = [LI + "hit-one", LI + "miss-one", LI + "hit-two"]
    res = M.lookup_batch(conn, urls)
    assert res["found"] == [urls[0], urls[2]] and res["not_found"] == [urls[1]] and res["tokens_used"] == 2
    assert len(conn.rows) == 3 and conn.commits == 1                        # one transaction for the batch
    by = {json.loads(r[2])["linkedin_url"]: r for r in conn.rows}
    assert json.loads(by[urls[1]][3])["status"] == "not_found" and by[urls[1]][4] == 0       # a miss is cached, at cost 0
    assert json.loads(by[urls[0]][3])["results"]["title"] == "VP Sales" and by[urls[0]][4] == 1
    # an entry the API did not answer is not cached
    api.script = [(200, {}, json.dumps({"results": [{"input": urls[0], "data": {}, "status": "error"}],
                                         "metadata": {"tokens_used": 0, "tokens_remaining": 5, "retry_after": 60}}))]
    conn2 = wire(api)
    M._http = api.http
    api.script = [(200, {}, json.dumps({"results": [{"input": urls[0], "data": {}, "status": "error"}],
                                         "metadata": {"tokens_used": 0, "tokens_remaining": 5, "retry_after": 60}}))]
    res = M.lookup_batch(conn2, [urls[0]])
    assert res["deferred"] == [urls[0]] and not conn2.rows and res["retry_after"] == 60
    try:
        M.lookup_batch(conn2, [])
        raise AssertionError("empty batch must raise")
    except ValueError:
        pass
    try:
        M.lookup_batch(conn2, [LI + str(i) for i in range(101)])
        raise AssertionError("101 URLs must raise")
    except ValueError:
        pass


def test_a_url_the_api_refuses_is_cached_once_and_a_dropped_one_goes_to_the_back():
    api = FakeApi(balance=100)
    conn = wire(api)
    urls = [LI + "bad-slug", LI + "drop-1", LI + "hit-1", LI + "hit-2"]
    res = M.lookup_batch(conn, urls)
    assert res["rejected"] == [urls[0]] and res["deferred"] == [urls[1]] and res["found"] == urls[2:], res
    by = {json.loads(r[2])["linkedin_url"]: json.loads(r[3]) for r in conn.rows}
    assert by[urls[0]]["status"] == "invalid_input" and by[urls[0]]["error"]["code"] == "invalid_input"
    assert urls[1] not in by                                              # a dropped URL is not cached: it is asked again later
    # in a run the dropped URL no longer sits in front of the work, and 3 empty batches end the run instead of spinning
    api2 = FakeApi(balance=100)
    conn2 = wire(api2)
    st = M.enrich_linkedin(conn2, [LI + "drop-1", LI + "hit-1", LI + "hit-2", LI + "bad-1"], log=lambda *_: None)
    sizes = [len(b["linkedin_urls"]) for t, b in api2.calls if t == "reverse_linkedin_lookup"]
    assert st["found"] == 2 and st["rejected"] == 1 and st["deferred"] >= 1 and st["remaining_urls"] == 1, st
    assert "no progress" in st["stopped"] and sizes == [4, 1, 1, 1], (st, sizes)


def test_enrich_stops_at_the_reserve_and_sizes_batches_from_the_balance():
    api = FakeApi(balance=12)                                              # usable = 12 - 5 = 7
    conn = wire(api)
    urls = [LI + f"hit-{i}" for i in range(30)]
    st = M.enrich_linkedin(conn, urls, log=lambda *_: None)
    assert api.balance == 5 and st["found"] == 7 and st["tokens_spent"] == 7, (api.balance, st)
    assert st["stopped"] == "token reserve reached" and st["remaining_urls"] == 23
    lookups = [b for t, b in api.calls if t == "reverse_linkedin_lookup"]
    assert [len(b["linkedin_urls"]) for b in lookups] == [7]               # never a batch the balance cannot cover


def test_enrich_batches_of_100_and_the_max_records_cap():
    api = FakeApi(balance=1000)
    conn = wire(api)
    urls = [LI + f"hit-{i}" for i in range(250)]
    st = M.enrich_linkedin(conn, urls, max_charged=120, log=lambda *_: None)
    sizes = [len(b["linkedin_urls"]) for t, b in api.calls if t == "reverse_linkedin_lookup"]
    assert sizes == [100, 20] and st["tokens_spent"] == 120 and st["stopped"] == "max records reached", (sizes, st)


def test_enrich_skips_cached_urls_and_dedupes():
    api = FakeApi()
    urls = [LI + "hit-a", LI + "hit-a", LI + "hit-b"]
    conn = wire(api, cached={LI + "hit-b"})
    st = M.enrich_linkedin(conn, urls, log=lambda *_: None)
    sent = [u for t, b in api.calls if t == "reverse_linkedin_lookup" for u in b["linkedin_urls"]]
    assert sent == [LI + "hit-a"] and st["cached"] == 1 and st["requested"] == 2


def test_misses_cost_nothing_and_never_hit_the_reserve():
    api = FakeApi(balance=6)                                                # usable 1
    conn = wire(api)
    urls = [LI + "miss-1", LI + "hit-1", LI + "hit-2"]
    st = M.enrich_linkedin(conn, urls, log=lambda *_: None)
    assert api.balance >= M.RESERVE and st["tokens_spent"] <= 1


def test_enrich_waits_for_a_used_up_window_then_continues():
    api = FakeApi(balance=1000, window_remaining=0, resets_at="2026-12-02T20:00:00Z")
    conn = wire(api)
    slept = []
    now = M._parse_ts("2026-12-02T15:00:00Z")

    def sleep(s):
        slept.append(s)
        api.window_remaining = 5000                                       # the window reopens while we wait
        api.resets_at = None

    st = M.enrich_linkedin(conn, [LI + "hit-1"], sleep=sleep, now_fn=lambda: now, log=lambda *_: None)
    assert slept and abs(slept[0] - (5 * 3600 + M.WAIT_MARGIN)) < 1 and st["found"] == 1 and st["stopped"] == "done"
    api2 = FakeApi(window_remaining=0, resets_at=None)                     # no reset time: stop, do not spin
    st = M.enrich_linkedin(wire(api2), [LI + "hit-1"], log=lambda *_: None)
    assert st["found"] == 0 and "no reset time" in st["stopped"]


def test_unlimited_plan_has_no_token_cap():
    api = FakeApi(unlimited=True, plan="unlimited")
    conn = wire(api)
    st = M.enrich_linkedin(conn, [LI + f"hit-{i}" for i in range(150)], log=lambda *_: None)
    assert st["found"] == 150 and st["balance"] is None


def test_a_fair_use_429_waits_the_named_time():
    api = FakeApi()
    conn = wire(api)
    api.script = [(200, {}, json.dumps({"results": {"plan": "free", "token_balance": 100, "fair_use": {}}, "status": "ok"})),
                  (429, {"Retry-After": "30"}, json.dumps({"error": {"code": "fair_use_limit_exceeded"}}))]
    slept = []
    st = M.enrich_linkedin(conn, [LI + "hit-1"], sleep=slept.append, log=lambda *_: None)
    assert slept == [30 + M.WAIT_MARGIN] and st["found"] == 1


def test_title_regex():
    icp = ["CRO", "Chief Revenue Officer", "VP of Sales", "VP, Global Sales", "Head of Growth", "Director of Marketing",
           "Director, Demand Generation", "Head of RevOps", "Sales Operations Manager", "GTM Lead", "Go-to-Market Strategy",
           "SDR Manager", "BDR", "Business Development Lead", "VP Revenue"]
    conn = ["Partner at Acme Ventures", "Angel Investor", "Managing Partner", "General Partner", "Advisor", "Board Advisory",
            "Fractional CMO", "Consultant", "Consulting Principal", "Agency Owner", "Community Lead", "Podcast Host", "Executive Coach", "VC"]
    none = ["Software Engineer", "Director of Engineering", "Accountant", "Sales Manager", "Product Designer", "Croatian translator",
            "Vice President of Engineering", "Account Executive"]
    for t in icp:
        assert Q.title_fit(t, None) == "icp", t
    for t in conn:
        assert Q.title_fit(t, None) == "connector", t
    for t in none:
        assert Q.title_fit(t, None) is None, t
    assert Q.title_fit("Engineer", "Helping founders | Fractional CRO") == "icp"        # the headline counts, ICP wins
    assert Q.title_fit(None, "Advisor to startups") == "connector" and Q.title_fit(None, None) is None


def test_tiers_dedupe_top_down_and_order_within():
    ids = {n: f"lead-{n}" for n in "abcdefghijk"}
    t = ids
    ties = {t["a"]: ("medium", 200.0), t["b"]: ("strong", 100.0), t["c"]: ("weak", 900.0), t["d"]: ("strong", 300.0)}
    own = {t["a"], t["e"], t["f"], t["g"], t["h"]}
    network = {t["c"]: 900.0, t["e"]: 50.0, t["i"]: 10.0, t["j"]: 20.0, t["k"]: None}
    in_touch = {t["f"], t["i"], t["d"]}
    leads = {
        t["a"]: ("CRO", ""), t["b"]: ("Advisor", ""), t["c"]: ("VP of Sales", ""), t["d"]: ("Engineer", ""),
        t["e"]: ("Engineer", ""), t["f"]: ("Head of Growth", ""), t["g"]: ("Engineer", ""), t["h"]: ("Fractional CMO", ""),
        t["i"]: ("Director of Marketing", ""), t["j"]: ("Venture Partner", ""), t["k"]: ("Accountant", ""),
    }
    tiers = Q.build_tiers(ties, own, network, in_touch, leads)
    got = {n: [r["lead_id"] for r in rows] for n, rows in tiers.items()}
    assert got[1] == [t["b"], t["d"], t["a"]], got[1]        # strong before medium; inside strong, connector fit before no fit
    assert t["c"] not in got[1] and t["c"] in got[4]         # a weak tie is not tier 1; it lands where its network + title put it
    assert got[2] == [t["f"], t["h"], t["e"]], got[2]          # ICP fit, then connector fit, then neither
    assert t["g"] not in sum(got.values(), [])               # own-post reactor with no network, no touch, no title: in no tier
    assert got[3] == [t["i"]] and got[4] == [t["c"], t["j"]] and got[5] == [t["k"]], got
    flat = sum(got.values(), [])
    assert len(flat) == len(set(flat))                       # every lead in its first tier only
    assert [r["fit"] for r in tiers[2]] == ["icp", "connector", None]
    # recency breaks a tie between equal strength and fit: the newer connection comes first
    more = Q.build_tiers({}, set(), {"x": 100.0, "y": 300.0, "z": None}, set(), {k: ("Engineer", "") for k in "xyz"})
    assert [r["lead_id"] for r in more[5]] == ["y", "x", "z"]


def test_apply_helpers():
    assert E.country_code("United States") == "US" and E.country_code("il") == "IL" and E.country_code("Atlantis") is None
    assert E.company_url("https://linkedin.com/company/Acme-Co/") == "https://www.linkedin.com/company/acme-co"
    assert E.company_url("https://acme.example") is None
    assert E._fills({"a": "", "b": "kept", "c": None}, {"a": "x", "b": "y", "c": "z", "d": None}) == {"a": "x", "c": "z"}


def main() -> int:
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print("ok", name)
    print(f"{len(tests)} tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
