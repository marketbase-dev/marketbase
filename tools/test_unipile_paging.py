#!/usr/bin/env python3
"""Unipile paging and secrets: no database, no network.

Run: python3 tools/test_unipile_paging.py

Covers the two things that broke the first real runs of the Unipile sync (2026-12-02):

  * import_founder_connections stored no page of /users/relations in enrichment_calls, so a crash or a
    parsing bug meant re-reading the connection list, against the repo's "cache the raw response first"
    rule. Every page is now stored before it is read, and --from-cache reads the stored pages and calls Unipile only for a page not yet stored.
  * lib.connect needed the private `secret_store` module and died with ModuleNotFoundError wherever it
    was not on sys.path (a plain checkout of this repo). It now finds the module in $MARKETBASE_SECRETS_DIR
    (or the plugin layout), and without one reads the connection string from the environment.

All names, ids and URLs below are synthetic.
"""
import io
import json
import os
import sys
import tempfile
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api_cache
import import_founder_connections as IFC
import lib

FAILED = []


def check(label, ok):
    print(("ok   " if ok else "FAIL ") + label)
    if not ok:
        FAILED.append(label)


PAGES = {
    None: {"items": [{"public_identifier": "qa-a"}, {"public_identifier": "qa-b"}], "cursor": "c1"},
    "c1": {"items": [{"public_identifier": "qa-c"}], "cursor": None},
}


class Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


def install_fakes():
    """In-memory enrichment_calls, and a urlopen that serves PAGES and counts calls."""
    store, calls = {}, []

    def get(conn, api, endpoint, params):
        return store.get((api, endpoint, api_cache._canon(params)))

    def put(conn, api, endpoint, params, success, response, cost=None, error=None):
        if success:
            store[(api, endpoint, api_cache._canon(params))] = response

    def urlopen(req, timeout=60):
        calls.append(req.full_url)
        cursor = dict(p.split("=") for p in req.full_url.split("?")[1].split("&")).get("cursor")
        if cursor == "boom":
            raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(b"{}"))
        return Resp(json.dumps(PAGES[cursor]).encode())

    api_cache.get, api_cache.put = get, put
    IFC.urllib.request.urlopen = urlopen
    return store, calls


def ids(gen):
    return [r["public_identifier"] for r in gen]


def test_pages_are_stored_then_replayed():
    store, calls = install_fakes()
    got = ids(IFC.unipile_paginate("https://u.example", "k", "acct-1", cache_conn=object()))
    check("all relations read across two pages", got == ["qa-a", "qa-b", "qa-c"])
    check("both pages stored before use", len(store) == 2 and len(calls) == 2)
    got2 = ids(IFC.unipile_paginate("https://u.example", "k", "acct-1", cache_conn=object(), from_cache=True))
    check("--from-cache replays the same relations", got2 == got)
    check("--from-cache makes no call to Unipile", len(calls) == 2)
    ids(IFC.unipile_paginate("https://u.example", "k", "acct-1", cache_conn=object()))
    check("a normal run fetches fresh (new connections show up)", len(calls) == 4)


def test_missing_page_is_fetched_and_stored():
    store, calls = install_fakes()
    PAGES[None] = {"items": [{"public_identifier": "qa-a"}], "cursor": None}
    got = ids(IFC.unipile_paginate("https://u.example", "k", "acct-new", cache_conn=object(), from_cache=True))
    check("--from-cache still fetches a page nobody stored (a resume)", got == ["qa-a"] and len(calls) == 1)
    check("and stores it", len(store) == 1)
    PAGES[None] = {"items": [{"public_identifier": "qa-a"}, {"public_identifier": "qa-b"}], "cursor": "c1"}


def test_failure_is_not_cached():
    store, _ = install_fakes()
    PAGES["boom"] = {}
    PAGES[None] = dict(PAGES[None], cursor="boom")
    try:
        ids(IFC.unipile_paginate("https://u.example", "k", "acct-2", cache_conn=object()))
        check("a 400 stops the run", False)
    except RuntimeError:
        check("a 400 stops the run", True)
    check("only the good page was stored", len(store) == 1)


def test_secret_tools_lookup():
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "secret_store.py").write_text("")
        os.environ["MARKETBASE_SECRETS_DIR"] = d
        check("secret_store found through MARKETBASE_SECRETS_DIR", lib._find_secret_tools() == Path(d))
    os.environ["MARKETBASE_SECRETS_DIR"] = "/nonexistent"
    found = lib._find_secret_tools()
    check("an unusable override falls through to the other locations",
          found is None or (found / "secret_store.py").is_file())


def test_database_url_from_environment_without_secret_store():
    real = lib._use_secret_tools
    lib._use_secret_tools = lambda: False
    lib.load_client_env = lambda client: {}
    os.environ["MARKETBASE_DB_CONNSTRING"] = "postgresql://qa@localhost/qa"
    try:
        check("environment variable used when no secret store exists",
              lib.database_url("Northwind") == "postgresql://qa@localhost/qa")
        del os.environ["MARKETBASE_DB_CONNSTRING"]
        os.environ["MARKETBASE_URL"] = "postgresql://qa@localhost/other"
        check("MARKETBASE_URL is accepted too", lib.database_url("Northwind") == "postgresql://qa@localhost/other")
        del os.environ["MARKETBASE_URL"]
        try:
            lib.database_url("Northwind")
            check("no database anywhere exits with a message", False)
        except SystemExit:
            check("no database anywhere exits with a message", True)
    finally:
        lib._use_secret_tools = real


for t in (test_pages_are_stored_then_replayed, test_missing_page_is_fetched_and_stored,
          test_failure_is_not_cached, test_secret_tools_lookup, test_database_url_from_environment_without_secret_store):
    t()
sys.exit(1 if FAILED else 0)
