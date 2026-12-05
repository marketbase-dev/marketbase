"""The context file: a generated Markdown summary of one MarketBase instance.

It holds the conventions, the instance's live schema and the skill catalog, so any
tool or agent harness can read one file instead of crawling the repo and the database.
`marketbase context` (tools/context.py) is the one command that builds it.

Where the file goes comes from the instance's registry entry (see lib/instances.py),
never from a path in this code:

    "acme": {"description": "Acme Corp",
             "context_file": "~/acme/marketbase_CONTEXT_acme.md",   # required to get a file
             "client": "Acme"}                                       # optional: the name connect() uses

An instance with no `context_file` has no context file; it is reported as
`not_configured`, which is not an error.

The file ends with `<!-- inputs_hash: ... -->`. The hash covers the conventions, every
migration, every skill's SKILL.md and the plugin version, so the file is stale exactly
when one of those changed. Checking costs a few file reads and no database call.

Callers: the end of migrate_all_clients and init, a plugin SessionStart hook, and
`ensure_current`, which lib.connect runs once per process per instance (the safety net
for every harness). `MARKETBASE_CONTEXT_AUTO=0` turns that last one off.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import instances

HASH_VERSION = "v2"  # bump when the renderer changes the shape of the file
HASH_FOOTER_RE = re.compile(r"<!--\s*inputs_hash:\s*([0-9a-f]+)\s*-->")
FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def home() -> Path:
    """The plugin or checkout root: $MARKETBASE_HOME, else two folders above lib/."""
    env = os.environ.get("MARKETBASE_HOME")
    return Path(env) if env else Path(__file__).resolve().parents[2]


def _conventions() -> Path:
    return home() / "docs" / "CONVENTIONS.md"


def _schema_files() -> list[Path]:
    return sorted((home() / "schema").glob("*.sql"))


def _skill_files() -> list[Path]:
    return sorted((home() / "skills").glob("*/SKILL.md"))


def plugin_version() -> str:
    for rel in (".claude-plugin/plugin.json", "plugin.json"):
        try:
            return str(json.loads((home() / rel).read_text(encoding="utf-8")).get("version", ""))
        except Exception:
            continue
    return ""


def inputs_hash() -> str:
    """SHA1 over everything that shapes the file apart from the live schema."""
    h = hashlib.sha1()
    h.update(f"{HASH_VERSION}\n{plugin_version()}\n".encode())
    for f in [_conventions(), *_schema_files(), *_skill_files()]:
        h.update(f.name.encode())
        h.update(b"\0")
        try:
            h.update(f.read_bytes())
        except FileNotFoundError:
            h.update(b"<missing>")
        h.update(b"\n")
    return h.hexdigest()


def existing_hash(path: Path) -> str | None:
    try:
        data = path.read_text(encoding="utf-8")
    except Exception:
        return None
    m = HASH_FOOTER_RE.search(data[-2048:])
    return m.group(1) if m else None


# ---- which instances, and where each file goes ------------------------------

class Target:
    """One instance that may have a context file."""

    def __init__(self, name: str, entry: dict):
        self.name = name
        self.client = entry.get("client") or name   # the name lib.connect() takes
        raw = entry.get("context_file")
        self.path = Path(raw).expanduser() if raw else None


def _entries() -> dict:
    return instances.load_config().get("instances", {})


def target(name: str) -> Target:
    """The registry entry for an instance. An instance missing from the registry has no file."""
    entries = _entries()
    key = instances.normalize(name)
    if key in entries:
        return Target(key, entries[key])
    for k, e in entries.items():          # also find an instance by the name connect() uses
        if e.get("client") == name:
            return Target(k, e)
    return Target(key, {})


def all_targets() -> list[Target]:
    return [Target(k, e) for k, e in sorted(_entries().items())]


# ---- state ------------------------------------------------------------------

def status(t: Target) -> str:
    """not_configured | no_folder | missing | stale | current"""
    if t.path is None:
        return "not_configured"
    if not t.path.parent.is_dir():
        return "no_folder"
    if not t.path.exists():
        return "missing"
    return "current" if existing_hash(t.path) == inputs_hash() else "stale"


# ---- rendering --------------------------------------------------------------

def fetch_schema_reference(conn) -> str:
    """Tables, columns, views and enums, read live from the instance."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT table_name FROM information_schema.tables
            WHERE table_schema='public' AND table_type='BASE TABLE'
              AND table_name NOT LIKE 'pg_%'
            ORDER BY table_name
        """)
        tables = [r[0] for r in cur.fetchall()]

        cur.execute("""
            SELECT table_name, column_name, data_type, is_nullable, column_default
            FROM information_schema.columns
            WHERE table_schema='public'
            ORDER BY table_name, ordinal_position
        """)
        cols_by_table: dict[str, list] = {}
        for tn, cn, dt, nullable, default in cur.fetchall():
            cols_by_table.setdefault(tn, []).append((cn, dt, nullable, default))

        cur.execute("""
            SELECT table_name FROM information_schema.views
            WHERE table_schema='public'
            ORDER BY table_name
        """)
        views = [r[0] for r in cur.fetchall()]

        cur.execute("""
            SELECT t.typname, array_agg(e.enumlabel ORDER BY e.enumsortorder)
            FROM pg_type t
            JOIN pg_enum e ON t.oid = e.enumtypid
            JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
            WHERE n.nspname='public'
            GROUP BY t.typname
            ORDER BY t.typname
        """)
        enums = cur.fetchall()

    lines: list[str] = ["### Tables", ""]
    for t in tables:
        lines += [f"#### `{t}`", "", "| Column | Type | Nullable | Default |", "|---|---|---|---|"]
        for cn, dt, nullable, default in cols_by_table.get(t, []):
            d = (default or "").replace("|", "\\|")
            if len(d) > 60:
                d = d[:57] + "…"
            lines.append(f"| `{cn}` | `{dt}` | {nullable} | {d or ''} |")
        lines.append("")
    if views:
        lines += ["### Views", ""] + [f"- `{v}`" for v in views] + [""]
    if enums:
        lines += ["### Enums", ""]
        for name, labels in enums:
            lines.append(f"- `{name}`: " + ", ".join(f"`{x}`" for x in labels))
        lines.append("")
    return "\n".join(lines)


def parse_frontmatter(text: str) -> dict[str, str]:
    m = FRONTMATTER_RE.match(text)
    if not m:
        return {}
    out: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def render_skill_catalog() -> str:
    rows = []
    for skill_md in _skill_files():
        try:
            fm = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
        except Exception:
            continue
        rows.append((fm.get("name") or skill_md.parent.name, fm.get("description") or ""))
    if not rows:
        return "_(no skills found)_\n"
    out = ["| Skill | What it does |", "|---|---|"]
    for n, d in rows:
        out.append(f"| `{n}` | {d.replace('|', chr(92) + '|')} |")
    return "\n".join(out) + "\n"


SCHEMA_MODEL_NARRATIVE = """\
MarketBase is organized around three pillars of how a person is tracked:

1. **Provenance**: `lead_sources` is append-only and immutable. Every row
   records "we first saw / re-saw this person via source X at time T". A lead
   can have many source rows; none ever change.

2. **Decisions**: `lead_qualifications` is append-only and algorithmic.
   Every classifier run (current or historical) writes one row with the
   inputs, the verdict, and the full audit trail in `full_result` JSONB.
   `lead_current_qualification` is the convenience view that returns the
   most recent qualification per lead.

3. **State**: `lead_tags` is mutable, multi-valued, and the index into
   everything above. Tags use the `<category>:<value>` convention (see
   Conventions, Tag categories). They never carry reasoning; reasoning
   lives in the underlying `lead_qualifications.full_result` or
   `lead_actions` row.

Two adjacent surfaces:

- **`lead_actions`** is a one-shot intent queue ("please do this specific
  thing for this lead right now"). It complements tags, which are durable.
- **`processors`** is the versioned registry of every classifier / fetcher /
  reporter / enricher / orchestrator that touches the database. Every
  `lead_qualifications` row references a processor by `qualifier_name` +
  `qualifier_version`; bumping the version when rules change keeps history
  re-derivable.

The campaign side mirrors this shape:

- **`campaigns`** + **`campaign_members`** with a status enum and a trigger
  that appends each transition to `status_history` JSONB. Sequencers are
  consumers: they read from MarketBase, act, and write back `status` +
  `last_status_source`.
"""


def render(name: str, host: str, schema_reference: str, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    p: list[str] = [
        f"# MarketBase context: {name}", "",
        "This file describes one MarketBase instance: its conventions, its live schema and "
        "the skills that work on it. It is generated by `marketbase context`, which "
        "rebuilds it when the conventions, a migration, a skill or the plugin version "
        "changes. Treat it as read-only.", "",
        f"- **Instance**: {name}",
        f"- **Database host**: `{host}`",
        f"- **Plugin version**: {plugin_version() or 'unknown'}",
        f"- **Generated**: {now.strftime('%Y-%m-%d %H:%M:%SZ')}", "",
        "---", "",
        "## Conventions", "",
        "_A verbatim copy of `docs/CONVENTIONS.md`, the behavior contract shared by every "
        "MarketBase skill and orchestrator._", "",
        _conventions().read_text(encoding="utf-8").rstrip(), "",
        "---", "",
        "## Schema model", "",
        SCHEMA_MODEL_NARRATIVE.rstrip(), "",
        "---", "",
        "## Schema reference (live)", "",
        f"_Read from `{host}` at generation time. To re-derive, query "
        "`information_schema.tables` / `information_schema.columns` / `pg_type`+`pg_enum`._", "",
        schema_reference,
        "---", "",
        "## Skill catalog", "",
        "_Every skill in the plugin's `skills/` folder. The description is the `description:` "
        "line of each skill's frontmatter._", "",
        render_skill_catalog(),
        "---", "",
        "## On-demand queries", "",
        "Deliberately not embedded above, because they change often and are cheap to ask "
        "the database for:", "",
        "- **Migrations applied here**: `SELECT filename, applied_at FROM schema_migrations ORDER BY applied_at`",
        "- **Registered processors**: `SELECT name, version, processor_type, description FROM processors ORDER BY name, version`",
        "- **Saved reports**: `SELECT name, description FROM saved_reports ORDER BY name`", "",
        f"<!-- inputs_hash: {inputs_hash()} -->",
    ]
    return "\n".join(p) + "\n"


def _notify(client: str) -> None:
    """POST an empty JSON body to MARKETBASE_CONTEXT_WEBHOOK_URL (or the older
    SEQUENCER_CONTEXT_UPDATE_WEBHOOK_URL) from the instance's secrets after a rebuild.
    Never raises: a dead webhook must not fail a rebuild."""
    try:
        from . import load_client_env
        env = load_client_env(client)
        url = (env.get("MARKETBASE_CONTEXT_WEBHOOK_URL")
               or env.get("SEQUENCER_CONTEXT_UPDATE_WEBHOOK_URL") or "").strip()
        if url:
            req = urllib.request.Request(url, data=b"{}", method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10):
                pass
    except Exception:
        pass


# ---- build ------------------------------------------------------------------

_in_progress: set[str] = set()


def build(t: Target, *, force: bool = False) -> str:
    """Rebuild one instance's file when stale. Returns the status it found, or
    `rebuilt`, or `error: <why>`. Never raises."""
    st = status(t)
    if st in ("not_configured", "no_folder"):
        return st
    if st == "current" and not force:
        return "current"
    if t.client in _in_progress:
        return st
    _in_progress.add(t.client)
    try:
        from . import connect, database_url   # late: lib imports this module
        host = ""
        m = re.search(r"@([^/]+)/", database_url(t.client))
        if m:
            host = m.group(1)
        with connect(t.client) as conn:
            ref = fetch_schema_reference(conn)
        t.path.write_text(render(t.name, host, ref), encoding="utf-8")
        _notify(t.client)
        return "rebuilt"
    except SystemExit as e:                  # database_url exits when no secret resolves
        return f"error: {e}"
    except Exception as e:
        return f"error: {type(e).__name__}: {e}"
    finally:
        _in_progress.discard(t.client)


_checked: set[str] = set()


def ensure_current(client: str) -> None:
    """Called by lib.connect: once per process per instance, rebuild a stale file.
    Cheap when nothing changed, silent always, and never raises."""
    try:
        if os.environ.get("MARKETBASE_CONTEXT_AUTO", "1") == "0":
            return
        if client in _checked or client in _in_progress:
            return
        _checked.add(client)
        t = target(client)
        if status(t) in ("stale", "missing"):
            build(t)
    except Exception:
        pass
