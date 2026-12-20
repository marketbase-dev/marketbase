"""Public-repo-only helpers for tools/apply_schema.py and lib.ledger_report: the repository's own
schema path and the one exemption (a throwaway database on this machine). Kept out of
migration_guard.py so that module can be copied verbatim into the house runner, which has no
exemption and must not carry code for one."""
from __future__ import annotations

import ipaddress
from pathlib import Path


def default_schema_dir() -> Path:
    """The repository's schema/ folder, found from this file (tools/lib/ -> repo root)."""
    return Path(__file__).resolve().parents[2] / "schema"


def connection_is_local(conn) -> bool:
    """True only when the LIVE connection is a Unix socket or reached a loopback address. Decided
    from what libpq actually connected to, never from the URL text (?host=, ?hostaddr= and
    PGHOSTADDR all redirect it)."""
    info = conn.info
    if (getattr(info, "host", "") or "").startswith("/"):
        return True
    try:
        return ipaddress.ip_address(getattr(info, "hostaddr", "") or "").is_loopback
    except ValueError:
        return False


def database_has_identity_table(cur) -> bool:
    """True when ANY schema holds a table named db_identity (a stamped MarketBase instance). Read from
    pg_catalog, so no search_path can hide it."""
    cur.execute("SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relname = 'db_identity' AND c.relkind IN ('r','p','v','m','f'))")
    return bool(cur.fetchone()[0])


def database_is_empty(cur) -> bool:
    """True when the database holds no table, view, sequence or other relation outside the system
    schemas, apart from public.schema_migrations itself (which the tool creates before asking).

    The exemption is for a THROWAWAY database. An unstamped database that holds anything, even one
    unrelated table, or a ledger kept in another schema, is not throwaway and gets no exemption."""
    cur.execute("SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relkind IN ('r','p','v','m','f','S') "
                "AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
                "AND n.nspname !~ '^pg_(toast|temp)' "
                "AND NOT (n.nspname = 'public' AND c.relname = 'schema_migrations'))")
    return not cur.fetchone()[0]
