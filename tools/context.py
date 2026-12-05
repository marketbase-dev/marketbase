#!/usr/bin/env python3
"""marketbase context: build or check the context file of one or every instance.

    python3 tools/context.py                    # the default instance
    python3 tools/context.py --instance acme
    python3 tools/context.py --all
    python3 tools/context.py --all --check      # report only; exit 1 when a file is stale or missing
    python3 tools/context.py --all --force      # rebuild even when current
    python3 tools/context.py --all --quiet      # print only what changed or failed (the SessionStart hook)

Where each file goes is the instance's `context_file` in the registry
(`marketbase:instances`). An instance without one is reported `not_configured`.

Status words: current, stale, missing, no_folder (the file's folder does not exist),
not_configured, rebuilt, error: <why>.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import context, instances  # noqa: E402

BAD_WHEN_CHECKING = {"stale", "missing", "no_folder"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="marketbase context", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    instances.add_argument(ap)
    ap.add_argument("--all", action="store_true", help="Every instance in the registry.")
    ap.add_argument("--check", action="store_true",
                    help="Only report whether each file is current. Writes nothing.")
    ap.add_argument("--quiet", action="store_true",
                    help="Print only what changed or went wrong (for hooks).")
    ap.add_argument("--force", action="store_true", help="Rebuild even when the file is current.")
    args = ap.parse_args(argv)
    if args.all and args.instance:
        ap.error("--all and --instance are exclusive")

    targets = context.all_targets() if args.all else [context.target(instances.resolve(args.instance))]
    if not targets:
        if not args.quiet:
            print("No instances in the registry.")
        return 0

    bad = False
    for t in targets:
        result = context.status(t) if args.check else context.build(t, force=args.force)
        if not (args.quiet and result in ("current", "not_configured")):
            print(f"{t.name}: {result}")
        bad |= result.startswith("error") or (args.check and result in BAD_WHEN_CHECKING)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
