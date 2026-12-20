"""Guard for the migration tool: only reviewed files reach a database, and the ledger can prove it.

Two failures this closes (found by a 5-whys on a draft migration applied to one client database
before its review had merged):

  1. The tool ran any .sql file on disk. Now a pending file must be byte-identical to the same file
     on origin/main, or the whole run is refused before a single statement executes.
  2. The ledger kept only file names, so a draft and the reviewed file looked the same. Now each
     applied row carries a fingerprint (schema/126), and the dry run lists any row whose fingerprint
     differs from the reviewed file.

Pure functions plus a few cursor helpers; no connection is opened here, so it is testable without a
database. Fails closed: if the reviewed list cannot be read, nothing is applied.
"""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

REMOTE = "origin"
BRANCH = "main"


class UnreviewedMigration(RuntimeError):
    """A migration file is not the file reviewed and merged on origin/main."""


def fingerprint(data: bytes | str) -> str:
    """sha256 hex of a migration's text, with CRLF read as LF (a checkout setting must not matter)."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def _git(repo: Path, *args: str, text: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=text, timeout=120)


def repo_root(schema_dir: Path) -> Path:
    r = _git(schema_dir, "rev-parse", "--show-toplevel", text=True)
    if r.returncode != 0:
        raise UnreviewedMigration(
            f"{schema_dir} is not inside a git checkout, so its files cannot be matched to "
            f"{REMOTE}/{BRANCH}. Refusing.")
    return Path(r.stdout.strip())


def reviewed_fingerprints(schema_dir: Path, *, fetch: bool = True) -> dict[str, str]:
    """{file name: fingerprint} of every schema/*.sql on origin/main. Raises if it cannot be read."""
    schema_dir = Path(schema_dir)
    root = repo_root(schema_dir)
    if fetch:
        f = _git(root, "fetch", "--quiet", REMOTE, BRANCH, text=True)
        if f.returncode != 0:
            raise UnreviewedMigration(
                f"could not fetch {REMOTE}/{BRANCH} ({f.stderr.strip()[:200]}). Without it the reviewed "
                f"files are unknown, so nothing is applied.")
    ref = f"{REMOTE}/{BRANCH}"
    rel = schema_dir.resolve().relative_to(root.resolve()).as_posix()
    ls = _git(root, "ls-tree", "--name-only", ref, f"{rel}/", text=True)
    if ls.returncode != 0:
        raise UnreviewedMigration(f"{ref} not found in {root}: {ls.stderr.strip()[:200]}")
    out: dict[str, str] = {}
    for path in ls.stdout.splitlines():
        if not path.endswith(".sql"):
            continue
        blob = _git(root, "show", f"{ref}:{path}")
        if blob.returncode != 0:
            raise UnreviewedMigration(f"could not read {ref}:{path}")
        out[Path(path).name] = fingerprint(blob.stdout)
    if not out:
        raise UnreviewedMigration(f"{ref} has no migration files under {rel}/. Refusing.")
    return out


def unreviewed(files: list[Path], reviewed: dict[str, str]) -> list[tuple[str, str]]:
    """[(file name, reason)] for each file that is absent from main or differs from it."""
    bad = []
    for f in files:
        if f.name not in reviewed:
            bad.append((f.name, f"not on {REMOTE}/{BRANCH}"))
        elif fingerprint(f.read_bytes()) != reviewed[f.name]:
            bad.append((f.name, f"differs from the reviewed file on {REMOTE}/{BRANCH}"))
    return bad


def require_reviewed(files: list[Path], reviewed: dict[str, str]) -> None:
    bad = unreviewed(files, reviewed)
    if bad:
        lines = "\n".join(f"  {n}: {why}" for n, why in bad)
        raise UnreviewedMigration(
            "Refusing to apply unreviewed migration file(s). Nothing was run.\n"
            f"{lines}\n"
            f"Open a pull request, get it reviewed and merged, then run again from a checkout "
            f"that has {REMOTE}/{BRANCH}'s file.")


# --- ledger helpers (cursor-level, no connection management) --------------------------------

def has_fingerprint_column(cur) -> bool:
    cur.execute("""SELECT 1 FROM pg_attribute
                    WHERE attrelid = to_regclass('schema_migrations')
                      AND attname = 'fingerprint' AND NOT attisdropped""")
    return cur.fetchone() is not None


def record_applied(cur, filename: str, fp: str) -> None:
    """Insert the ledger row, with its fingerprint when the column exists (it does from 126 on)."""
    if has_fingerprint_column(cur):
        cur.execute("INSERT INTO schema_migrations (filename, fingerprint) VALUES (%s, %s) "
                    "ON CONFLICT (filename) DO NOTHING", (filename, fp))
    else:
        cur.execute("INSERT INTO schema_migrations (filename) VALUES (%s) "
                    "ON CONFLICT (filename) DO NOTHING", (filename,))


def ledger_report(cur, reviewed: dict[str, str]) -> dict:
    """Compare what the database recorded against the reviewed files. Read-only.

    mismatch      applied, fingerprint recorded, differs from the reviewed file   (a real finding)
    not_on_main   applied, but no such file on origin/main                        (renamed or older)
    unstamped     applied before 126 (or column absent): content unknown, not an error
    verified      applied and the fingerprint matches the reviewed file
    column        False when 126 has not been applied yet
    """
    col = has_fingerprint_column(cur)
    if col:
        cur.execute("SELECT filename, fingerprint FROM schema_migrations ORDER BY filename")
        rows = cur.fetchall()
    else:
        cur.execute("SELECT filename, NULL FROM schema_migrations ORDER BY filename")
        rows = cur.fetchall()
    rep = {"column": col, "mismatch": [], "not_on_main": [], "unstamped": 0, "verified": 0}
    for name, fp in rows:
        if name not in reviewed:
            rep["not_on_main"].append(name)
        if fp is None:
            rep["unstamped"] += 1
        elif name in reviewed and fp == reviewed[name]:
            rep["verified"] += 1
        elif name in reviewed:
            rep["mismatch"].append(name)
    return rep
