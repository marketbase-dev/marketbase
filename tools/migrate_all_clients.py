#!/usr/bin/env python3
"""marketbase-migrate-all-clients

Reports, for every MarketBase instance, which migrations are pending and whether the ledger of
applied files agrees with the REVIEWED files (schema 126 fingerprints).

Instances come from lib.discover_instances() (every scope whose Infisical project holds
MARKETBASE_DB_CONNSTRING). No env file is read. Finding none is a failure, never "all done".

Usage:
  python3 migrate_all_clients.py --dry-run  # report only; exits 1 on a refusal, a MISMATCH, an applied file that is not on main
                                    (unless listed with a reason in migration_ledger_allowlist.txt) or a failure

A real apply is `tools/apply_schema.py --instance <name>` here. This repository's lib.apply_schema()
reads tools/schema, which does not exist, so it applies nothing; the house runner (the private-skills
copy of this tool) has its own wiring. Run without --dry-run exits 2 rather than reporting a no-op
as success.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import discover_instances, ledger_report


ALLOWLIST_PATH = Path(__file__).resolve().parent / "migration_ledger_allowlist.txt"


def load_allowlist(path: Path = ALLOWLIST_PATH) -> dict[str, str]:
    """{file name: reason}. A line without a reason is ignored: no entry without a one-line why."""
    out: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "  " in line:
                name, reason = line.split("  ", 1)
                if reason.strip():
                    out[name.strip()] = reason.strip()
    return out


def discover_clients() -> list[str]:
    return discover_instances()


def main() -> int:
    parser = argparse.ArgumentParser(description="Report pending and unreviewed migrations for every MarketBase instance.")
    parser.add_argument("--dry-run", action="store_true", help="Report only (required; see the module docstring).")
    args = parser.parse_args()

    if not args.dry_run:
        print("STOPPED, nothing migrated: this copy only reports. Apply with "
              "tools/apply_schema.py --instance <name>, or the house runner.", file=sys.stderr)
        return 2

    try:
        clients = discover_clients()
    except Exception as e:
        print(f"STOPPED, nothing checked: could not list instances: {e}", file=sys.stderr)
        return 2
    if not clients:
        print("STOPPED, nothing checked: no MarketBase instances were found.", file=sys.stderr)
        return 1

    print(f"Found {len(clients)} client(s): {', '.join(clients)}")
    print()
    bad = False
    allowed = load_allowlist()
    for client in clients:
        print(f"→ {client}")
        try:
            rep = ledger_report(client)
            if rep["pending"]:
                print(f"  would apply: {', '.join(rep['pending'])}")
            else:
                print(f"  ✓ up to date (latest {rep['latest']})")
            for name, why in rep["unreviewed_pending"]:
                print(f"  ✗ WOULD REFUSE {name}: {why}")
                bad = True
            if not rep["column"]:
                print("  ledger: no fingerprint column yet (schema 126 pending); content of applied files unverified")
            else:
                print(f"  ledger: {rep['verified']} verified, {rep['unstamped']} applied before 126 "
                      f"(content unknown), {len(rep['mismatch'])} MISMATCH")
            for name in rep["mismatch"]:
                print(f"  ✗ MISMATCH {name}: the database ran a different file than the reviewed one")
                bad = True
            for name in rep["not_on_main"]:
                if name in allowed:
                    print(f"  ~ not on main, allowed: {name} ({allowed[name]})")
                else:
                    print(f"  ✗ NOT ON MAIN {name}: recorded as applied, no such file on main "
                          f"(not on the reviewed allowlist)")
                    bad = True
        except Exception as e:
            bad = True
            print(f"  ✗ FAILED: {e}")
        print()
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
