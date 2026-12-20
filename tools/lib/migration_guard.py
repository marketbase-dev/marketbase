"""Guard for the migration tool: only reviewed files reach a database, and the ledger can prove it.

Two failures this closes (found by a 5-whys on a draft migration applied to one client database
before its review had merged):

  1. The tool ran any .sql file on disk. Now a pending file must be byte-identical to a REVIEWED
     copy, or the whole run is refused before a single statement executes. The reviewed copy is
     origin/main when the schema folder is inside a git checkout of this repository, and the
     shipped schema/checksums.txt (CI keeps it equal to the files) when it is not, as in an
     installed plugin copy.
  2. The ledger kept only file names, so a draft and the reviewed file looked the same. Now each
     applied row carries a fingerprint (schema/126), and the dry run lists any row whose
     fingerprint differs from the reviewed file.

Pure functions plus a few cursor helpers; no connection is opened here, so it is testable without a
database. Fails closed: if the reviewed list cannot be read, nothing is applied.
"""
from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import subprocess
from pathlib import Path

REMOTE = "origin"
BRANCH = "main"
CHECKSUMS_NAME = "checksums.txt"
# The only origin whose main branch defines "reviewed". Tests replace this.
ORIGIN_PATTERN = re.compile(
    r"^(git@github\.com:|https://github\.com/|ssh://git@github\.com/)marketbase-dev/marketbase(\.git)?/?$")


class UnreviewedMigration(RuntimeError):
    """A migration file is not the file reviewed and merged."""


def default_schema_dir() -> Path:
    """The repository's schema/ folder, found from this file (tools/lib/ -> repo root)."""
    return Path(__file__).resolve().parents[2] / "schema"


def fingerprint(data: bytes | str) -> str:
    """sha256 hex of a migration's text, with CRLF read as LF (a checkout setting must not matter)."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def read_files(files: list[Path]) -> dict[str, bytes]:
    """Read each file ONCE. Verify and execute these bytes, never re-read the path."""
    return {f.name: f.read_bytes() for f in files}


# --- git side -------------------------------------------------------------------------------

def _clean_env() -> dict[str, str]:
    """Environment for git with nothing that can redefine what origin/main is: no GIT_CONFIG_*,
    GIT_DIR, GIT_OBJECT_DIRECTORY and the rest, and no global or system config (insteadOf maps)."""
    keep = {"GIT_SSH", "GIT_SSH_COMMAND", "GIT_ASKPASS"}
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k in keep}
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_SYSTEM"] = os.devnull
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(repo: Path, *args: str, text: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=text,
                          timeout=120, env=_clean_env())


def checkout_root(schema_dir: Path) -> Path | None:
    """The git checkout that TRACKS this schema folder, or None (not a checkout, e.g. an installed
    plugin copy, or an enclosing repository that merely ignores it)."""
    r = _git(schema_dir, "rev-parse", "--show-toplevel", text=True)
    if r.returncode != 0:
        return None
    root = Path(r.stdout.strip())
    tracked = _git(root, "ls-files", "--", str(Path(schema_dir).resolve()), text=True)
    if tracked.returncode != 0 or not tracked.stdout.strip():
        return None
    return root


def _checkout_fingerprints(root: Path, schema_dir: Path, fetch: bool) -> dict[str, str]:
    url = _git(root, "remote", "get-url", REMOTE, text=True)
    if url.returncode != 0 or not ORIGIN_PATTERN.match(url.stdout.strip()):
        raise UnreviewedMigration(
            f"remote '{REMOTE}' of {root} is {url.stdout.strip() or 'missing'}, not the MarketBase "
            f"repository, so its main branch does not define 'reviewed'. Refusing.")
    ref = f"{REMOTE}/{BRANCH}"
    if fetch:
        # Explicit refspec: a narrowed remote.origin.fetch must not leave origin/main stale.
        f = _git(root, "fetch", "--quiet", REMOTE,
                 f"+refs/heads/{BRANCH}:refs/remotes/{REMOTE}/{BRANCH}", text=True)
        if f.returncode != 0:
            raise UnreviewedMigration(
                f"could not fetch {ref} ({f.stderr.strip()[:200]}). Without it the reviewed "
                f"files are unknown, so nothing is applied.")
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


# --- shipped checksums (installed copies) ----------------------------------------------------

def render_checksums(fps: dict[str, str]) -> str:
    return "".join(f"{fp}  {name}\n" for name, fp in sorted(fps.items()))


def parse_checksums(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"([0-9a-f]{64})  (\S+\.sql)", line)
        if not m:
            raise UnreviewedMigration(f"malformed line in {CHECKSUMS_NAME}: {line[:80]!r}")
        out[m.group(2)] = m.group(1)
    return out


def current_checksums(schema_dir: Path) -> dict[str, str]:
    return {f.name: fingerprint(f.read_bytes()) for f in sorted(Path(schema_dir).glob("*.sql"))}


def _shipped_fingerprints(schema_dir: Path) -> dict[str, str]:
    p = Path(schema_dir) / CHECKSUMS_NAME
    if not p.is_file():
        raise UnreviewedMigration(
            f"{schema_dir} is not a git checkout of the MarketBase repository and has no "
            f"{CHECKSUMS_NAME}, so its files cannot be matched to a reviewed list. Refusing. "
            f"Update the plugin, or apply from a git clone.")
    fps = parse_checksums(p.read_text(encoding="utf-8"))
    if not fps:
        raise UnreviewedMigration(f"{p} lists no files. Refusing.")
    return fps


def reviewed_fingerprints(schema_dir: Path, *, fetch: bool = True) -> dict[str, str]:
    """{file name: fingerprint} of the reviewed migration files. Raises if it cannot be read."""
    schema_dir = Path(schema_dir)
    root = checkout_root(schema_dir)
    if root is not None:
        return _checkout_fingerprints(root, schema_dir, fetch)
    return _shipped_fingerprints(schema_dir)


def unreviewed(contents: dict[str, bytes], reviewed: dict[str, str]) -> list[tuple[str, str]]:
    """[(file name, reason)] for each file that is absent from the reviewed list or differs from it."""
    bad = []
    for name, data in contents.items():
        if name not in reviewed:
            bad.append((name, "not in the reviewed list (origin/main or checksums.txt)"))
        elif fingerprint(data) != reviewed[name]:
            bad.append((name, "differs from the reviewed file"))
    return bad


def require_reviewed(contents: dict[str, bytes], reviewed: dict[str, str]) -> None:
    bad = unreviewed(contents, reviewed)
    if bad:
        lines = "\n".join(f"  {n}: {why}" for n, why in bad)
        raise UnreviewedMigration(
            "Refusing to apply unreviewed migration file(s). Nothing was run.\n"
            f"{lines}\n"
            f"Open a pull request, get it reviewed and merged, then run again from a checkout "
            f"that has {REMOTE}/{BRANCH}'s file (or an updated plugin copy).")


# --- the one exemption: a database on this very machine -------------------------------------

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
    not_on_main   applied, but no such file in the reviewed list                  (renamed or older)
    unstamped     applied before 126 (or column absent): content unknown, not an error
    verified      applied and the fingerprint matches the reviewed file
    column        False when 126 has not been applied yet
    """
    col = has_fingerprint_column(cur)
    if col:
        cur.execute("SELECT filename, fingerprint FROM schema_migrations ORDER BY filename")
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
