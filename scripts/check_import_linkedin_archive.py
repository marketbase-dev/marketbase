#!/usr/bin/env python3
"""Exercise tools/import_linkedin_archive.py against a database that already has every migration applied,
on SYNTHETIC archives (tools/test_import_linkedin_archive.py builds them). Everything runs inside ONE
transaction that is always rolled back: the tool's own commits are swallowed by a wrapper, so the rerun
checks still see the first run's rows and nothing survives.

Proves: --plan writes nothing and a --plan count matches what --execute then writes; a rerun adds nothing;
messages already stored by the Unipile sync are not doubled and the conversation's last_synced_at is left
alone; invitations, posts, comments and reactions land where the sync tools put them; a later archive with
the same Connections content adds no lead_sources row; the run record is one active harvest/linkedin_archive
row, superseded by default (kept as history) and refused with --no-supersede; people not yet in leads become leads
(--create-leads) with a source row and no in-touch tag, and --no-create-leads leaves them out.

Usage:
  python3 scripts/check_import_linkedin_archive.py                 # MARKETBASE_URL (CI)
  python3 scripts/check_import_linkedin_archive.py --url postgresql://...
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import import_linkedin_archive as T  # noqa: E402
import test_import_linkedin_archive as FX  # noqa: E402

FAILS: list[str] = []
TOTAL = 0


def check(name, cond, detail=""):
    global TOTAL
    TOTAL += 1
    if not cond:
        FAILS.append(f"{name} {detail}".strip())


class NoCommit:
    """The tool commits as it goes; this keeps everything in the one transaction the check rolls back."""

    def __init__(self, conn):
        self._c = conn
        self.read_only = False

    def cursor(self, *a, **k):
        return self._c.cursor(*a, **k)

    def commit(self):
        pass

    def rollback(self):
        pass

    def __getattr__(self, n):
        return getattr(self._c, n)


class Args:
    def __init__(self, **kw):
        self.execute = False
        self.skip, self.only = [], []
        self.operator = self.create_operator = self.owner_url = self.archive_date = None
        self.supersede_previous = self.no_supersede = self.include_recent = False
        self.create_leads = True
        self.client = "Northwind"
        self.__dict__.update(kw)


def run(conn, path, **kw):
    with contextlib.redirect_stdout(io.StringIO()):
        return T.run_archive(conn, Path(path), Args(**kw), {})


def pending(conn, execute=False):
    with contextlib.redirect_stdout(io.StringIO()):
        return T.place_pending(conn, execute)


def one(cur, sql, *p):
    cur.execute(sql, p)
    return cur.fetchone()[0]


def ts(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url")
    a = ap.parse_args()
    url = a.url or os.environ.get("MARKETBASE_URL") or sys.exit("No database. Pass --url or set MARKETBASE_URL.")
    import psycopg
    real = psycopg.connect(url, autocommit=False)
    conn = NoCommit(real)
    cur = real.cursor()

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        z1 = td / "Basic_LinkedInDataExport_12-02-2026.zip.zip"
        z2 = td / "Complete_LinkedInDataExport_12-03-2026.zip"
        FX.write_zip(z1, FX.installment1_files())
        FX.write_zip(z2, FX.installment2_files())

        # -- the instance before: the member, one lead who is already in, an operator, Unipile's traces
        owner = one(cur, "INSERT INTO leads (linkedin_url, name) VALUES (%s, 'Casey Northwind') RETURNING id", FX.OWNER)
        dana = one(cur, "INSERT INTO leads (linkedin_url, name) VALUES (%s, 'Dana Acme') RETURNING id", FX.DANA)
        cur.execute("""INSERT INTO lead_sources (lead_id, source_type, source_label, source_date, raw_data)
                       VALUES (%s, 'founder_network_export', 'Casey LinkedIn data export 2026-12-02 (earlier run)', '2026-12-02', %s::jsonb)""",
                    (dana, json.dumps({"Company": "Acme Corp", "Position": "VP Sales", "Connected On": "02 Dec 2026",
                                       "Email Address": "dana@acme.example", "First Name": "Dana", "Last Name": "Acme"})))
        op = one(cur, """INSERT INTO outbound_operators (display_name, channel, channel_identifier, unipile_account_id)
                         VALUES ('Casey Northwind', 'linkedin', 'ACoAAfixturefixturefixture', 'acct-1') RETURNING id""")
        synced = ts("2026-12-01 00:00:00")
        conv = one(cur, """INSERT INTO lead_conversations (operator_id, lead_id, channel, provider_chat_id, last_synced_at, message_count)
                           VALUES (%s, %s, 'linkedin', 'unipile-chat-1', %s, 2) RETURNING id""", op, dana, synced)
        cur.execute("""INSERT INTO lead_messages (conversation_id, provider_message_id, direction, sent_at, body)
                       VALUES (%s, '2-unipilemsg1', 'inbound', %s, 'Hi Casey,   quick question'),
                              (%s, '2-unipilemsg2', 'inbound', %s, 'Thanks for the update on the northwind proposal')""",
                    (conv, ts("2026-11-01 10:00:01"), conv, ts("2026-11-02 09:00:02")))
        cur.execute("""INSERT INTO posts (post_urn, post_url, poster_lead_id, posted_at, post_text, post_type)
                       VALUES (%s, %s, %s, %s, 'A post already stored', 'original'),
                              (%s, %s, %s, %s, 'Dana wrote this post about Acme', 'original')""",
                    (f"urn:li:activity:{FX.P2}", f"https://www.linkedin.com/feed/update/urn:li:activity:{FX.P2}", owner, ts("2026-11-11 14:00:30"),
                     f"urn:li:activity:{FX.P3}", f"https://www.linkedin.com/feed/update/urn:li:activity:{FX.P3}", dana, ts("2026-11-12 09:00:00")))
        cur.execute("""INSERT INTO lead_touches (lead_id, touched_at, rep, rep_role, kind, direction, disposition, source, external_id, raw)
                       VALUES (%s, %s, 'Casey Northwind', 'operator', 'linkedin', 'outbound', 'comment',
                               'unipile:linkedin_comment_made', '7400000000000000100', %s::jsonb)""",
                    (dana, ts("2026-11-14 08:00:10"), json.dumps({"post": FX.P3})))

        def counts():
            return {t: one(cur, f"SELECT count(*) FROM {t}") for t in
                    ("leads", "lead_sources", "lead_conversations", "lead_messages", "lead_touches", "posts", "post_engagements", "assertions", "enrichment_calls")}

        # -- 1. a plan writes nothing, and says what an execute will do
        before = counts()
        conn.read_only = True
        p1 = run(conn, z1)
        conn.read_only = False
        check("plan wrote nothing", counts() == before, f"{before} -> {counts()}")
        s = p1["stages"]
        check("plan: installment", p1["installment"].startswith("1"), p1["installment"])
        check("plan: connections", s["connections"].get("new people") == 2 and
              s["connections"].get("already imported (same content), nothing to add") == 1 and
              s["connections"].get("rows without a profile URL (skipped)") == 1, str(s["connections"]))
        m = s["messages"]
        # Dana: 2 stored by Unipile (one matched on text and time within a second, one where Unipile kept only the
        # start of a longer message), a reply sent twice in one second (both kept) = 2 new; Parker: 1; Sam (not a lead yet,
        # made one): 3; the draft is skipped.
        check("plan: messages new", m.get("would add") == 6 and m.get("messages already stored (from Unipile)") == 2, str(m))
        check("plan: newer than Unipile's last sync is left for it", m.get("messages newer than the last Unipile sync (left for it)") == 1, str(m))
        check("plan: skips", m.get("drafts (skipped)") == 1 and m.get("SPAM folder messages (skipped)") == 2 and
              m.get("group conversations (skipped)") == 1, str(m))
        check("plan: the stranger would become a lead, in touch by the DM rule",
              m.get("leads created (messages.csv)") == 1 and
              m.get("people created as leads who meet the DM in-touch rule (2+ messages from them or from the member)") == 1, str(m))
        check("plan: a SPAM-only sender is no lead",
              m.get("  of them with nothing importable (drafts, SPAM only): no lead made") == 1 and
              m.get("1:1 conversations with people not in leads") == 2, str(m))
        check("plan: invitations", s["invitations"].get("would add") == 4 and
              s["invitations"].get("invitations with people not in leads") == 1 and
              s["invitations"].get("leads created (Invitations.csv)") == 1, str(s["invitations"]))
        check("plan: read-not-imported listed", set(p1["read_not_imported"]) == {"company follows.csv", "skills.csv"})
        check("plan: unknown listed", p1["unknown_files"] == ["verifications.csv"], str(p1["unknown_files"]))

        # -- 2. execute installment 1: the counts the plan gave
        e1 = run(conn, z1, execute=True)
        after1 = counts()
        check("execute: leads added (Parker, Robin, Sam, Quinn)", after1["leads"] - before["leads"] == 4, str(after1))
        check("execute: one source row each for the new people, none for Dana",
              after1["lead_sources"] - before["lead_sources"] == 4, str(after1))
        check("execute: messages", after1["lead_messages"] - before["lead_messages"] == 6, str(after1))
        check("execute: new conversations for Parker and Sam", after1["lead_conversations"] - before["lead_conversations"] == 2)
        check("execute: invitations", after1["lead_touches"] - before["lead_touches"] == 4, str(after1))
        sam = one(cur, "SELECT id FROM leads WHERE linkedin_url = %s", FX.STRANGER)
        quinn = one(cur, "SELECT id FROM leads WHERE linkedin_url = %s", FX.QUINN)
        check("created lead: name from the archive", one(cur, "SELECT name FROM leads WHERE id = %s", sam) == "Sam Nobody")
        check("created lead: one source row naming the archive and the file", one(cur, """SELECT count(*) FROM lead_sources
              WHERE lead_id = %s AND source_type = 'founder_network_export' AND source_label LIKE '%%LinkedIn data export 2026-12-02 (messages.csv)'""", sam) == 1 and
              one(cur, """SELECT count(*) FROM lead_sources WHERE lead_id = %s AND source_label LIKE '%%(Invitations.csv)'""", quinn) == 1 and
              one(cur, "SELECT count(*) FROM lead_sources WHERE lead_id = %s", sam) == 1)
        check("created lead: the chat's messages are on them", one(cur, """SELECT count(*) FROM lead_messages m JOIN lead_conversations c
              ON c.id = m.conversation_id WHERE c.lead_id = %s""", sam) == 3)
        check("created lead: an invitee who never wrote has a touch and no conversation",
              one(cur, "SELECT count(*) FROM lead_touches WHERE lead_id = %s AND disposition = 'invitation_received'", quinn) == 1 and
              one(cur, "SELECT count(*) FROM lead_conversations WHERE lead_id = %s", quinn) == 0)
        check("a SPAM-only sender was not made a lead", one(cur, "SELECT count(*) FROM leads WHERE linkedin_url = %s", FX.SPAMMER) == 0)
        check("no in-touch tag written by the import", one(cur, "SELECT count(*) FROM lead_tags WHERE tag LIKE 'operator:%%'") == 0)
        check("execute: plan equals execute", e1["stages"]["messages"].get("added") == m.get("would add") and
              e1["stages"]["connections"].get("added") == p1["stages"]["connections"].get("would add"))
        check("Dana's chat: Unipile's sync marker untouched",
              one(cur, "SELECT last_synced_at FROM lead_conversations WHERE id = %s", conv) == synced)
        check("Dana's chat: count from the messages", one(cur, "SELECT message_count FROM lead_conversations WHERE id = %s", conv) == 4)
        check("Dana's chat: still Unipile's chat id", one(cur, "SELECT provider_chat_id FROM lead_conversations WHERE id = %s", conv) == "unipile-chat-1")
        check("inbound/outbound by the owner's URL", one(cur, """SELECT count(*) FROM lead_messages WHERE conversation_id = %s
                                                                 AND direction = 'outbound'""", conv) == 2)
        check("connection raw_data keeps Connected On and email",
              one(cur, """SELECT count(*) FROM lead_sources WHERE raw_data ? 'Connected On' AND raw_data ? 'Email Address'
                          AND source_label LIKE '%%LinkedIn data export 2026-12-02%%'""") >= 2)
        check("invitation note kept", one(cur, """SELECT count(*) FROM lead_touches WHERE disposition = 'invitation_sent'
                                                  AND raw->>'note' = 'Hi Dana, let us connect'""") == 1)
        check("no they:replied side effects", one(cur, "SELECT count(*) FROM lead_tags WHERE tag = 'they:replied'") == 0)
        active = one(cur, "SELECT count(*) FROM assertions WHERE namespace = 'harvest' AND key = 'linkedin_archive' AND removed_at IS NULL")
        check("run recorded once, active", active == 1 and e1.get("harvest_assertion"), str(e1.get("harvest_assertion")))
        check("evidence row is counts only", one(cur, "SELECT count(*) FROM enrichment_calls WHERE api = 'linkedin_archive' AND response::text NOT LIKE '%%Hi Casey%%'") == 1)

        # -- 3. a rerun adds nothing
        mid = counts()
        e1b = run(conn, z1, execute=True)
        check("rerun adds nothing", counts() == mid, f"{mid} -> {counts()}")
        check("rerun counts", all(v.get("added") == 0 for v in e1b["stages"].values()), str(e1b["stages"]))

        # -- 3b. --include-recent brings in what the Unipile sync would otherwise fetch
        e1c = run(conn, z1, execute=True, include_recent=True)
        check("include-recent: the one newer message", e1c["stages"]["messages"].get("added") == 1, str(e1c["stages"]["messages"]))
        check("include-recent: marker still untouched", one(cur, "SELECT last_synced_at FROM lead_conversations WHERE id = %s", conv) == synced)

        # -- 4. installment 2: activity files; Connections again, later date, same content
        e2 = run(conn, z2, execute=True)
        s2 = e2["stages"]
        check("inst2: detected", e2["installment"].startswith("2"))
        check("inst2: connections already imported, no new source rows",
              s2["connections"].get("added") == 0 and s2["connections"].get("already imported (same content), nothing to add") == 3, str(s2["connections"]))
        check("inst2: messages and invitations unchanged", s2["messages"].get("added") == 0 and s2["invitations"].get("added") == 0, str(s2))
        check("inst2: posts", s2["posts"].get("added") == 1 and s2["posts"].get("shares already stored") == 1 and
              s2["posts"].get("shares with no post link or time (skipped)") == 1, str(s2["posts"]))
        check("inst2: post is the member's", one(cur, """SELECT count(*) FROM posts WHERE poster_lead_id = %s AND post_urn = %s""",
                                                owner, f"urn:li:share:{FX.P1}") == 1)
        check("inst2: comments: one placed, one kept on a placeholder", s2["comments"].get("added") == 2 and
              s2["comments"].get("comment touches new") == 1 and s2["comments"].get("comments already stored (from Unipile)") == 1 and
              s2["comments"].get("comments kept on the post for later (post not stored)") == 1, str(s2["comments"]))
        check("inst2: reactions: one placed, one kept on a placeholder", s2["reactions"].get("added") == 2 and
              s2["reactions"].get("reaction touches new") == 1 and
              s2["reactions"].get("reactions kept on the post for later (post not stored)") == 1, str(s2["reactions"]))
        PH1, PH2 = "urn:li:activity:7499999999999999999", "urn:li:activity:7499999999999999998"
        check("inst2: placeholder posts hold only their key and link",
              one(cur, """SELECT count(*) FROM posts WHERE post_urn IN (%s, %s) AND post_url LIKE '%%/feed/update/' || post_urn
                          AND poster_lead_id IS NULL AND poster_linkedin_url IS NULL AND poster_name IS NULL AND post_text IS NULL
                          AND posted_at IS NULL AND last_scraped_at IS NULL AND (raw_data->>'_placeholder')::boolean""", PH1, PH2) == 2)
        check("inst2: the kept engagements are the member's, with their text and type",
              one(cur, """SELECT count(*) FROM post_engagements pe JOIN posts p ON p.id = pe.post_id
                          WHERE pe.lead_id = %s AND pe.raw_data->>'_source' = 'linkedin_archive' AND pe.raw_data ? 'ext'
                            AND ((p.post_urn = %s AND pe.engagement_type = 'comment' AND pe.comment_text = 'On a post we never stored')
                              OR (p.post_urn = %s AND pe.engagement_type = 'reaction' AND pe.reaction_type = 'PRAISE'))""",
                  owner, PH1, PH2) == 2)
        check("inst2: engagement lands on the post author's lead",
              one(cur, """SELECT count(*) FROM lead_touches WHERE lead_id = %s AND source LIKE 'linkedin_archive:%%_made'
                          AND direction = 'outbound'""", dana) == 2)
        check("inst2: unknown file reported", "ad_targeting.csv" in e2["unknown_files"])
        check("inst2: the second run record superseded the first by default: one active, the older ones kept as history",
              one(cur, "SELECT count(*) FROM assertions WHERE namespace = 'harvest' AND key = 'linkedin_archive'") == 3 and
              one(cur, """SELECT count(*) FROM assertions WHERE namespace = 'harvest' AND key = 'linkedin_archive'
                          AND removed_at IS NULL""") == 1 and
              one(cur, """SELECT count(*) FROM assertions WHERE namespace = 'harvest' AND key = 'linkedin_archive'
                          AND removed_at IS NOT NULL AND removed_by = %s AND removed_reason LIKE 'superseded by %%'
                          AND value::jsonb ? 'counts'""", T.ASSERTED_BY) == 2 and e2.get("harvest_assertion"), str(e2["notes"]))
        mid = counts()
        run(conn, z2, execute=True)
        check("inst2 rerun adds nothing", counts() == mid, f"{mid} -> {counts()}")

        # -- 4b. a placeholder is filled by the next writer that reads the post, then --place-pending places it
        pp = pending(conn)
        check("pending plan: nothing placeable yet, both waiting",
              all(v.get("touches would add") == 0 for v in pp.values()) and
              sum(v.get("comments still waiting (post's author unknown or not a lead)", 0) +
                  v.get("reactions still waiting (post's author unknown or not a lead)", 0) for v in pp.values()) == 2, str(pp))
        import engagers_research_own as ERO
        ERO.upsert_post(cur, {"urn": PH1, "url": f"https://www.linkedin.com/feed/update/{PH1}", "text": "Dana's post, read later",
                              "author": {"name": "Dana Acme", "url": FX.DANA}, "posted_at": "2026-11-15T07:00:00+00:00"})
        check("a writer fills the placeholder in place",
              one(cur, """SELECT count(*) FROM posts WHERE post_urn = %s AND poster_linkedin_url = %s AND poster_name = 'Dana Acme'
                          AND post_text = 'Dana''s post, read later' AND posted_at IS NOT NULL""", PH1, FX.DANA) == 1 and
              one(cur, "SELECT count(*) FROM posts WHERE substring(post_urn from '[0-9]+$') = '7499999999999999999'") == 1)
        before_dana = one(cur, "SELECT count(*) FROM lead_touches WHERE lead_id = %s", dana)
        pe = pending(conn, execute=True)
        check("place-pending: the comment lands on the now-known author's lead, the reaction keeps waiting",
              sum(v.get("touches added", 0) for v in pe.values()) == 1 and
              one(cur, """SELECT count(*) FROM lead_touches WHERE lead_id = %s AND source = 'linkedin_archive:comment_made'
                          AND raw->'comment'->>'message' = 'On a post we never stored'""", dana) == 1 and
              one(cur, "SELECT count(*) FROM lead_touches WHERE lead_id = %s", dana) == before_dana + 1, str(pe))
        mid = counts()
        pe2 = pending(conn, execute=True)
        run(conn, z2, execute=True)
        check("place-pending and the archive rerun add nothing after it", counts() == mid and
              sum(v.get("touches added", 0) for v in pe2.values()) == 0, f"{mid} -> {counts()} {pe2}")


        # -- 5. a posts-only archive in a directory, with the member named by --owner-url: superseded by default
        d3 = td / "extracted3"
        FX.write_dir(d3, {"Shares.csv": FX._csv(["Date", "ShareLink", "ShareCommentary"], [
            ["2026-11-20 10:00:00", "https://www.linkedin.com/feed/update/urn:li:activity:7400000000000000777", "Later post"]])})
        e3 = run(conn, d3, execute=True, owner_url=FX.OWNER, archive_date="2026-12-04")
        check("supersede: posts-only archive from a directory", e3["stages"]["posts"].get("added") == 1, str(e3["stages"]))
        check("supersede: one active row, two in history",
              one(cur, "SELECT count(*) FROM assertions WHERE namespace = 'harvest' AND key = 'linkedin_archive' AND removed_at IS NULL") == 1 and
              one(cur, "SELECT count(*) FROM assertions WHERE namespace = 'harvest' AND key = 'linkedin_archive'") == 4)
        check("supersede: every old row says by what, and the active one is the newest",
              one(cur, """SELECT count(*) FROM assertions WHERE namespace = 'harvest' AND key = 'linkedin_archive'
                          AND removed_at IS NOT NULL AND removed_reason LIKE 'superseded by %%'""") == 3 and
              str(one(cur, "SELECT id FROM assertions WHERE namespace = 'harvest' AND key = 'linkedin_archive' AND removed_at IS NULL")) == e3["harvest_assertion"])
        # --no-supersede refuses instead, says so, and leaves the active row alone
        d4 = td / "extracted4"
        FX.write_dir(d4, {"Shares.csv": FX._csv(["Date", "ShareLink", "ShareCommentary"], [
            ["2026-11-21 10:00:00", "https://www.linkedin.com/feed/update/urn:li:activity:7400000000000000778", "Another post"]])})
        e4n = run(conn, d4, execute=True, owner_url=FX.OWNER, archive_date="2026-12-05", no_supersede=True)
        check("no-supersede: refused, said so, active row unchanged",
              e4n["stages"]["posts"].get("added") == 1 and not e4n.get("harvest_assertion") and
              one(cur, "SELECT count(*) FROM assertions WHERE namespace = 'harvest' AND key = 'linkedin_archive'") == 4 and
              str(one(cur, "SELECT id FROM assertions WHERE namespace = 'harvest' AND key = 'linkedin_archive' AND removed_at IS NULL")) == e3["harvest_assertion"] and
              any("--no-supersede" in n for n in e4n["notes"]), str(e4n["notes"]))

        # -- 4c. the member's own share fills a placeholder of the same post
        cur.execute("""INSERT INTO posts (post_urn, post_url, raw_data) VALUES (%s, %s, '{"_placeholder": true}'::jsonb)""",
                    ("urn:li:activity:7400000000000000779", "https://www.linkedin.com/feed/update/urn:li:activity:7400000000000000779"))
        d5 = td / "extracted5"
        FX.write_dir(d5, {"Shares.csv": FX._csv(["Date", "ShareLink", "ShareCommentary"], [
            ["2026-11-22 10:00:00", "https://www.linkedin.com/feed/update/urn:li:activity:7400000000000000779", "My own post"]])})
        e5 = run(conn, d5, execute=True, owner_url=FX.OWNER, archive_date="2026-12-04")
        check("own share fills its placeholder", e5["stages"]["posts"].get("added") == 1 and
              one(cur, """SELECT count(*) FROM posts WHERE post_urn = 'urn:li:activity:7400000000000000779' AND poster_lead_id = %s
                          AND post_text = 'My own post'""", owner) == 1, str(e5["stages"]))

        # -- 4d. a stored post that is not a placeholder is never rewritten by the member's share, even with no author
        cur.execute("""INSERT INTO posts (post_urn, post_url, raw_data) VALUES (%s, %s, '{"vendor": "payload"}'::jsonb)""",
                    ("urn:li:activity:7400000000000000780", "https://www.linkedin.com/feed/update/urn:li:activity:7400000000000000780"))
        d6 = td / "extracted6"
        FX.write_dir(d6, {"Shares.csv": FX._csv(["Date", "ShareLink", "ShareCommentary"], [
            ["2026-11-23 10:00:00", "https://www.linkedin.com/feed/update/urn:li:activity:7400000000000000780", "Not mine to write"]])})
        cur.execute("SAVEPOINT notplaceholder")
        try:
            run(conn, d6, execute=True, owner_url=FX.OWNER, archive_date="2026-12-04")
            refused = False
        except RuntimeError:
            refused = True
        cur.execute("ROLLBACK TO SAVEPOINT notplaceholder")
        check("a stored post that is not a placeholder is refused, not rewritten", refused and
              one(cur, """SELECT count(*) FROM posts WHERE post_urn = 'urn:li:activity:7400000000000000780'
                          AND raw_data->>'vendor' = 'payload' AND poster_lead_id IS NULL AND post_text IS NULL""") == 1)

        # -- 6. the member is not their own connection, and has no operator yet
        cur.execute("DELETE FROM lead_touches"); cur.execute("DELETE FROM lead_messages"); cur.execute("DELETE FROM lead_conversations")
        cur.execute("DELETE FROM outbound_operators")
        try:
            run(conn, z1, execute=False)
            check("no operator is refused", False)
        except SystemExit as e:
            check("no operator is refused, with the way out", "--create-operator" in str(e), str(e))
        e4 = run(conn, z1, execute=True, create_operator="Casey Northwind", skip=["connections"])
        check("create-operator: inactive operator", one(cur, """SELECT count(*) FROM outbound_operators
                                                                WHERE is_active = false AND unipile_account_id LIKE 'linkedin_archive:%%'""") == 1)
        check("create-operator: messages imported with no Unipile chat", one(cur, "SELECT count(*) FROM lead_messages") == 9 and
              one(cur, "SELECT count(*) FROM lead_conversations WHERE provider_chat_id LIKE 'linkedin_archive:%%'") == 3, str(e4["stages"]["messages"]))

    # -- 7. --no-create-leads: nobody is made a lead, the people already in leads are imported as before
    with tempfile.TemporaryDirectory() as td2:
        z = Path(td2) / "Basic_LinkedInDataExport_12-02-2026.zip.zip"
        FX.write_zip(z, FX.installment1_files())
        cur.execute("SAVEPOINT nocreate")
        before = counts()
        o = run(conn, z, execute=True, create_leads=False, skip=["connections"])
        check("no-create-leads: no lead or source row added", counts()["leads"] == before["leads"] and
              counts()["lead_sources"] == before["lead_sources"] and
              not any(k.startswith("leads created") for st in o["stages"].values() for k in st), str(o["stages"]))
        cur.execute("ROLLBACK TO SAVEPOINT nocreate")

    real.rollback()
    real.close()
    if FAILS:
        print(f"FAIL ({len(FAILS)} of {TOTAL})")
        for f in FAILS:
            print("  -", f)
        return 1
    print(f"import_linkedin_archive: {TOTAL} checks passed (rolled back)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
