#!/usr/bin/env python3
"""Tests for import_linkedin_archive.py that need no database, plus the SYNTHETIC archive fixtures
scripts/check_import_linkedin_archive.py uses against one. Every name here is invented (Northwind,
Acme, Dana, Parker ...); no real person or client appears in this file.

  python3 tools/test_import_linkedin_archive.py
"""
from __future__ import annotations

import csv
import io
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import import_linkedin_archive as T  # noqa: E402

LI = "https://www.linkedin.com/in/"
OWNER = LI + "casey-northwind"
DANA, PARKER, ROBIN, STRANGER = LI + "dana-acme", LI + "parker-acme", LI + "robin-acme", LI + "sam-nobody"
QUINN, SPAMMER = LI + "quinn-invitee", LI + "spam-sender"      # an invitee who never wrote; a sender who is only in SPAM
NAMES = {STRANGER: "Sam Nobody", QUINN: "Quinn Invitee", SPAMMER: "Spam Sender"}
P1, P2, P3 = "7400000000000000001", "7400000000000000002", "7400000000000000003"
C1 = "7400000000000000099"

MSG_HEADER = ["CONVERSATION ID", "CONVERSATION TITLE", "FROM", "SENDER PROFILE URL", "TO", "RECIPIENT PROFILE URLS", "DATE",
              "SUBJECT", "CONTENT", "FOLDER", "ATTACHMENTS", "IS MESSAGE DRAFT", "IS CONVERSATION DRAFT"]
INV_HEADER = ["From", "To", "Sent At", "Message", "Direction", "inviterProfileUrl", "inviteeProfileUrl"]


def _csv(header, rows, preamble=None) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    if preamble:
        w.writerow([preamble])
        w.writerow([])
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue()


def msg(conv, who, when, text, to=None, folder="INBOX", draft="No"):
    sender, other = who
    return [conv, "", NAMES.get(sender, "A"), sender, "B", to or other, when, "", text, folder, "", draft, "No"]


def installment1_files() -> dict[str, str]:
    conn_rows = [
        ["Dana", "Acme", DANA, "dana@acme.example", "Acme Corp", "VP Sales", "02 Dec 2026"],
        ["Parker", "Acme", PARKER, "", "Northwind Labs", "Engineer", "01 Dec 2026"],
        ["Robin", "Acme", ROBIN, "", "Acme Corp", "Analyst", "30 Nov 2026"],
        ["Nobody", "NoUrl", "", "", "Acme Corp", "Ghost", "29 Nov 2026"],
    ]
    pair_d = (DANA, OWNER)      # (sender, other) pairs
    msgs = [
        msg("c-dana", (DANA, OWNER), "2026-11-01 10:00:00 UTC", "Hi Casey, quick question"),
        msg("c-dana", (OWNER, DANA), "2026-11-01 10:05:00 UTC", "Sure, go ahead"),
        msg("c-dana", (OWNER, DANA), "2026-11-01 10:05:00 UTC", "Sure, go ahead"),          # sent twice in one second
        msg("c-dana", (DANA, OWNER), "2026-11-02 09:00:00 UTC", "Thanks for the update on the northwind proposal, talk soon", folder="ARCHIVE"),
        msg("c-dana", (OWNER, DANA), "2026-11-03 09:00:00 UTC", "unsent text", draft="Yes"),
        msg("c-dana", (DANA, OWNER), "2026-12-02 12:00:00 UTC", "after the last sync"),
        msg("c-parker", (OWNER, PARKER), "2026-11-05 12:00:00 UTC", "Welcome Parker"),
        msg("c-sam", (STRANGER, OWNER), "2026-11-06 12:00:00 UTC", "hello"),
        msg("c-sam", (STRANGER, OWNER), "2026-11-06 12:01:00 UTC", "hello again"),
        msg("c-sam", (OWNER, STRANGER), "2026-11-06 12:02:00 UTC", "who is this"),
        msg("c-group", (DANA, OWNER), "2026-11-07 12:00:00 UTC", "group hi", to=OWNER + "," + PARKER),
        msg("c-spam", (ROBIN, OWNER), "2026-11-08 12:00:00 UTC", "buy now", folder="SPAM"),
        msg("c-spam2", (SPAMMER, OWNER), "2026-11-08 13:00:00 UTC", "win a prize", folder="SPAM"),
        msg("c-sponsor", ("", OWNER), "2026-11-09 12:00:00 UTC", "sponsored"),
    ]
    inv = [
        ["Casey", "Dana", "11/20/26, 4:30 PM", "Hi Dana, let us connect", "OUTGOING", OWNER, DANA],
        ["Parker", "Casey", "11/21/26, 9:05 AM", "", "INCOMING", PARKER, OWNER],
        ["Casey", "Sam", "11/22/26, 9:05 AM", "", "OUTGOING", OWNER, STRANGER],
        ["Quinn Invitee", "Casey", "11/23/26, 9:05 AM", "", "INCOMING", QUINN, OWNER],
    ]
    return {
        "Connections.csv": _csv(["First Name", "Last Name", "URL", "Email Address", "Company", "Position", "Connected On"],
                                conn_rows, preamble="Notes:\n\"When exporting your connection data, some emails are missing.\""),
        "messages.csv": _csv(MSG_HEADER, msgs),
        "Invitations.csv": _csv(INV_HEADER, inv),
        "Company Follows.csv": _csv(["Organization", "Followed On"], [["Acme Corp", "01 Jan 2026"]]),
        "Skills.csv": "Name\nSelling\nListening\n",
        "Verifications/Verifications.csv": _csv(["Verification type"], [["x"]]),
    }


def installment2_files() -> dict[str, str]:
    files = dict(installment1_files())
    files["Shares.csv"] = _csv(["Date", "ShareLink", "ShareCommentary", "SharedUrl", "MediaUrl", "Visibility"], [
        ["2026-11-10 14:00:00", f"https://www.linkedin.com/feed/update/urn:li:share:{P1}", "A post about northwind", "", "", "MEMBER_NETWORK"],
        ["2026-11-11 14:00:00", f"https://www.linkedin.com/feed/update/urn:li:ugcPost:{P2}", "A post already stored", "", "", "MEMBER_NETWORK"],
        ["2026-11-12 14:00:00", "https://example.com/not-a-post", "no link", "", "", ""],
    ])
    files["Comments.csv"] = _csv(["Date", "Link", "Message"], [
        ["2026-11-13 08:00:00", f"https://www.linkedin.com/feed/update/urn:li:activity:{P3}?commentUrn=urn%3Ali%3Acomment%3A%28activity%3A{P3}%2C{C1}%29", "Nice one"],
        ["2026-11-14 08:00:00", f"https://www.linkedin.com/feed/update/urn:li:activity:{P3}?commentUrn=urn%3Ali%3Acomment%3A%28activity%3A{P3}%2C7400000000000000100%29", "Already in Unipile"],
        ["2026-11-15 08:00:00", "https://www.linkedin.com/feed/update/urn:li:activity:7499999999999999999", "On a post we never stored"],
    ])
    files["Reactions.csv"] = _csv(["Date", "Type", "Link"], [
        ["2026-11-16 08:00:00", "LIKE", f"https://www.linkedin.com/feed/update/urn:li:activity:{P3}"],
        ["2026-11-17 08:00:00", "PRAISE", "https://www.linkedin.com/feed/update/urn:li:activity:7499999999999999998"],
    ])
    files["Ad_Targeting.csv"] = _csv(["Date", "Link"], [["2026-11-01", "x"]])        # a file we have no reader for
    return files


def write_zip(path: Path, files: dict[str, str]):
    with zipfile.ZipFile(path, "w") as z:
        for n, text in files.items():
            z.writestr(n, text)


def write_dir(path: Path, files: dict[str, str]):
    for n, text in files.items():
        p = path / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


# -- the tests ------------------------------------------------------------------------------------------

FAILS: list[str] = []


def check(name: str, cond, detail=""):
    if not cond:
        FAILS.append(f"{name} {detail}")


def main() -> int:
    # timestamps
    check("utc date", T.parse_when("2026-12-02 12:43:45 UTC") == datetime(2026, 12, 2, 12, 43, 45, tzinfo=timezone.utc))
    check("invitation date", T.parse_when("12/1/26, 4:30 PM") == datetime(2026, 12, 1, 16, 30, tzinfo=timezone.utc))
    check("connected on", T.parse_when("02 Dec 2026") == datetime(2026, 12, 2, tzinfo=timezone.utc))
    check("garbage date", T.parse_when("soon") is None)
    check("blank date", T.parse_when("") is None)

    # post and comment ids, in the shapes LinkedIn uses
    check("share urn", T.post_ref(f"https://www.linkedin.com/feed/update/urn:li:share:{P1}/") == ("share", P1))
    check("encoded urn", T.post_ref(f"https://x/feed/update/urn%3Ali%3AugcPost%3A{P2}") == ("ugcPost", P2))
    check("slug form", T.post_ref(f"https://www.linkedin.com/posts/casey_text-activity-{P3}-abcd") == ("activity", P3))
    check("no post", T.post_ref("https://example.com/x") is None)
    link = f"https://www.linkedin.com/feed/update/urn:li:activity:{P3}?commentUrn=urn%3Ali%3Acomment%3A%28activity%3A{P3}%2C{C1}%29"
    check("comment ids", T.comment_ids(link) == (P3, C1))
    reply = link + f"&replyUrn=urn%3Ali%3Acomment%3A%28activity%3A{P3}%2C7400000000000000555%29"
    check("reply id wins", T.comment_ids(reply) == (P3, "7400000000000000555"))

    # the archive date: --archive-date wins
    check("override", T.archive_date(Path("x.zip"), "2026-12-03") == (datetime(2026, 12, 3).date(), "--archive-date"))

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        z1, z2, d2, nested = td / "Basic_LinkedInDataExport_12-02-2026.zip.zip", td / "Complete_LinkedInDataExport_12-03-2026.zip", td / "extracted", td / "outer.zip"
        write_zip(z1, installment1_files())
        write_zip(z2, installment2_files())
        write_dir(d2, installment2_files())
        with zipfile.ZipFile(nested, "w") as z:
            z.write(z2, "inner.zip")
        check("date from name (file)", T.archive_date(z1, None) == (datetime(2026, 12, 2).date(), "file name"))
        check("date from name (complete)", T.archive_date(z2, None)[0].isoformat() == "2026-12-03")

        c1 = T.Contents(T.Archive(z1))
        check("installment 1", c1.installment.startswith("1"), c1.installment)
        check("tables 1", set(c1.tables) == {"connections", "messages", "invitations"}, str(set(c1.tables)))
        rows, cols = c1.tables["connections"]
        check("preamble skipped, header found", len(rows) == 4 and cols["url"] == "URL", f"{len(rows)} {cols}")
        check("raw headers kept", "Connected On" in rows[0] and "Email Address" in rows[0])
        check("read not imported", c1.not_imported == {"company follows.csv": 1, "skills.csv": 2}, str(c1.not_imported))
        check("unknown reported", c1.unknown == ["verifications.csv"], str(c1.unknown))

        for label, src in (("zip", z2), ("dir", d2), ("nested zip", nested)):
            c2 = T.Contents(T.Archive(src))
            check(f"installment 2 ({label})", c2.installment.startswith("2"), c2.installment)
            check(f"tables 2 ({label})", {"posts", "comments", "reactions", "messages"} <= set(c2.tables), str(set(c2.tables)))
            check(f"unknown files named ({label})", "ad_targeting.csv" in c2.unknown, str(c2.unknown))

        # tolerant of a header it has not seen before: extra columns, other case, a BOM
        odd = ("﻿" + _csv(["date", "REACTION TYPE", "LINK", "Something New"], [["2026-11-16 08:00:00", "LIKE", "x", "y"]])).encode("utf-8")
        t = T.read_table(odd, T.H_REACT, T.REQUIRED["reactions"])
        check("tolerant header", t is not None and t[1]["type"] == "REACTION TYPE" and len(t[0]) == 1)
        check("wrong file refused", T.read_table(b"a,b\n1,2\n", T.H_REACT, T.REQUIRED["reactions"]) is None)

        # whose archive it is: the sender in most conversations
        mrows, mcols = c1.tables["messages"]
        irows, icols = c1.tables["invitations"]
        check("owner from messages", T.detect_owner(mrows, mcols, irows, icols) == OWNER)
        check("owner from invitations", T.detect_owner([], {}, irows, icols) == OWNER)

    if FAILS:
        print("FAIL")
        for f in FAILS:
            print("  -", f)
        return 1
    print("import_linkedin_archive: all offline checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
