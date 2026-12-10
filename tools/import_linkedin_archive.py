#!/usr/bin/env python3
"""import_linkedin_archive.py - a member's LinkedIn data archive (both installments) into a MarketBase instance.

LinkedIn sends the archive in two installments: a "basic" one within minutes (Connections, messages,
invitations, endorsements, ...) and the full archive about 24 hours later (the same files plus the member's
own activity: Shares, Comments, Reactions, ...). This tool takes either, or both, as a zip or an extracted
directory, works out which files are present, and imports what has a home:

  Connections.csv  -> leads + lead_sources (source_type founder_network_export). Reuses upload_leads.ingest_row.
                      Connected On and Email Address stay in lead_sources.raw_data.
  messages.csv     -> lead_conversations / lead_messages, 1:1 chats with someone already in `leads`
                      (matched by profile URL). A person who is not a lead yet becomes one (--create-leads, the default;
                      see below). Drafts, the SPAM folder, group chats and chats with no profile URL are counted,
                      not imported.
  Invitations.csv  -> lead_touches (kind linkedin, disposition invitation_sent | invitation_received,
                      the invitation note in subject and raw). Same for a person who is not a lead yet.
  Shares.csv       -> posts (poster_lead_id = the member), skipping posts already stored.
  Comments.csv,
  Reactions.csv    -> lead_touches, the same shape sync_operator_linkedin.py `made` writes (outbound, comment |
                      reaction, on the post author's lead), skipping what Unipile already stored. The post's
                      author is read from `posts`. An engagement whose author is not known yet (the post is not
                      stored, or its author is not a lead) is kept as a post_engagements row of the member, on a
                      placeholder post when the post is not stored; --place-pending places it later.

Everything else is listed as "read, not imported" (a known file with no home yet) or "unknown" (ignored).

Default is --plan: counts only, nothing written (the connection is read-only). --execute writes. Every
write is keyed by id with its rowcount asserted, and a rerun adds nothing: rows are keyed by content
(conversation id + time + sender + text for a message, who + whom + time for an invitation, the post and
the moment for an engagement). Nothing printed contains message text, names or profile URLs: counts only.

  python3 import_linkedin_archive.py --client "Northwind" --archive ~/Downloads/Basic_LinkedInDataExport_12-02-2026.zip.zip
  python3 import_linkedin_archive.py --client "Northwind" --archive <installment 1> --archive <installment 2> --execute
  python3 import_linkedin_archive.py --client "Northwind" --archive <zip> --execute --skip connections
  python3 import_linkedin_archive.py --client "Northwind" --place-pending --execute     # no archive needed

The run is recorded as one `assertions` row, namespace 'harvest', key 'linkedin_archive' (an observation on the
member's lead, evidence = an enrichment_calls row of the run's counts). uq_assertions_active allows one active
row per subject, namespace and key, so the older row is superseded by default (stamped removed_at, removed_by,
removed_reason by id, rowcount asserted, content kept as history): the row is only a "last run" bookmark and the full
counts stay in its evidence row. --no-supersede refuses instead; the run says so and carries on.

People who are not leads yet (--create-leads, default on; --no-create-leads leaves them out). Everyone in a 1:1 chat
with something importable, and everyone in an invitation, is made a lead through upload_leads.ingest_row (match by
profile URL or member id first, so no duplicate; names fill blanks only), with a lead_sources row of type
founder_network_export whose label names the archive date and file (messages.csv | Invitations.csv). This tool
writes no in-touch tag: the DM rule (2+ messages from them or from the member) is evaluated from the stored
conversations by the operator's in-touch job, so an invitee who never wrote is a lead and not "in touch".
Enrichment is not done here.

LinkedIn's 2026-12-20 change removes company, position and email from Connections.csv. Import it before then.
"""
from __future__ import annotations

import argparse
import collections
import csv
import hashlib
import io
import json
import re
import sys
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import connect, normalize_linkedin_url, lead_id_for_linkedin_url  # noqa: E402
import upload_leads  # noqa: E402

TOOL = "import_linkedin_archive.py"
VERSION = "1.0"
ASSERTED_BY = f"import_linkedin_archive@{VERSION}"

SOURCE_TYPE = "founder_network_export"
HARVEST_KEY = "linkedin_archive"

# Files with a home, by lower-case base name.
IMPORTABLE = {"connections.csv": "connections", "messages.csv": "messages", "invitations.csv": "invitations",
              "shares.csv": "posts", "comments.csv": "comments", "reactions.csv": "reactions"}
STAGES = ("connections", "messages", "invitations", "posts", "comments", "reactions")
ACTIVITY_FILES = {"shares.csv", "comments.csv", "reactions.csv"}   # what the full archive adds
# Known LinkedIn files that are read (rows counted) but have no obvious home in the schema.
NOT_IMPORTED = {
    "company follows.csv", "endorsement_received_info.csv", "endorsement_given_info.csv", "positions.csv",
    "skills.csv", "rich_media.csv", "articles.csv", "votes.csv", "saved items.csv", "profile.csv",
    "education.csv", "recommendations_given.csv", "recommendations_received.csv", "events.csv",
    "notes.csv", "learning.csv", "languages.csv", "saved jobs.csv",
}

# Header aliases, by normalized name (lower case, letters and digits only).
H_CONN = {"first": ("firstname",), "last": ("lastname",), "url": ("url", "profileurl", "linkedinurl"),
          "email": ("emailaddress", "email"), "company": ("company",), "position": ("position", "title"),
          "on": ("connectedon",)}
H_MSG = {"conv": ("conversationid",), "from_name": ("from",), "from_url": ("senderprofileurl",), "to_urls": ("recipientprofileurls",),
         "date": ("date",), "subject": ("subject",), "content": ("content",), "folder": ("folder",),
         "attach": ("attachments",), "draft": ("ismessagedraft",), "conv_draft": ("isconversationdraft",),
         "title": ("conversationtitle",)}
H_INV = {"from_name": ("from",), "to_name": ("to",), "sent": ("sentat",), "message": ("message",), "dir": ("direction",),
         "inviter": ("inviterprofileurl",), "invitee": ("inviteeprofileurl",)}
H_SHARE = {"date": ("date",), "link": ("sharelink", "link", "url"), "text": ("sharecommentary", "commentary", "text"),
           "shared": ("sharedurl",), "media": ("mediaurl",), "vis": ("visibility",)}
H_COMMENT = {"date": ("date",), "link": ("link", "commentlink", "url"), "text": ("message", "comment", "text")}
H_REACT = {"date": ("date",), "type": ("type", "reactiontype"), "link": ("link", "url")}

# The fields a header row must carry to be taken as the header of that file.
REQUIRED = {"connections": ("first", "url"), "messages": ("conv", "date"), "invitations": ("sent", "dir"),
            "posts": ("date", "link"), "comments": ("date", "link"), "reactions": ("date", "link")}

DM_WINDOW = timedelta(seconds=120)        # a body match this close in time is the same message
EMPTY_WINDOW = timedelta(seconds=5)       # an attachment-only message has no text to match on
ACTIVITY_NUM = re.compile(r"urn:li:(activity|ugcPost|share):(\d{15,})")
POST_SLUG_NUM = re.compile(r"activity-(\d{15,})")


# -- reading an archive --------------------------------------------------------------------------------

def base_name(name: str) -> str:
    """The file's own name, lower case, without folders or the 'outer.zip!' prefix of a nested zip."""
    return re.split(r"[/\\!]", name)[-1].lower()


def nk(h: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (h or "").lower())


class Archive:
    """A zip (also a zip of zips), or an extracted directory. Files are read by name, never extracted."""

    def __init__(self, path: Path):
        self.path = path
        self._files: dict[str, tuple] = {}
        if path.is_dir():
            for p in sorted(path.rglob("*")):
                if p.is_file():
                    self._files[str(p.relative_to(path))] = ("fs", p)
        else:
            self._load_zip(zipfile.ZipFile(path), "")

    def _load_zip(self, z: zipfile.ZipFile, prefix: str):
        for info in z.infolist():
            if info.filename.endswith("/"):
                continue
            if info.filename.lower().endswith(".zip"):
                self._load_zip(zipfile.ZipFile(io.BytesIO(z.read(info))), prefix + info.filename + "!")
            else:
                self._files[prefix + info.filename] = ("zip", z, info)

    def names(self) -> list[str]:
        return sorted(self._files)

    def read(self, name: str) -> bytes:
        kind, *rest = self._files[name]
        return rest[0].read_bytes() if kind == "fs" else rest[0].read(rest[1])

    def fingerprint(self) -> str:
        """Names and sizes of the files, hashed: enough to tell two archives apart in the run record."""
        sizes = [(n, self._files[n][2].file_size if self._files[n][0] == "zip" else self._files[n][1].stat().st_size)
                 for n in self.names()]
        return sha(*sizes)[:16]

    def find(self, base: str) -> str | None:
        hits = [n for n in self._files if base_name(n) == base]
        return sorted(hits, key=len)[0] if hits else None


def read_table(data: bytes, need: dict, req: tuple) -> tuple[list[dict], dict] | None:
    """Rows of a LinkedIn CSV as dicts keyed by the file's own header names, and {field: header name}.
    The header is the first row that carries every field in `req` (LinkedIn puts a notes preamble before it
    in Connections.csv). None when no row qualifies."""
    rdr = csv.reader(io.StringIO(data.decode("utf-8-sig", "replace"), newline=""))
    header, cols = None, {}
    rows = []
    for rec in rdr:
        if header is None:
            keys = {nk(c): c.strip() for c in rec}
            found = {f: next((keys[a] for a in alts if a in keys), None) for f, alts in need.items()}
            if all(found[f] for f in req):
                header, cols = [c.strip() for c in rec], found
            continue
        if not any(c.strip() for c in rec):
            continue
        rows.append(dict(zip(header, rec)))
    return (rows, cols) if header is not None else None


def count_rows(data: bytes) -> int:
    """Data rows of any CSV, header excluded: for the 'read, not imported' list."""
    n = sum(1 for rec in csv.reader(io.StringIO(data.decode("utf-8-sig", "replace"), newline="")) if any(c.strip() for c in rec))
    return max(0, n - 1)


def parse_when(s: str | None) -> datetime | None:
    """A LinkedIn archive timestamp as an aware UTC datetime. LinkedIn does not state a zone for the
    dates without one (Invitations, Shares); they are read as UTC."""
    s = (s or "").strip()
    if not s:
        return None
    s = re.sub(r"\s*UTC$", "", s)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%m/%d/%y, %I:%M %p",
                "%m/%d/%Y, %I:%M %p", "%m/%d/%y, %I:%M:%S %p", "%d %b %Y", "%Y-%m-%d", "%b %d, %Y"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def archive_date(path: Path, override: str | None) -> tuple[date, str]:
    """(date, how). The date is in the file name LinkedIn gives the download: ..._12-02-2026."""
    if override:
        return date.fromisoformat(override), "--archive-date"
    m = re.search(r"(\d{2})-(\d{2})-(\d{4})", path.name)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(1)), int(m.group(2))), "file name"
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).date(), "file modification time"


def norm_text(s: str | None) -> str:
    return " ".join((s or "").split()).casefold()


def sha(*parts) -> str:
    return hashlib.sha1("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def same_message(e, direction: str, body: str, when) -> bool:
    """Is stored message `e` (sync id, time, direction, normalized body) the archive message? The Unipile
    sync sometimes keeps only the start of a long message, or no text at all for an attachment, so a body
    that begins the other one (20+ characters, or any length within 5 seconds) or an empty one within
    5 seconds counts as the same message."""
    if e[2] != direction:
        return False
    dt = abs(e[1] - when)
    if e[3] == body:
        return dt <= (DM_WINDOW if body else EMPTY_WINDOW)
    if dt > DM_WINDOW:
        return False
    short, long = sorted((body, e[3]), key=len)
    if dt <= EMPTY_WINDOW:                      # seconds apart: either has no text, or one starts the other
        return not short or long.startswith(short)
    return len(short) >= 20 and long.startswith(short)


def post_ref(link: str | None) -> tuple[str, str] | None:
    """(label, number) of the post a LinkedIn link points at, or None."""
    link = unquote(unquote(link or ""))
    m = ACTIVITY_NUM.search(link)
    if m:
        return m.group(1), m.group(2)
    m = POST_SLUG_NUM.search(link)
    return ("activity", m.group(1)) if m else None


def comment_ids(link: str | None) -> tuple[str | None, str | None]:
    """(post number, comment id) from a comment link's commentUrn (a reply's own id when it is one)."""
    link = unquote(unquote(link or ""))
    post = comment = None
    m = re.search(r"comment:\((?:activity|ugcPost|share):(\d{15,}),(\d{10,})\)", link)
    if m:
        post, comment = m.group(1), m.group(2)
    r = re.search(r"replyUrn=urn:li:comment:\((?:activity|ugcPost|share):\d{15,},(\d{10,})\)", link)
    if r:
        comment = r.group(1)
    if post is None:
        ref = post_ref(link)
        post = ref[1] if ref else None
    return post, comment


def field(row: dict, cols: dict, name: str) -> str:
    h = cols.get(name)
    return (row.get(h) or "").strip() if h else ""


# -- the archive's contents ----------------------------------------------------------------------------

class Contents:
    """What an archive holds: parsed importable tables, and the other files by category."""

    def __init__(self, arch: Archive):
        self.tables: dict[str, tuple[list[dict], dict]] = {}
        self.bad: list[str] = []
        self.not_imported: dict[str, int] = {}
        self.unknown: list[str] = []
        self.present: set[str] = set()
        self.profile: dict | None = None
        needs = {"connections": H_CONN, "messages": H_MSG, "invitations": H_INV, "posts": H_SHARE,
                 "comments": H_COMMENT, "reactions": H_REACT}
        seen_base = set()
        for name in arch.names():
            base = base_name(name)
            if base in seen_base:
                continue
            seen_base.add(base)
            if base in IMPORTABLE:
                self.present.add(base)
                stage = IMPORTABLE[base]
                t = read_table(arch.read(name), needs[stage], REQUIRED[stage])
                if t is None:
                    self.bad.append(base)
                else:
                    self.tables[stage] = t
            elif base in NOT_IMPORTED:
                data = arch.read(name)
                self.not_imported[base] = count_rows(data)
                if base == "profile.csv":
                    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig", "replace"), newline="")))
                    self.profile = rows[0] if rows else None
            else:
                self.unknown.append(base)

    @property
    def installment(self) -> str:
        if self.present & ACTIVITY_FILES:
            return "2 (full archive)"
        return "1 (basic)" if self.present else "none (no importable file)"


# -- database reads ------------------------------------------------------------------------------------

def with_pending(ids: dict, urls, shared: dict) -> dict:
    """A plan has not written the people Connections.csv would add; they match as ("pending", url)."""
    for u in urls:
        if u in shared.get("pending", ()):
            ids.setdefault(u, ("pending", u))
    return ids


def resolve_leads(cur, urls) -> dict:
    """{normalized profile URL: live lead id}. Bulk lookups through lead_identities and leads for the
    common case, lib.lead_id_for_linkedin_url (the authority) for what is left. Misses are absent."""
    urls = sorted({normalize_linkedin_url(u) for u in urls if u})
    found: dict[str, object] = {}
    for i in range(0, len(urls), 2000):
        chunk = urls[i:i + 2000]
        cur.execute("SELECT value, lead_id FROM lead_identities WHERE kind = 'linkedin_url' AND value = ANY(%s)", (chunk,))
        for v, lid in cur.fetchall():
            found.setdefault(v, lid)
        rest = [u for u in chunk if u not in found]
        if rest:
            cur.execute("SELECT linkedin_url, id FROM leads WHERE linkedin_url = ANY(%s)", (rest,))
            for v, lid in cur.fetchall():
                found.setdefault(v, lid)
    for u in urls:
        if u not in found:
            lid = lead_id_for_linkedin_url(cur, u)
            if lid is not None:
                found[u] = lid
    # follow merges to the keeper
    resolved = {}
    pending = dict(found)
    for _ in range(5):
        if not pending:
            break
        cur.execute("SELECT id, merged_into FROM leads WHERE id = ANY(%s)", (list(set(pending.values())),))
        into = dict(cur.fetchall())
        step = {}
        for u, lid in pending.items():
            if lid not in into:
                continue                                    # not a lead any more: drop
            if into[lid] is None:
                resolved[u] = lid
            else:
                step[u] = into[lid]
        pending = step
    return resolved


def find_operator(cur, name: str | None, create: str | None, owner_url: str | None, execute: bool, notes: list):
    """The outbound_operators row this archive belongs to: {id, name, created}. With --create-operator, an
    inactive LinkedIn operator named for the member is added when there is none (a member who never
    connected Unipile still needs an operator to own the conversations)."""
    cur.execute("""SELECT id, display_name, unipile_account_id FROM outbound_operators
                    WHERE channel = 'linkedin' AND is_active AND (%s::text IS NULL OR display_name = %s)""", (name, name))
    rows = cur.fetchall()
    if len(rows) == 1:
        return {"id": rows[0][0], "name": rows[0][1], "account": rows[0][2], "created": False}
    if len(rows) > 1:
        sys.exit(f"{len(rows)} active LinkedIn operators; pass --operator \"<display name>\"")
    cur.execute("""SELECT id, display_name, unipile_account_id FROM outbound_operators
                    WHERE channel = 'linkedin' AND unipile_account_id LIKE 'linkedin_archive:%%'
                      AND (%s::text IS NULL OR display_name = %s)""", (name or create, name or create))
    rows = cur.fetchall()
    if len(rows) == 1:
        return {"id": rows[0][0], "name": rows[0][1], "account": rows[0][2], "created": False}
    if not create:
        return None
    if not owner_url:
        sys.exit("--create-operator needs the member's profile URL, which this archive does not show (pass --owner-url)")
    slug = re.sub(r"[^a-z0-9]+", "-", owner_url.rstrip("/").rsplit("/", 1)[-1].lower()).strip("-") or "member"
    if not execute:
        notes.append("operator: none found; --execute --create-operator would add one")
        return {"id": None, "name": create, "account": f"linkedin_archive:{slug}", "created": True}
    cur.execute("""INSERT INTO outbound_operators (display_name, channel, channel_identifier, unipile_account_id, is_active)
                   VALUES (%s, 'linkedin', %s, %s, false) RETURNING id""", (create, owner_url, f"linkedin_archive:{slug}"))
    return {"id": cur.fetchone()[0], "name": create, "account": f"linkedin_archive:{slug}", "created": True}


def profile_name(cont) -> str | None:
    """The member's name from Profile.csv, when the archive has it."""
    t = cont.profile
    if not t:
        return None
    h = {nk(k): k for k in t}
    name = " ".join(x for x in ((t.get(h.get("firstname", ""), "") or "").strip(), (t.get(h.get("lastname", ""), "") or "").strip()) if x)
    return name or None


def detect_owner(msg_rows, mcols, inv_rows, icols) -> str | None:
    """The member's own profile URL: the sender present in the most conversations, else the most
    frequent inviter of an outgoing invitation. Must cover half the conversations to be believed."""
    if msg_rows:
        per_conv = collections.defaultdict(set)
        for r in msg_rows:
            u = normalize_linkedin_url(field(r, mcols, "from_url"))
            if u:
                per_conv[field(r, mcols, "conv")].add(u)
        c = collections.Counter(u for s in per_conv.values() for u in s)
        if c:
            u, n = c.most_common(1)[0]
            if n >= max(1, len(per_conv) // 2):
                return u
    if inv_rows:
        c = collections.Counter(normalize_linkedin_url(field(r, icols, "inviter")) for r in inv_rows
                                if field(r, icols, "dir").upper() == "OUTGOING")
        c.pop("", None)
        if c:
            return c.most_common(1)[0][0]
    return None


def create_person(cur, ctx, url, name, file, raw_extra, ids, shared, T, what):
    """Make `url` a lead (the person is not in leads yet), the way the Connections stage does: through
    upload_leads.ingest_row, which resolves the canonical row first (member id or vanity name), fills blanks
    only and appends the lead_sources row (type founder_network_export, label naming the archive and the file).
    A plan only notes the person, so the stages after it match them as pending. Returns True when `url` now
    resolves to a lead (or would). Counts into T[what]."""
    if not ctx["on"]:
        return False
    if not ctx["execute"]:
        shared.setdefault("pending", set()).add(url)
        ids[url] = ("pending", url)
        T[f"leads created ({what})"] += 1
        return True
    label = f"{ctx['label_name']} LinkedIn data export {ctx['adate'].isoformat()} ({file})"
    raw = dict(raw_extra, _archive={"date": ctx["adate"].isoformat(), "tool": TOOL, "file": file,
                                    "reason": "person in the archive who was not in leads"})
    res = upload_leads.ingest_row(cur, {"Name": name or "", "LinkedIn URL": url}, ctx["ucols"], SOURCE_TYPE, label,
                                  ctx["adate"], raw=raw)
    if res is None:
        raise RuntimeError("a person with a usable URL was refused by ingest_row")
    ids[url] = res[0]
    T[f"leads created ({what})" if res[1] else f"matched an existing lead when written ({what})"] += 1
    return True


# -- stages --------------------------------------------------------------------------------------------

def stage_connections(cur, conn, cont, label, adate, execute, T, extra):
    rows, cols = cont.tables["connections"]
    T["rows"] = len(rows)
    ucols = upload_leads.detect_columns(["First Name", "Last Name", "LinkedIn URL", "Company", "Position"])
    work = []
    for r in rows:
        url = normalize_linkedin_url(field(r, cols, "url"))
        if not url:
            T["rows without a profile URL (skipped)"] += 1
            continue
        work.append((url, r))
    ids = resolve_leads(cur, [u for u, _ in work])
    # What an earlier export already says about each lead: same content means nothing to add.
    cur.execute("""SELECT lead_id, raw_data->>'Connected On', raw_data->>'Company', raw_data->>'Position',
                          raw_data->>'Email Address'
                     FROM lead_sources WHERE source_type = %s AND source_label LIKE '%%LinkedIn data export%%'""", (SOURCE_TYPE,))
    known = collections.defaultdict(set)
    for lid, *tup in cur.fetchall():
        known[lid].add(tuple((x or "").strip() for x in tup))
    done = 0
    for url, r in work:
        sig = tuple(field(r, cols, k) for k in ("on", "company", "position", "email"))
        lid = ids.get(url)
        if lid is not None and sig in known[lid]:
            T["already imported (same content), nothing to add"] += 1
            continue
        if lid is not None:
            T["people already in leads (a source row is added)"] += 1
        else:
            T["new people"] += 1
            if not execute:
                extra.setdefault("pending", set()).add(url)       # a plan still lets later files match them
        if lid is not None:
            known[lid].add(sig)
        if not execute:
            continue
        row = {"First Name": field(r, cols, "first"), "Last Name": field(r, cols, "last"), "LinkedIn URL": url,
               "Company": field(r, cols, "company"), "Position": field(r, cols, "position")}
        raw = {h: v for h, v in r.items()}
        raw["_archive"] = {"date": adate.isoformat(), "tool": TOOL, "file": "Connections.csv"}
        res = upload_leads.ingest_row(cur, row, ucols, SOURCE_TYPE, label, adate, raw=raw)
        if res is None:
            raise RuntimeError("a row with a usable URL was refused by ingest_row")
        done += 1
        if lid is None:
            ids[url] = res[0]                  # a second row for the same person in this file is not new
            known[res[0]].add(sig)
        if done % 250 == 0:
            conn.commit()
    if execute:
        conn.commit()
        T["rows written"] = done
    T["_new"] = done if execute else T["new people"] + T["people already in leads (a source row is added)"]


def stage_messages(cur, conn, cont, op, owner, adate, execute, T, extra):
    rows, cols = cont.tables["messages"]
    ctx = extra["create"]
    T["messages in file"] = len(rows)
    convs = collections.OrderedDict()
    for r in rows:
        convs.setdefault(field(r, cols, "conv"), []).append(r)
    T["conversations in file"] = len(convs)
    want, partners, names = {}, {}, {}
    drafts = spam = 0
    for cid, ms in convs.items():
        parts = set()
        for m in ms:
            for u in [field(m, cols, "from_url")] + re.split(r"[,\s]+", field(m, cols, "to_urls")):
                u = normalize_linkedin_url(u)
                if u:
                    parts.add(u)
        parts.discard(owner)
        if len(parts) == 1:
            pu = next(iter(parts))
            names[cid] = next((field(m, cols, "from_name") for m in ms
                               if normalize_linkedin_url(field(m, cols, "from_url")) == pu and field(m, cols, "from_name")), "")
        if len(parts) == 0:
            T["conversations with no profile URL (system or sponsored, skipped)"] += 1
        elif len(parts) > 1:
            T["group conversations (skipped)"] += 1
        else:
            partners[cid] = parts.pop()
    ids = with_pending(resolve_leads(cur, set(partners.values())), partners.values(), extra)
    in_touch_missing = set()
    per_lead = collections.defaultdict(list)
    for cid, url in partners.items():
        lead = ids.get(url)
        occ = collections.Counter()
        out_n = in_n = 0
        recs = []
        for m in convs[cid]:
            if field(m, cols, "draft").lower() == "yes" or field(m, cols, "conv_draft").lower() == "yes":
                drafts += 1
                continue
            if field(m, cols, "folder").upper() == "SPAM":
                spam += 1
                continue
            when = parse_when(field(m, cols, "date"))
            sender = normalize_linkedin_url(field(m, cols, "from_url"))
            if when is None or not sender:
                T["messages with no usable time or sender (skipped)"] += 1
                continue
            body = m.get(cols["content"], "") if cols.get("content") else ""
            direction = "outbound" if sender == owner else "inbound"
            out_n += direction == "outbound"
            in_n += direction == "inbound"
            tup = (cid, field(m, cols, "date"), sender, sha(body))
            occ[tup] += 1
            recs.append({"pid": "archive:" + sha(*tup, occ[tup])[:32], "when": when, "dir": direction, "body": body,
                         "folder": field(m, cols, "folder"), "subject": field(m, cols, "subject"),
                         "attach": field(m, cols, "attach"), "conv": cid, "title": field(m, cols, "title")})
        if lead is None:
            T["1:1 conversations with people not in leads"] += 1
            meets = in_n >= 2 or out_n >= 2
            if not recs:
                T["  of them with nothing importable (drafts, SPAM only): no lead made"] += 1
            elif create_person(cur, ctx, url, names.get(cid, ""), "messages.csv",
                               {"messages_from_them": in_n, "messages_from_operator": out_n}, ids, extra, T, "messages.csv"):
                if meets and url not in in_touch_missing:
                    in_touch_missing.add(url)
                lead = ids[url]
            if lead is None:
                continue
        per_lead[lead].extend(recs)
    T["people created as leads who meet the DM in-touch rule (2+ messages from them or from the member)"] = len(in_touch_missing)
    T["drafts (skipped)"] = drafts
    T["SPAM folder messages (skipped)"] = spam

    leads = list(per_lead)
    stored = [l for l in leads if not isinstance(l, tuple)]
    convmap = {}
    if op["id"]:
        for i in range(0, len(stored), 1000):
            cur.execute("""SELECT lead_id, id FROM lead_conversations WHERE operator_id = %s AND channel = 'linkedin'
                              AND lead_id = ANY(%s)""", (op["id"], stored[i:i + 1000]))
            convmap.update(cur.fetchall())
    have = collections.defaultdict(list)
    cids = list(convmap.values())
    for i in range(0, len(cids), 300):
        cur.execute("""SELECT conversation_id, provider_message_id, sent_at, direction, body FROM lead_messages
                        WHERE conversation_id = ANY(%s)""", (cids[i:i + 300],))
        for c, pid, at, d, b in cur.fetchall():
            have[c].append((pid, at, d, norm_text(b)))
    T["conversations matched to a lead"] = len(leads)
    mark = None if extra.get("include_recent") else unipile_watermark(cur, op, "dm")
    new_msgs = 0
    for n, lead in enumerate(leads, 1):
        recs = per_lead[lead]
        convid = convmap.get(lead)
        existing = have.get(convid, [])
        pids = {e[0] for e in existing}
        pool = [e for e in existing if not e[0].startswith("archive:")]
        add = []
        for r in sorted(recs, key=lambda r: r["when"]):
            if r["pid"] in pids:
                T["messages already imported by this tool"] += 1
                continue
            nb = norm_text(r["body"])
            hit = next((e for e in pool if e[3] == nb and same_message(e, r["dir"], nb, r["when"])), None) \
                or next((e for e in pool if same_message(e, r["dir"], nb, r["when"])), None)
            if hit is not None:
                pool.remove(hit)
                T["messages already stored (from Unipile)"] += 1
                continue
            if mark is not None and r["when"] > mark:
                T["messages newer than the last Unipile sync (left for it)"] += 1
                continue
            add.append(r)
        if not add:
            continue
        if convid is None:
            T["conversations created"] += 1
        newest = max((e[1] for e in existing), default=None)
        T["  of the new: older than the chat's newest stored message"] += sum(1 for r in add if newest and r["when"] < newest)
        T["messages new"] += len(add)
        new_msgs += len(add)
        if not execute:
            continue
        if convid is None:
            cur.execute("""INSERT INTO lead_conversations (operator_id, lead_id, channel, provider_chat_id)
                           VALUES (%s, %s, 'linkedin', %s) ON CONFLICT (operator_id, lead_id, channel) DO NOTHING
                           RETURNING id""", (op["id"], lead, "linkedin_archive:" + add[0]["conv"]))
            row = cur.fetchone()
            if row is None:
                cur.execute("""SELECT id FROM lead_conversations WHERE operator_id = %s AND lead_id = %s AND channel = 'linkedin'""",
                            (op["id"], lead))
                row = cur.fetchone()
            convid = row[0]
        added = 0
        for r in add:
            raw = {"_source": "linkedin_archive", "_tool": TOOL, "archive_date": adate.isoformat(), "conversation_id": r["conv"],
                   "conversation_title": r["title"] or None, "folder": r["folder"] or None, "subject": r["subject"] or None,
                   "attachments": r["attach"] or None}
            cur.execute("""INSERT INTO lead_messages (conversation_id, provider_message_id, direction, sent_at, body, raw)
                           VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                           ON CONFLICT (conversation_id, provider_message_id) DO NOTHING""",
                        (convid, r["pid"], r["dir"], r["when"], r["body"], json.dumps(raw)))
            added += cur.rowcount
        if added != len(add):
            raise RuntimeError(f"conversation {convid}: expected {len(add)} new messages, wrote {added}")
        # Stats from the messages, by id. last_synced_at is deliberately untouched: it is the Unipile
        # sync's own "this chat is up to date" marker, and an archive import must not set it.
        cur.execute("""UPDATE lead_conversations c SET
                         first_message_at = (SELECT MIN(sent_at) FROM lead_messages WHERE conversation_id = c.id),
                         last_message_at  = (SELECT MAX(sent_at) FROM lead_messages WHERE conversation_id = c.id),
                         message_count    = (SELECT COUNT(*)     FROM lead_messages WHERE conversation_id = c.id)
                        WHERE c.id = %s""", (convid,))
        if cur.rowcount != 1:
            raise RuntimeError(f"conversation {convid}: expected 1 row updated, got {cur.rowcount}")
        conn.commit()
        if n % 200 == 0:
            print(f"  messages: {n}/{len(leads)} conversations", flush=True)
    T["_new"] = new_msgs
    extra["message_leads"] = len(leads)


def unipile_watermark(cur, op, kind: str):
    """When the Unipile sync last ran, for what it will fetch again: messages ('dm') or the member's own
    reactions and comments ('reaction' | 'comment'). Anything newer is left for it, because the sync stores
    what it fetches under its own ids and this tool could not tell the two copies apart afterwards.
    None when there is no Unipile sync to leave it to."""
    if kind == "dm":
        if not op["id"] or str(op.get("account") or "").startswith("linkedin_archive:"):
            return None
        cur.execute("""SELECT max(last_synced_at) FROM lead_conversations
                        WHERE operator_id = %s AND provider_chat_id NOT LIKE 'linkedin_archive:%%'""", (op["id"],))
    else:
        cur.execute("SELECT max(recorded_at) FROM lead_touches WHERE source = %s", (f"unipile:linkedin_{kind}_made",))
    return cur.fetchone()[0]


def touch_insert(cur, lead, when, rep, direction, disposition, subject, source, external_id, raw) -> int:
    cur.execute("""INSERT INTO lead_touches (lead_id, touched_at, rep, rep_role, kind, direction, disposition,
                                             subject, source, external_id, raw)
                   VALUES (%s, %s, %s, 'operator', 'linkedin', %s, %s, %s, %s, %s, %s::jsonb)
                   ON CONFLICT (source, external_id) WHERE external_id IS NOT NULL DO NOTHING""",
                (lead, when, rep, direction, disposition, subject, source, external_id, json.dumps(raw, default=str)))
    return cur.rowcount


def existing_external_ids(cur, source: str) -> set:
    cur.execute("SELECT external_id FROM lead_touches WHERE source = %s AND external_id IS NOT NULL", (source,))
    return {r[0] for r in cur.fetchall()}


def stage_invitations(cur, conn, cont, op, owner, adate, execute, T, extra):
    rows, cols = cont.tables["invitations"]
    ctx = extra["create"]
    T["invitations in file"] = len(rows)
    items = []
    for r in rows:
        d = field(r, cols, "dir").upper()
        inviter = normalize_linkedin_url(field(r, cols, "inviter"))
        invitee = normalize_linkedin_url(field(r, cols, "invitee"))
        if d not in ("OUTGOING", "INCOMING"):
            T["invitations with no direction (skipped)"] += 1
            continue
        partner = invitee if d == "OUTGOING" else inviter
        when = parse_when(field(r, cols, "sent"))
        if not partner or when is None:
            T["invitations with no profile URL or time (skipped)"] += 1
            continue
        pname = field(r, cols, "to_name" if d == "OUTGOING" else "from_name")
        items.append((d, partner, when, r, pname))
    ids = with_pending(resolve_leads(cur, {i[1] for i in items}), {i[1] for i in items}, extra)
    src = "linkedin_archive:invitation"
    have = existing_external_ids(cur, src)
    new = 0
    for d, partner, when, r, pname in items:
        lead = ids.get(partner)
        if lead is None:
            T["invitations with people not in leads"] += 1
            if not create_person(cur, ctx, partner, pname, "Invitations.csv", {"invitation_direction": d.lower()},
                                 ids, extra, T, "Invitations.csv"):
                T["  (not imported: lead creation is off)"] += 1
                continue
            lead = ids[partner]
        ext = sha(d, field(r, cols, "inviter"), field(r, cols, "invitee"), field(r, cols, "sent"))
        if ext in have and not isinstance(lead, tuple):
            T["invitations already imported"] += 1
            continue
        have.add(ext)
        new += 1
        T["sent" if d == "OUTGOING" else "received"] += 1
        if not execute:
            continue
        note = field(r, cols, "message")
        n = touch_insert(cur, lead, when, op["name"], "outbound" if d == "OUTGOING" else "inbound",
                         "invitation_sent" if d == "OUTGOING" else "invitation_received", (" ".join(note.split())[:120] or None),
                         src, ext, {"note": note or None, "sent_at_as_exported": field(r, cols, "sent"),
                                    "date_basis": "archive Sent At: minute precision, read as UTC (LinkedIn states no zone)",
                                    "archive_date": adate.isoformat(), "_source": TOOL})
        if n != 1:
            raise RuntimeError(f"expected 1 invitation touch, wrote {n}")
        if new % 500 == 0:
            conn.commit()
    if execute:
        conn.commit()
    T["_new"] = new


def stage_posts(cur, conn, cont, owner_lead, owner_url, owner_name, adate, execute, T):
    rows, cols = cont.tables["posts"]
    T["shares in file"] = len(rows)
    cur.execute("""SELECT post_urn, post_url, share_urn, post_text, posted_at FROM posts WHERE poster_lead_id = %s""", (owner_lead,))
    mine = cur.fetchall()
    nums = set()
    texts = []
    for urn, url, share, text, at in mine:
        nums.update(re.findall(r"\d{15,}", " ".join(x or "" for x in (urn, url, share))))
        if norm_text(text):
            texts.append((norm_text(text), at))
    new = 0
    for r in rows:
        link = field(r, cols, "link")
        ref = post_ref(link)
        when = parse_when(field(r, cols, "date"))
        if not ref or when is None:
            T["shares with no post link or time (skipped)"] += 1
            continue
        label, number = ref
        text = r.get(cols["text"], "") if cols.get("text") else ""
        nt = norm_text(text)
        if number in nums:
            T["shares already stored"] += 1
            continue
        if nt and any(t == nt and at is not None and abs(at - when) <= timedelta(days=2) for t, at in texts):
            T["shares already stored (same text and day)"] += 1
            continue
        nums.add(number)
        new += 1
        T["posts new"] += 1
        if not execute:
            continue
        urn = f"urn:li:{label}:{number}"
        url = "https://www.linkedin.com/feed/update/" + urn
        shared = field(r, cols, "shared")
        raw = {"_source": "linkedin_archive", "_tool": TOOL, "archive_date": adate.isoformat(), "share_link": link,
               "shared_url": shared or None, "media_url": field(r, cols, "media") or None,
               "visibility": field(r, cols, "vis") or None, "date_basis": "archive Date, read as UTC"}
        cur.execute("""INSERT INTO posts (post_urn, post_url, poster_name, poster_linkedin_url, poster_lead_id, posted_at,
                                          post_text, post_type, raw_data)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                       ON CONFLICT (post_urn) DO UPDATE SET
                           poster_name = COALESCE(posts.poster_name, EXCLUDED.poster_name),
                           poster_linkedin_url = COALESCE(posts.poster_linkedin_url, EXCLUDED.poster_linkedin_url),
                           poster_lead_id = EXCLUDED.poster_lead_id,
                           posted_at = COALESCE(posts.posted_at, EXCLUDED.posted_at),
                           post_text = COALESCE(NULLIF(posts.post_text, ''), EXCLUDED.post_text),
                           post_type = COALESCE(posts.post_type, EXCLUDED.post_type),
                           raw_data = EXCLUDED.raw_data
                       WHERE (posts.raw_data->>'_placeholder')::boolean IS TRUE AND posts.poster_lead_id IS NULL
                         AND posts.poster_company_id IS NULL AND posts.poster_linkedin_url IS NULL""",
                    (urn, url, owner_name, owner_url, owner_lead, when, text or None,
                     "original" if nt else "repost", json.dumps(raw)))
        if cur.rowcount != 1:
            raise RuntimeError("expected 1 post written, got %d" % cur.rowcount)
        if new % 100 == 0:
            conn.commit()
    if execute:
        conn.commit()
    T["_new"] = new


def post_index(cur, numbers: set) -> dict:
    """{post number: (poster lead id, poster profile URL, post text, post row id)} for the stored posts these
    numbers name. A placeholder post (below) is in it with no poster."""
    out = {}
    nums = sorted(numbers)
    if not nums:
        return out
    cur.execute("""SELECT post_urn, share_urn, post_url, poster_lead_id, poster_linkedin_url, post_text, id FROM posts
                    WHERE substring(post_urn from '[0-9]+$') = ANY(%s)
                       OR regexp_replace(coalesce(share_urn, ''), '[^0-9]', '', 'g') = ANY(%s)""", (nums, nums))
    for urn, share, url, lead, li, text, pid in cur.fetchall():
        key = [re.findall(r"\d{15,}$", urn or ""), re.findall(r"\d{15,}", share or "")]
        for n in {x for g in key for x in g} & numbers:
            out[n] = (lead, li or None, text, pid)
    return out


# An engagement whose post's author is not known yet (the post is not stored, or its author is not a lead) is
# kept as a post_engagements row of the member on that post, so nothing in the archive is lost. When the post is
# not stored, a placeholder `posts` row is made for it: its key and its own link, nothing else (no poster, no
# text, no date, last_scraped_at NULL), and raw_data {"_source": "linkedin_archive", "_placeholder": true}. Every
# writer of posts fills a blank field of a stored row, so the first tool that reads the post fills the
# placeholder in place (the private toolkit's post_identity also finds one keyed by the post's content id and moves it to
# the activity id). A tool that refetches a post's engagers deletes and rewrites its engagement rows; the
# member's engagement comes back as an ordinary row, and an archive rerun keeps it for placing again. --place-pending then turns the kept engagements whose author is now a lead into lead_touches, the same
# rows an archive run writes for a post it can place, so a rerun of either adds nothing.
PENDING = "linkedin_archive"          # post_engagements.raw_data->>'_source' of an engagement kept for placing later


def engagement_items(cont, kind, T) -> list[dict]:
    """The member's comments (kind 'comment') or reactions ('reaction') in the archive, one dict each."""
    rows, cols = cont.tables["comments" if kind == "comment" else "reactions"]
    T[f"{kind}s in file"] = len(rows)
    items = []
    for r in rows:
        when = parse_when(field(r, cols, "date"))
        link = field(r, cols, "link")
        if kind == "comment":
            number, cid = comment_ids(link)
            value = r.get(cols["text"], "") if cols.get("text") else ""
        else:
            ref = post_ref(link)
            number, cid, value = (ref[1] if ref else None), None, field(r, cols, "type") or None
        if not number or when is None:
            T[f"{kind}s with no post link or time (skipped)"] += 1
            continue
        m = re.search(r"(activity|ugcPost|share):" + number, unquote(unquote(link)))
        items.append({"number": number, "label": m.group(1) if m else "activity", "cid": cid, "when": when,
                      "link": link, "value": value})
    return items


def engagement_ext(kind, it, op_name) -> str:
    """The id of the member's engagement, shared by its lead_touches row and its kept post_engagements row."""
    if it.get("ext"):
        return it["ext"]
    if kind == "reaction":
        return f"{it['number']}|{op_name}"
    return it["cid"] or sha(it["number"], it["when"].isoformat(), it["value"] or "")


def place_engagements(cur, conn, kind, items, op_name, owner_lead, adate, execute, T, extra, keep: bool):
    """Write a lead_touches row on the post author's lead for each engagement whose author is a lead. The
    others are kept as post_engagements rows when `keep` (an archive run), else counted (--place-pending)."""
    index = post_index(cur, {i["number"] for i in items})
    leads_by_url = resolve_leads(cur, {v[1] for v in index.values() if v[0] is None and v[1]})
    live = {}
    lids = {v[0] for v in index.values() if v[0]}
    if lids:
        cur.execute("SELECT id, COALESCE(merged_into, id) FROM leads WHERE id = ANY(%s)", (list(lids),))
        live = dict(cur.fetchall())
    uni = f"unipile:linkedin_{kind}_made"
    uni_ids = existing_external_ids(cur, uni)
    uni_posts = {x.split("|")[0] for x in uni_ids} if kind == "reaction" else set()
    uni_by_post = collections.defaultdict(list)
    if kind == "comment":
        cur.execute("""SELECT raw->>'post', touched_at FROM lead_touches WHERE source = %s""", (uni,))
        for p, t in cur.fetchall():
            uni_by_post[p].append(t)
    src = f"linkedin_archive:{kind}_made"
    have = existing_external_ids(cur, src)
    cur.execute("""SELECT raw_data->>'ext' FROM post_engagements
                    WHERE lead_id = %s AND engagement_type = %s AND raw_data->>'_source' = %s""",
                (owner_lead, kind, PENDING))
    kept = {r[0] for r in cur.fetchall()}
    placeholders = {}                     # post number -> the placeholder made in this run (None in a plan)
    new = 0
    for it in items:
        number, when = it["number"], it["when"]
        if extra.get("mark") is not None and when > extra["mark"]:
            T[f"{kind}s newer than the last Unipile sync (left for it)"] += 1
            continue
        info = index.get(number)
        lead = None
        if info is not None:
            lead = live.get(info[0]) if info[0] else leads_by_url.get(normalize_linkedin_url(info[1])) if info[1] else None
        if lead is not None and lead == owner_lead:
            T[f"{kind}s on the member's own posts (skipped)"] += 1
            continue
        if kind == "reaction" and number in uni_posts:
            T["reactions already stored (from Unipile)"] += 1
            continue
        if kind == "comment" and ((it["cid"] and it["cid"] in uni_ids)
                                  or any(abs(t - when) <= timedelta(seconds=90) for t in uni_by_post.get(number, []))):
            T["comments already stored (from Unipile)"] += 1
            continue
        ext = engagement_ext(kind, it, op_name)
        if ext in have:
            T[f"{kind}s already imported"] += 1
            continue
        if lead is None:
            why = "post not stored" if info is None else "post's author unknown or not a lead"
            if not keep:
                T[f"{kind}s still waiting ({why})"] += 1
                continue
            if ext in kept:
                T[f"{kind}s already kept, waiting ({why})"] += 1
                continue
            post_id = info[3] if info is not None else None
            if post_id is None:
                if number not in placeholders:
                    T["placeholder posts new"] += 1
                    placeholders[number] = make_placeholder(cur, it, adate) if execute else None
                post_id = placeholders[number]
            kept.add(ext)
            if execute and not keep_engagement(cur, kind, post_id, owner_lead, it, ext, op_name, adate):
                T[f"{kind}s already stored on the post by another tool"] += 1
                continue
            new += 1
            T[f"{kind}s kept on the post for later ({why})"] += 1
            if execute and new % 500 == 0:
                conn.commit()
            continue
        have.add(ext)
        new += 1
        T[f"{kind} touches new"] += 1
        if not execute:
            continue
        subject = " ".join((info[2] or "").split())[:120] or None
        raw = {"post": number, "post_url": it["link"], "_source": TOOL, "archive_date": adate,
               "date_basis": "archive Date, read as UTC"}
        if kind == "reaction":
            raw["value"] = it["value"]
        else:
            raw["comment"] = {"id": it["cid"], "message": it["value"] or "", "date": when.isoformat()}
        n = touch_insert(cur, lead, when, op_name, "outbound", kind, subject, src, ext, raw)
        if n != 1:
            raise RuntimeError(f"expected 1 {kind} touch, wrote {n}")
        if new % 500 == 0:
            conn.commit()
    if execute:
        conn.commit()
    return new


def make_placeholder(cur, it, adate) -> str:
    """The placeholder posts row for a post the instance has not stored: its key and its own link only."""
    urn = f"urn:li:{it['label']}:{it['number']}"
    cur.execute("""INSERT INTO posts (post_urn, post_url, raw_data) VALUES (%s, %s, %s::jsonb)
                   ON CONFLICT (post_urn) DO NOTHING RETURNING id""",
                (urn, "https://www.linkedin.com/feed/update/" + urn,
                 json.dumps({"_source": PENDING, "_placeholder": True, "_tool": TOOL, "archive_date": adate})))
    row = cur.fetchone()
    if row is None:
        raise RuntimeError(f"placeholder {urn}: a post with this key exists but was not found by its number")
    return row[0]


def keep_engagement(cur, kind, post_id, owner_lead, it, ext, op_name, adate) -> int:
    """The member's engagement as a post_engagements row, with what --place-pending needs to place it later.
    0 when the member's reaction to this post is already stored (uq_post_engagements_reaction)."""
    raw = {"_source": PENDING, "_tool": TOOL, "ext": ext, "post": it["number"], "label": it["label"],
           "comment_id": it["cid"], "link": it["link"], "operator": op_name, "archive_date": adate,
           "date_basis": "archive Date, read as UTC"}
    cur.execute("""INSERT INTO post_engagements (post_id, lead_id, engagement_type, reaction_type, comment_text,
                                                 created_at_linkedin, raw_data)
                   VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb) ON CONFLICT DO NOTHING""",
                (post_id, owner_lead, kind, it["value"] if kind == "reaction" else None,
                 it["value"] if kind == "comment" else None, it["when"], json.dumps(raw)))
    if cur.rowcount not in (0, 1):
        raise RuntimeError(f"expected at most 1 {kind} engagement, wrote {cur.rowcount}")
    return cur.rowcount


def stage_engagements(cur, conn, cont, kind, op, owner_lead, adate, execute, T, extra):
    """Comments (kind 'comment') and Reactions (kind 'reaction') the member made on other people's posts."""
    items = engagement_items(cont, kind, T)
    mark = None if extra.get("include_recent") else unipile_watermark(cur, op, kind)
    T["_new"] = place_engagements(cur, conn, kind, items, op["name"], owner_lead, adate.isoformat(), execute, T,
                                  {"mark": mark}, keep=True)


def place_pending(conn, execute) -> dict:
    """--place-pending: the kept engagements whose post's author is now a lead become lead_touches."""
    cur = conn.cursor()
    cur.execute("""SELECT COALESCE(l.merged_into, pe.lead_id), pe.engagement_type::text, pe.created_at_linkedin,
                          pe.reaction_type, pe.comment_text, pe.raw_data
                     FROM post_engagements pe JOIN leads l ON l.id = pe.lead_id
                    WHERE pe.raw_data->>'_source' = %s AND pe.raw_data ? 'ext'""", (PENDING,))
    groups = collections.defaultdict(list)
    for owner, kind, when, reaction, comment, raw in cur.fetchall():
        groups[(owner, kind, raw.get("operator"), raw.get("archive_date"))].append(
            {"number": raw["post"], "label": raw.get("label"), "cid": raw.get("comment_id"), "when": when,
             "link": raw.get("link"), "value": reaction if kind == "reaction" else comment, "ext": raw["ext"]})
    out = {}
    for (owner, kind, op_name, adate), items in sorted(groups.items(), key=lambda g: (str(g[0][0]), g[0][1])):
        T = collections.Counter({f"{kind}s kept": len(items)})
        new = place_engagements(cur, conn, kind, items, op_name, owner, adate, execute, T, {}, keep=False)
        out[f"{kind}s ({adate})"] = dict(T, **{("touches added" if execute else "touches would add"): new})
    return out


# -- the run record ------------------------------------------------------------------------------------

def record_run(cur, owner_lead, summary: dict, supersede: bool, notes: list) -> str | None:
    """One harvest/linkedin_archive observation on the member's lead, mirroring harvest_log.record:
    evidence = an enrichment_calls row of the run's counts, never of the archive's content."""
    cur.execute("""INSERT INTO tag_definitions (namespace, key, entity_type, layer, kind, description)
                   VALUES ('harvest', %s, 'lead', 'attribute', 'observation', %s)
                   ON CONFLICT (namespace, key, entity_type) DO NOTHING""",
                (HARVEST_KEY, "Run record of an import of the member's LinkedIn data archive (import_linkedin_archive.py). "
                              "value = JSON: the files read, counts, archive date. Evidence: an enrichment_calls row of the run."))
    cur.execute("""INSERT INTO enrichment_calls (lead_id, api, endpoint, params, success, response, cost)
                   VALUES (%s, 'linkedin_archive', 'import', %s::jsonb, true, %s::jsonb, 0) RETURNING id""",
                (owner_lead, json.dumps({"archive": summary["archive_name"], "archive_date": summary["archive_date"],
                                         "sha": summary["sha"]}), json.dumps(summary["counts"])))
    evidence = cur.fetchone()[0]
    value = {"run_at": datetime.now(timezone.utc).isoformat(), "newest_item_at": summary.get("newest_item_at"),
             "items_seen": summary["items_seen"], "items_new": summary["items_new"], "credits_spent": 0,
             "tool": TOOL, "tool_version": VERSION, "archive_date": summary["archive_date"],
             "installment": summary["installment"], "files": summary["files"], "counts": summary["counts"]}
    cur.execute("""SELECT id FROM assertions WHERE subject_lead_id = %s AND namespace = 'harvest' AND key = %s
                      AND removed_at IS NULL""", (owner_lead, HARVEST_KEY))
    active = [r[0] for r in cur.fetchall()]
    if len(active) > 1:
        raise RuntimeError(f"{len(active)} active harvest/{HARVEST_KEY} rows")
    if active and not supersede:
        notes.append(f"harvest/{HARVEST_KEY}: an active row exists, so this run's row was not written "
                     "(uq_assertions_active allows one; --no-supersede was given). "
                     "The run's counts are in the enrichment_calls row.")
        return None
    if active:
        cur.execute("""UPDATE assertions SET removed_at = now(), removed_by = %s, removed_reason = 'superseded'
                        WHERE id = %s AND removed_at IS NULL""", (ASSERTED_BY, active[0]))
        if cur.rowcount != 1:
            raise RuntimeError(f"superseding {active[0]}: expected 1 row, got {cur.rowcount}")
    cur.execute("""INSERT INTO assertions (subject_lead_id, namespace, key, value, kind, asserted_by, evidence_enrichment_call_id)
                   VALUES (%s, 'harvest', %s, %s, 'observation', %s, %s) RETURNING id""",
                (owner_lead, HARVEST_KEY, json.dumps(value), ASSERTED_BY, evidence))
    new_id = cur.fetchone()[0]
    if active:
        cur.execute("UPDATE assertions SET removed_reason = %s WHERE id = %s AND removed_at IS NOT NULL",
                    (f"superseded by {new_id}", active[0]))
        if cur.rowcount != 1:
            raise RuntimeError(f"stamping supersession on {active[0]}: expected 1 row, got {cur.rowcount}")
    cur.execute("""SELECT array_agg(id) FROM assertions WHERE subject_lead_id = %s AND namespace = 'harvest' AND key = %s
                      AND removed_at IS NULL""", (owner_lead, HARVEST_KEY))
    if cur.fetchone()[0] != [new_id]:
        raise RuntimeError("after the write the active harvest row is not the new one")
    return str(new_id)


# -- the run -------------------------------------------------------------------------------------------

def run_archive(conn, path: Path, args, cache: dict) -> dict:
    execute = args.execute
    cur = conn.cursor()
    adate, how = archive_date(path, args.archive_date)
    arch = Archive(path)
    cont = Contents(arch)
    stages = [s for s in STAGES if s in cont.tables and s not in args.skip and (not args.only or s in args.only)]
    out = {"archive": path.name, "installment": cont.installment, "archive_date": adate.isoformat(),
           "date_from": how, "stages": {}, "notes": []}
    notes = out["notes"]
    out["read_not_imported"] = dict(sorted(cont.not_imported.items()))
    out["unknown_files"] = sorted(cont.unknown)
    if cont.bad:
        notes.append("files whose header was not recognised (ignored): " + ", ".join(sorted(cont.bad)))
    if "connections" in stages:
        notes.append("Connections.csv: LinkedIn removes company, position and email from it on 2026-12-20; import it before then.")

    owner = None
    if {"messages", "invitations", "comments", "reactions", "posts"} & set(stages):
        mrows, mcols = cont.tables.get("messages", ([], {}))
        irows, icols = cont.tables.get("invitations", ([], {}))
        owner = normalize_linkedin_url(args.owner_url) if args.owner_url else detect_owner(mrows, mcols, irows, icols)
        if owner is None:
            sys.exit("cannot tell whose archive this is (no messages or outgoing invitations); pass --owner-url")
        owner_lead = resolve_leads(cur, [owner]).get(owner)
        owner_name = profile_name(cont)
        if owner_lead is None:
            # The member is not among their own connections. They are a person the instance must know to own
            # their posts and to be the subject of the run record, so they are added, with provenance.
            out["owner_lead"] = "created" if execute else "would be created"
            if execute:
                res = upload_leads.ingest_row(
                    cur, {"Name": owner_name or args.operator or args.create_operator or "", "LinkedIn URL": owner},
                    upload_leads.detect_columns(["Name", "LinkedIn URL"]), "manual_add",
                    "LinkedIn data export owner (import_linkedin_archive.py)", adate,
                    raw={"_archive": {"date": adate.isoformat(), "tool": TOOL, "role": "the member whose archive this is"}})
                owner_lead = res[0]
        else:
            out["owner_lead"] = "found"
            cur.execute("SELECT name FROM leads WHERE id = %s", (owner_lead,))
            owner_name = cur.fetchone()[0] or owner_name
        op = find_operator(cur, args.operator, args.create_operator, owner, execute, notes)
        needs_op = {"messages", "invitations", "comments", "reactions"} & set(stages)
        if op is None and needs_op:
            sys.exit("no active LinkedIn operator in outbound_operators; add one or pass --create-operator \"<display name>\" "
                     "(a member who never connected Unipile)")
    else:
        owner_lead = owner_name = op = None

    label_name = (op or {}).get("name") or args.client
    label = f"{label_name} LinkedIn data export {adate.isoformat()} (Connections.csv, with company, position, connected on)"
    items_seen = items_new = 0
    files = {}
    shared = {"include_recent": args.include_recent,
              "create": {"on": args.create_leads, "execute": execute, "adate": adate, "label_name": label_name,
                         "ucols": upload_leads.detect_columns(["Name", "LinkedIn URL"])}}   # and, in a plan, the people who the Connections stage would add, for the stages after it
    for stage in stages:
        T = collections.Counter()
        print(f"[{path.name}] {stage} ...", flush=True)
        extra = {}
        if stage == "connections":
            stage_connections(cur, conn, cont, label, adate, execute, T, shared)
        elif stage == "messages":
            stage_messages(cur, conn, cont, op, owner, adate, execute, T, shared)
        elif stage == "invitations":
            stage_invitations(cur, conn, cont, op, owner, adate, execute, T, shared)
        elif stage == "posts":
            stage_posts(cur, conn, cont, owner_lead, owner, owner_name, adate, execute, T)
        else:
            stage_engagements(cur, conn, cont, "comment" if stage == "comments" else "reaction", op, owner_lead,
                              adate, execute, T, shared)
        new = T.pop("_new", 0)
        out["stages"][stage] = dict(T, **{("would add" if not execute else "added"): new})
        items_new += new
        items_seen += len(cont.tables[stage][0])
        files[{"connections": "Connections.csv", "messages": "messages.csv", "invitations": "Invitations.csv",
               "posts": "Shares.csv", "comments": "Comments.csv", "reactions": "Reactions.csv"}[stage]] = len(cont.tables[stage][0])
    out["skipped_stages"] = sorted(set(cont.tables) - set(stages))
    out["items_seen"], out["items_new"] = items_seen, items_new

    if execute and items_new and owner_lead is not None:
        digest = arch.fingerprint()
        summary = {"archive_name": path.name, "archive_date": adate.isoformat(), "installment": cont.installment, "sha": digest,
                   "files": files, "counts": {s: v for s, v in out["stages"].items()}, "items_seen": items_seen,
                   "items_new": items_new}
        rid = record_run(cur, owner_lead, summary, not args.no_supersede, notes)
        conn.commit()
        out["harvest_assertion"] = rid
    elif execute and items_new:
        notes.append("no run record: a connections-only run does not know the member's lead")
    elif execute and not items_new:
        notes.append("nothing new: no run record written")
    return out


def render(out: dict, execute: bool):
    mode = "EXECUTE" if execute else "PLAN (nothing written)"
    print(f"\n== {out['archive']}  [{mode}]")
    print(f"installment: {out['installment']};  archive date: {out['archive_date']} (from {out['date_from']})")
    if out.get("owner_lead"):
        print(f"member's own lead: {out['owner_lead']}")
    for stage, t in out["stages"].items():
        print(f"-- {stage}")
        for k, v in t.items():
            print(f"   {k}: {v}")
    if out["skipped_stages"]:
        print("-- present, not run (--skip/--only): " + ", ".join(out["skipped_stages"]))
    if out["read_not_imported"]:
        print("-- read, not imported (no home yet): " + ", ".join(f"{k} ({v} rows)" for k, v in out["read_not_imported"].items()))
    if out["unknown_files"]:
        print(f"-- unknown files, ignored ({len(out['unknown_files'])}): " + ", ".join(out["unknown_files"]))
    for n in out["notes"]:
        print("note: " + n)
    if out.get("harvest_assertion"):
        print(f"run recorded: assertions harvest/{HARVEST_KEY} {out['harvest_assertion']}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 epilog="Default is --plan: counts only, nothing written. Counts only are ever printed.")
    ap.add_argument("--client", required=True, help="the MarketBase instance")
    ap.add_argument("--archive", action="append", default=[], type=Path,
                    help="the archive zip (or extracted directory); repeat for installment 1 and 2")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--plan", action="store_true", help="counts only, nothing written (the default)")
    g.add_argument("--execute", action="store_true", help="write")
    ap.add_argument("--skip", action="append", default=[], choices=STAGES, help="leave a file out (repeatable)")
    ap.add_argument("--only", action="append", default=[], choices=STAGES, help="run only these (repeatable)")
    ap.add_argument("--operator", help="outbound_operators.display_name, when there is more than one")
    ap.add_argument("--create-operator", metavar="NAME", help="when the instance has no LinkedIn operator, add an inactive one")
    ap.add_argument("--owner-url", help="the member's own profile URL, when the archive does not show it")
    ap.add_argument("--archive-date", help="YYYY-MM-DD; default is the date in the zip's file name")
    ap.add_argument("--include-recent", action="store_true",
                    help="also import messages, comments and reactions newer than the last Unipile sync (default: leave "
                         "them for it, so the same message is not stored twice)")
    ap.add_argument("--no-supersede", action="store_true",
                    help="refuse instead of replacing an active harvest/linkedin_archive row (uq_assertions_active allows one). "
                         "Default: the older row is stamped removed_at/removed_by/removed_reason and kept as history")
    ap.add_argument("--supersede-previous", action="store_true", help=argparse.SUPPRESS)   # the old opt-in; now the default
    ap.add_argument("--create-leads", action=argparse.BooleanOptionalAction, default=True,
                    help="make a lead of every person in messages.csv and Invitations.csv who is not one yet (default on; "
                         "a plan counts them, --execute writes them; --no-create-leads leaves those rows out)")
    ap.add_argument("--place-pending", action="store_true",
                    help="turn the kept comments and reactions whose post's author is now a lead into lead_touches "
                         "(after the archives, if any are given; needs no archive)")
    ap.add_argument("--json", action="store_true", help="also print the counts as JSON")
    args = ap.parse_args()
    if not args.archive and not args.place_pending:
        ap.error("give --archive, --place-pending, or both")
    if args.supersede_previous and args.no_supersede:
        ap.error("--supersede-previous and --no-supersede contradict each other")
    for p in args.archive:
        if not p.exists():
            ap.error(f"archive not found: {p}")
    conn = connect(args.client)
    if not args.execute:
        conn.read_only = True
    results = []
    for p in args.archive:
        results.append(run_archive(conn, p, args, {}))
        render(results[-1], args.execute)
    if args.place_pending:
        pend = place_pending(conn, args.execute)
        results.append({"place_pending": pend})
        print(f"\n== kept engagements  [{'EXECUTE' if args.execute else 'PLAN (nothing written)'}]")
        if not pend:
            print("   none kept")
        for group, t in pend.items():
            print(f"-- {group}")
            for k, v in t.items():
                print(f"   {k}: {v}")
    if not args.execute:
        conn.rollback()
    if args.json:
        print(json.dumps(results, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
