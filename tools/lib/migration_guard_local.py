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


def database_has_identity(cur) -> bool:
    """A MarketBase instance stamps itself in db_identity; such a database never takes the exemption
    (a local tunnel to a client database looks like loopback)."""
    cur.execute("SELECT to_regclass('db_identity') IS NOT NULL")
    if not cur.fetchone()[0]:
        return False
    cur.execute("SELECT count(*) FROM db_identity")
    return cur.fetchone()[0] > 0
