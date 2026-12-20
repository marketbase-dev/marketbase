"""Guard for the migration tool: only reviewed files reach a database, and the ledger can prove it.

Two failures this closes (found by a 5-whys on a draft migration applied to one client database
before its review had merged):

  1. The tool ran any .sql file on disk. Now a pending file must be byte-identical to the file of
     the same name on MAIN, or the whole run is refused before a single statement executes.
  2. The ledger kept only file names, so a draft and the reviewed file looked the same. Now each
     applied row carries a fingerprint (schema/126), and the dry run lists any row whose
     fingerprint differs from the reviewed file.

"Main" is read from ONE fixed place: schema/checksums.txt on the main branch of the public
repository, over HTTPS verified against the certificate store compiled into OpenSSL (never
SSL_CERT_FILE or SSL_CERT_DIR), ignoring proxy settings, refusing any redirect. CI keeps that list
equal to main's files. Nothing local can redefine it: not a git config, ssh setting, replace ref,
remote, a checksums list beside the files, nor a checkout's state. If it cannot be read, nothing is
applied (offline machines cannot apply; they can still run reports that do not need it).

What this protects against, and what it does not:
  - It stops MISTAKES on the normal path: a draft, an edited copy, a file from an unmerged branch, a
    stale or foreign folder, a list cut short or garbled, an unreachable list. Each is refused before
    any statement runs.
  - It also closes the tampering cases a reviewer has tried and that need no special rights: proxy
    variables, a home-made certificate named in SSL_CERT_FILE or SSL_CERT_DIR, a redirect, a local
    checksums list, git config or GIT_* variables, a file swapped between check and run.
  - It is NOT a defence against someone who controls the machine or the repository: root (who can
    add a certificate to the system store or edit this file), a fake `git` or Python on PATH, an
    edited git index, or a bad change that is reviewed and merged to main. Review and access control
    cover those.

Pure functions plus a few cursor helpers; no connection is opened here, so it is testable without a
database.
"""
from __future__ import annotations

import hashlib
import os
import re
import ssl
import subprocess
import urllib.request
from pathlib import Path

CHECKSUMS_NAME = "checksums.txt"
MAIN_CHECKSUMS_URL = ("https://raw.githubusercontent.com/marketbase-dev/marketbase/main/schema/"
                      + CHECKSUMS_NAME)
MAX_LIST_BYTES = 1_000_000


class UnreviewedMigration(RuntimeError):
    """A migration file is not the file reviewed and merged."""


def fingerprint(data: bytes | str) -> str:
    """sha256 hex of a migration's text, with CRLF read as LF (a checkout setting must not matter)."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def read_files(files: list[Path]) -> dict[str, bytes]:
    """Read each file ONCE. Verify and execute these bytes, never re-read the path."""
    return {f.name: f.read_bytes() for f in files}


# --- the reviewed list: main's checksums.txt over HTTPS --------------------------------------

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
        if m.group(2) in out:
            raise UnreviewedMigration(f"{CHECKSUMS_NAME} lists {m.group(2)} twice. Refusing.")
        out[m.group(2)] = m.group(1)
    return out


def current_checksums(schema_dir: Path) -> dict[str, str]:
    return {f.name: fingerprint(f.read_bytes()) for f in sorted(Path(schema_dir).glob("*.sql"))}


def tls_context() -> ssl.SSLContext:
    """A TLS context that trusts only the certificate store compiled into OpenSSL.

    urllib's default context also trusts whatever SSL_CERT_FILE or SSL_CERT_DIR names, so anyone who
    can set an environment variable could make a home-made certificate vouch for a fake GitHub. This
    one never reads them. Refuses when the machine has no such store."""
    p = ssl.get_default_verify_paths()
    cafile = p.openssl_cafile if p.openssl_cafile and os.path.isfile(p.openssl_cafile) else None
    capath = p.openssl_capath if p.openssl_capath and os.path.isdir(p.openssl_capath) else None
    if not cafile and not capath:
        raise UnreviewedMigration(
            "no system certificate store was found (OpenSSL's own cafile and capath are both missing), "
            "so main's list cannot be verified. Refusing.")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)       # hostname check and CERT_REQUIRED by default
    ctx.load_verify_locations(cafile=cafile, capath=capath)
    return ctx


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """Any 3xx is a refusal: the list is read from exactly one address, never where it points."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise UnreviewedMigration(
            f"main's {CHECKSUMS_NAME} was redirected ({code} to {str(newurl)[:120]}). Refusing.")


def opener() -> urllib.request.OpenerDirector:
    """No proxy (environment proxy variables are ignored), the OpenSSL store only, no redirects."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                       urllib.request.HTTPSHandler(context=tls_context()),
                                       _RefuseRedirect())


def _read_url(url: str) -> bytes:
    """HTTPS GET through opener(), with a size cap. Tests replace this."""
    if not url.startswith("https://"):
        raise UnreviewedMigration(f"refusing a non-HTTPS source: {url}")
    with opener().open(url, timeout=30) as r:
        if r.geturl() != url:
            raise UnreviewedMigration(f"{url} was answered from {r.geturl()[:120]}. Refusing.")
        data = r.read(MAX_LIST_BYTES + 1)
    if len(data) > MAX_LIST_BYTES:
        raise UnreviewedMigration(f"{url} is larger than {MAX_LIST_BYTES} bytes. Refusing.")
    return data


def reviewed_fingerprints(schema_dir: Path | None = None, *, require_checkout: bool = False) -> dict[str, str]:
    """{file name: fingerprint} of the migration files on main. Raises when it cannot be read.

    schema_dir is used only for require_checkout (the house runner): the folder must then be tracked
    in a git checkout, so files cannot come from an export, a symlink or a pruned worktree. It never
    supplies the list.

    The checkout test catches MISTAKES only. It does not prove which repository the checkout belongs
    to: any git repository passes, and so do an edited index or a fake `git` on PATH. That is
    deliberate: a file is applied only if it also matches main's list, which is the guard."""
    if require_checkout:
        if schema_dir is None or checkout_root(Path(schema_dir)) is None:
            raise UnreviewedMigration(
                f"{schema_dir} is not tracked in a git checkout. This runner applies only from one "
                f"(and only files that match main). Refusing.")
    try:
        text = _read_url(MAIN_CHECKSUMS_URL).decode("utf-8")
    except UnreviewedMigration:
        raise
    except Exception as e:
        raise UnreviewedMigration(
            f"could not read main's {CHECKSUMS_NAME} ({type(e).__name__}: {str(e)[:150]}). Without it the "
            f"reviewed files are unknown, so nothing is applied. Needs network access to GitHub.") from e
    fps = parse_checksums(text)
    if not fps:
        raise UnreviewedMigration(f"main's {CHECKSUMS_NAME} lists no files. Refusing.")
    return fps


def unreviewed(contents: dict[str, bytes], reviewed: dict[str, str]) -> list[tuple[str, str]]:
    """[(file name, reason)] for each file that is absent from main or differs from it."""
    bad = []
    for name, data in contents.items():
        if name not in reviewed:
            bad.append((name, "not on main"))
        elif fingerprint(data) != reviewed[name]:
            bad.append((name, "differs from the file on main"))
    return bad


def require_reviewed(contents: dict[str, bytes], reviewed: dict[str, str]) -> None:
    bad = unreviewed(contents, reviewed)
    if bad:
        lines = "\n".join(f"  {n}: {why}" for n, why in bad)
        raise UnreviewedMigration(
            "Refusing to apply unreviewed migration file(s). Nothing was run.\n"
            f"{lines}\n"
            "Open a pull request, get it reviewed and merged, then run again with the merged file "
            "(an updated plugin copy or a fast-forwarded checkout).")


# --- git: only the house runner's "must be a tracked checkout" policy ------------------------
# A check against mistakes (an export, a loose folder, untracked files), not against tampering:
# see reviewed_fingerprints. Main's list decides what is reviewed.

def _clean_env() -> dict[str, str]:
    """Environment for the read-only git calls below: no GIT_* variable, no global or system config."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_SYSTEM"] = os.devnull
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "--no-replace-objects", "-C", str(repo), *args],
                          capture_output=True, text=True, timeout=60, env=_clean_env())


def _dotgit_above(path: Path) -> bool:
    return any((p / ".git").exists() for p in [path, *path.parents])


def checkout_root(schema_dir: Path) -> Path | None:
    """The git checkout that TRACKS this schema folder, or None when it is plainly not in one (no .git
    anywhere above it). A git failure under a .git, or a folder the checkout does not track, is an
    error or None, never silently 'not a checkout' for a folder that has a .git."""
    real = Path(schema_dir).resolve()
    r = _git(real, "rev-parse", "--show-toplevel")
    if r.returncode != 0:
        if _dotgit_above(real):
            raise UnreviewedMigration(
                f"git failed inside {real} ({r.stderr.strip()[:120]}), which has a .git above it. Refusing.")
        return None
    root = Path(r.stdout.strip())
    tracked = _git(root, "ls-files", "--", str(real))
    if tracked.returncode != 0:
        raise UnreviewedMigration(f"git ls-files failed in {root} ({tracked.stderr.strip()[:120]}). Refusing.")
    if not tracked.stdout.strip():
        return None
    return root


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
    """Compare what the database recorded against the files on main. Read-only.

    mismatch      applied, fingerprint recorded, differs from the file on main   (a real finding)
    not_on_main   applied, but no such file on main                              (renamed or older)
    unstamped     applied before 126 (or column absent): content unknown, not an error
    verified      applied and the fingerprint matches the file on main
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
