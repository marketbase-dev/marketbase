#!/usr/bin/env python3
"""schema/checksums.txt: the reviewed migration files' fingerprints, shipped with the plugin.

An installed copy is not a git checkout, so the migration tool cannot ask origin/main which files
were reviewed. It checks each pending file against this list instead. CI runs --check on every pull
request, so the list always equals the files; a pull request that adds or edits a migration commits
the regenerated list (python3 scripts/schema_checksums.py --write).

  --write   rewrite schema/checksums.txt from the files
  --check   exit 1 if the file is missing or differs (CI)
"""
import argparse
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("migration_guard", ROOT / "tools" / "lib" / "migration_guard.py")
mg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mg)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--write", action="store_true")
    g.add_argument("--check", action="store_true")
    ap.add_argument("--dir", default=str(ROOT / "schema"))
    args = ap.parse_args()
    d = Path(args.dir)
    want = mg.render_checksums(mg.current_checksums(d))
    target = d / mg.CHECKSUMS_NAME
    if args.write:
        target.write_text(want, encoding="utf-8")
        print(f"wrote {target}")
        return 0
    have = target.read_text(encoding="utf-8") if target.is_file() else None
    if have != want:
        print(f"{target} is missing or out of date. Run: python3 scripts/schema_checksums.py --write",
              file=sys.stderr)
        return 1
    print("checksums.txt matches the schema files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
