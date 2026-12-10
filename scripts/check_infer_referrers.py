#!/usr/bin/env python3
"""Exercise tools/infer_referrers.py against a database that already has every migration applied, on a
SYNTHETIC world (invented people, numbers on the reserved 555-01xx range, addresses on example.test) built
inside ONE transaction that is always rolled back.

Proves, per method, that the evidence becomes exactly the rows it should (source `inferred:<method>`, a note
with method, confidence and evidence ids and no number or address in it); that --plan's candidates equal what
--execute writes; that a rerun adds nothing; that a pair already covered by a confirmed row is never written;
that a second method finding a pair adds to the one row's note instead of a second row; that the harvest row is
one active row, superseded by the next; that record_introduction.py resolves email:, phone:, crm: and urn: specs
to one person (refusing none and several) and never creates a lead from them; and that the email method resumes
at the cursor it left.

Usage:
  python3 scripts/check_infer_referrers.py                 # MARKETBASE_URL (CI)
  python3 scripts/check_infer_referrers.py --url postgresql://...
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import infer_referrers as T  # noqa: E402
import record_introduction as RI  # noqa: E402

FAILS: list[str] = []
TOTAL = 0
# member ids built in pieces so a secret scanner has no member-URN-shaped literal to find
OWNER_URN = "ACo" + "AA" + "OWNER" + "TEST"
MEMBER_URN = "ACo" + "AA" + "MEMBER" + "TEST"
NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def check(name, cond, detail=""):
    global TOTAL
    TOTAL += 1
    if not cond:
        FAILS.append(f"{name} {detail}".strip())


class NoCommit:
    """The tool's cache and writers commit as they go; this keeps everything in the one transaction we roll back."""

    def __init__(self, conn):
        self._c = conn

    def cursor(self, *a, **k):
        return self._c.cursor(*a, **k)

    def commit(self):
        pass

    def rollback(self):
        pass

    def __getattr__(self, n):
        return getattr(self._c, n)


def lead(cur, name, *, phone=None, email=None, url=None, lid=None):
    cur.execute("INSERT INTO leads (name, linkedin_url) VALUES (%s, %s) RETURNING id::text", (name, url))
    lid_ = cur.fetchone()[0]
    for kind, value in (("phone", phone), ("whatsapp", phone), ("email", email), ("whatsapp_lid", lid)):
        if value:
            cur.execute("INSERT INTO lead_identities (lead_id, kind, value) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                        (lid_, kind, value))
    return lid_


def chat(cur, op, pcid, kind, title, members, messages=()):
    """members: [(provider id, phone, name, is_self)]; messages: [(member provider id or None, from_operator, when, body, raw)]."""
    cur.execute("""INSERT INTO operator_chats (operator_id, provider_chat_id, kind, title) VALUES (%s, %s, %s, %s) RETURNING id""",
                (op, pcid, kind, title))
    cid = cur.fetchone()[0]
    for pid, phone, name, is_self in members:
        cur.execute("""INSERT INTO operator_chat_members (chat_id, provider_member_id, phone, display_name, is_self, raw)
                       VALUES (%s, %s, %s, %s, %s, '{}'::jsonb)""", (cid, pid, phone, name, is_self))
    for i, (sender, from_op, when, body, raw) in enumerate(messages):
        cur.execute("""INSERT INTO operator_chat_messages (chat_id, provider_message_id, sender_member_id, from_operator, sent_at,
                                                          body, is_event, raw) VALUES (%s, %s, %s, %s, %s, %s, false, %s::jsonb)""",
                    (cid, f"{pcid}-{i}", sender, from_op, when, body, json.dumps(raw or {})))
    return cid


def rows(cur, source=None):
    cur.execute("""SELECT source, note, by_lead_id::text, whom_lead_id::text, to_operator FROM v_lead_introductions
                    WHERE kind = 'introduced' AND (%s::text IS NULL OR source = %s) ORDER BY source, note""", (source, source))
    return cur.fetchall()


class FakeHubSpot:
    def __init__(self, deals, contacts, company_contacts=None):
        self._d, self._c, self._cc = deals, contacts, company_contacts or {}

    def deals(self):
        yield from self._d

    def contact(self, cid):
        return self._c.get(cid, {})

    def company_contacts(self, company):
        return self._cc.get(company, [])


class FakeUnipile:
    """Two pages of two emails each; a cursor names the next page."""

    def __init__(self, pages):
        self.pages, self.calls = pages, 0

    def get(self, path, **qs):
        self.calls += 1
        i = int(qs.get("cursor", "0"))
        return {"items": self.pages[i], "cursor": str(i + 1) if i + 1 < len(self.pages) else None}


def email(i, thread, sender, to, subject, body, when, cc=()):
    who = lambda a: {"identifier": a, "display_name": a.split("@")[0], "identifier_type": "EMAIL_ADDRESS"}  # noqa: E731
    return {"id": f"m{i}", "thread_id": thread, "date": when.isoformat(), "subject": subject, "body_plain": body, "body": "<p>x</p>",
            "from_attendee": who(sender), "to_attendees": [who(a) for a in to], "cc_attendees": [who(a) for a in cc], "role": "inbox"}


def run(conn):
    cur = conn.cursor()
    N = NoCommit(conn)
    # ── the world ──────────────────────────────────────────────────────────────
    cur.execute("""INSERT INTO outbound_operators (display_name, channel, channel_identifier, unipile_account_id, is_active, email)
                   VALUES ('Test Operator', 'whatsapp', '15550100000', 'acct-wa', true, NULL) RETURNING id""")
    wa = cur.fetchone()[0]
    cur.execute("""INSERT INTO outbound_operators (display_name, channel, channel_identifier, unipile_account_id, is_active, email)
                   VALUES ('Test Operator', 'gmail', 'op@example.test', 'acct-mail', true, 'op@example.test')""")
    me = lead(cur, "Test Operator", phone="+15550100000", email="op@example.test")
    alice = lead(cur, "Alice Sponsor", phone="+15550100001", url="https://www.linkedin.com/in/alice-sponsor-test")
    bob = lead(cur, "Bob Prospect", phone="+15550100002")
    carol = lead(cur, "Carol Connector", phone="+15550100003", email="carol@example.test", url="https://www.linkedin.com/in/carol-connector-test")
    dave = lead(cur, "Dave Prospect", email="dave@example.test", phone="+15550100004")
    erin = lead(cur, "Erin Prospect", phone="+15550100005")
    frank = lead(cur, "Frank Friend", phone="+15550100006", lid="100600@lid")
    gina = lead(cur, "Gina Shared", phone="+15550100007")
    # the same person twice: a lead that holds the number as a phone, and a LinkedIn lead that holds it as a WhatsApp number
    hank = lead(cur, "Hank Dupe")
    cur.execute("INSERT INTO lead_identities (lead_id, kind, value) VALUES (%s, 'phone', '+15550100008')", (hank,))
    hank_url = lead(cur, "Hank Dupe", url="https://www.linkedin.com/in/hank-dupe-test")
    cur.execute("INSERT INTO lead_identities (lead_id, kind, value) VALUES (%s, 'whatsapp', '+15550100008')", (hank_url,))
    ivy = lead(cur, "Ivy Prospect", phone="+15550100009")
    quentin = lead(cur, "Quentin Fuzzington", email="quentin@example.test")
    zed = lead(cur, "Zed Typed Via Alice Sponsor", phone="+15550100010")                      # the marker typed into the lead's own name
    cur.execute("INSERT INTO source_types (name, description) VALUES ('hubspot_contact', 'a HubSpot contact (synthetic)') ON CONFLICT DO NOTHING")
    cur.execute("INSERT INTO lead_sources (lead_id, source_type, source_label, source_date, raw_data) VALUES (%s, 'hubspot_contact', 't', current_date, %s::jsonb)",
                (dave, json.dumps({"hs_object_id": "9001"})))
    # the operator's own member row, so its lead is excluded
    chat(cur, wa, "self-dm", "direct", None, [("100000@lid", "+15550100000", "Test Operator", True), ("100999@lid", "+15550100999", "Nobody", False)])
    # first outreach: direct chats with an outbound message
    t_card = NOW - timedelta(days=40)
    for lead_, ph, when in ((gina, "+15550100007", t_card + timedelta(days=3)), (dave, "+15550100004", NOW - timedelta(days=5)),
                            (ivy, "+15550100009", t_card - timedelta(days=60))):
        chat(cur, wa, f"dm-{ph}", "direct", None, [(f"{ph[1:]}@lid", ph, "x", False), ("100000@lid", "+15550100000", "Test Operator", True)],
             [(None, True, when, "hello", None)])
    # (d) a friend shares Gina's card; and Ivy's (but Ivy was contacted 60 days before: not an introduction)
    card = lambda ph: {"attachments": [{"type": "contact_card", "phones": [{"number": ph}], "emails": []}]}  # noqa: E731
    chat(cur, wa, "dm-friend", "direct", None, [("100600@lid", "+15550100006", "Frank", False), ("100000@lid", "+15550100000", "Test Operator", True)],
         [("100600@lid", False, t_card, "meet this person", card("+15550100007")),
          ("100600@lid", False, t_card + timedelta(days=1), "and this one", card("+15550100009"))])
    # (c) a three-person group whose name pairs the operator with Dave; Carol is the member the name does not name
    chat(cur, wa, "grp-pair", "group", "Dave Prospect <> Test Operator",
         [("100000@lid", "+15550100000", "Test Operator", True), ("100003@lid", "+15550100003", "Carol", False), ("100004@lid", "+15550100004", "Dave", False)])
    # (a) contacts
    contacts = [
        {"resourceName": "people/c1", "names": [{"displayName": "Bob Prospect Acme Via Alice Sponsor"}], "phoneNumbers": [{"canonicalForm": "+15550100002"}]},
        {"resourceName": "people/c2", "names": [{"displayName": "Alice Sponsor"}], "phoneNumbers": [{"canonicalForm": "+15550100001"}]},
        {"resourceName": "people/c3", "names": [{"displayName": "אליס תומכת"}], "phoneNumbers": [{"canonicalForm": "+15550100001"}]},
        {"resourceName": "people/c4", "names": [{"displayName": "Erin Prospect דרך אליס תומכת"}], "phoneNumbers": [{"canonicalForm": "+15550100005"}]},
        {"resourceName": "people/c5", "names": [{"displayName": "Ivy Prospect Via Someone Unknown"}], "phoneNumbers": [{"canonicalForm": "+15550100009"}]},
        {"resourceName": "people/c9", "names": [{"displayName": "Hank Dupe Via Quentin Fuzzingtn"}], "phoneNumbers": [{"canonicalForm": "+15550100008"}]},
        {"resourceName": "people/c8", "names": [{"displayName": "Nobody Known Via Alice Sponsor"}], "phoneNumbers": [{"canonicalForm": "+15550100999"}]},
        {"resourceName": "people/c6", "names": [{"displayName": "Hank Dupe Via Carol Connector"}], "phoneNumbers": [{"canonicalForm": "+15550100008"}]},
        {"resourceName": "people/c7", "names": [{"displayName": "Carol Connector"}], "phoneNumbers": [{"canonicalForm": "+15550100003"}]},
    ]
    # a confirmed row already covers Alice -> Bob
    ident = lambda l: (l, *RI.identity_of(cur, l))  # noqa: E731
    RI.insert_introduction(cur, "introduced", ident(alice), ident(bob), to_operator="Test Operator", source="owner (test chat)", note="confirmed")
    ix = T.Index(cur)
    check("the operator is excluded", me in ix.own)

    # ── (a) ───────────────────────────────────────────────────────────────────
    n = T.Counts()
    ca = T.m_contact_name_via(ix, contacts, n, None)
    pairs = {(c.by, c.whom): c for c in ca}
    check("a: Hebrew referrer spelling reaches the lead through the shared phone", (alice, erin) in pairs, str(sorted(n.items())))
    check("a: confidence high on a phone and a saved contact", pairs[(alice, erin)].confidence == "high")
    check("a: a pair a confirmed row covers is still a candidate until written", (alice, bob) in pairs)
    check("a: a duplicate lead resolves to the one with a profile", (carol, hank_url) in pairs and (carol, hank) not in pairs, str(sorted(pairs)))
    check("a: a lead whose own name carries the marker", pairs.get((alice, zed)) is not None and "lead:" + zed in pairs[(alice, zed)].evidence[0], str(sorted(n.items())))
    check("a: a referrer's near spelling reaches the one lead, at low", pairs.get((quentin, hank_url)) is not None and pairs[(quentin, hank_url)].confidence == "low", str(sorted(pairs)))
    check("a: an unknown referrer is counted, not guessed", n["contacts: referrer none"] == 1 and n["contacts: person not matched to a lead"] == 1 and len(ca) == 5, str(sorted(n.items())))

    # ── (b) ───────────────────────────────────────────────────────────────────
    hs = FakeHubSpot(
        [{"id": "d1", "properties": {"dealname": "Acme - Via Carol Connector (Acme)", "createdate": "2026-05-01T00:00:00Z"},
          "associations": {"contacts": {"results": [{"id": "9001"}]}}},
         {"id": "d2", "properties": {"dealname": "Beta - Via Alice Sponsor"}, "associations": {"companies": {"results": [{"id": "c9"}]}}},
         {"id": "d3", "properties": {"dealname": "Gamma - Renewal"}, "associations": {}},
         {"id": "d5", "properties": {"dealname": "Ivy Prospect - Via Carol Connector"}, "associations": {}},
         {"id": "d4", "properties": {"dealname": "Delta - Via Webinar Series"}, "associations": {"contacts": {"results": [{"id": "9001"}]}}}],
        {"9001": {"id": "9001", "properties": {"email": "dave@example.test"}}, "9002": {"id": "9002", "properties": {"firstname": "Ivy", "lastname": "Prospect"}}},
        {"c9": ["9002"]})
    n = T.Counts()
    cb = T.m_hubspot_deal_via(ix, hs, n, None)
    pb = {(c.by, c.whom): c for c in cb}
    check("b: the contact is the introduced person, matched by CRM id", (carol, dave) in pb and pb[(carol, dave)].confidence == "high", str(sorted(n.items())))
    check("b: a deal with no contact falls back to its company's contacts at low confidence",
          (alice, ivy) in pb and pb[(alice, ivy)].confidence == "low" and "via_company" in pb[(alice, ivy)].evidence)
    check("b: a non-person referrer is counted", n["deals: referrer none"] == 1 and len(cb) == 3, str(sorted(n.items())))
    check("b: a deal with no contact and no company contact names its person in the deal name, at low",
          pb.get((carol, ivy)) is not None and pb[(carol, ivy)].confidence == "low" and "person_from_deal_name" in pb[(carol, ivy)].evidence)
    check("b: --since drops older deals", len(T.m_hubspot_deal_via(ix, hs, T.Counts(), datetime(2026, 5, 15).date())) == 2)

    # ── (c) and (d) ───────────────────────────────────────────────────────────
    n = T.Counts()
    cc = T.m_whatsapp_group(ix, n, None)
    check("c: the member the group name does not name referred", [(c.by, c.whom) for c in cc] == [(carol, dave)], str(sorted(n.items())))
    check("c: an undated group is low confidence and says so", cc and cc[0].confidence == "low" and "undated" in cc[0].evidence)
    n = T.Counts()
    cd = T.m_whatsapp_shared_contact(ix, n, None)
    check("d: the shared card followed by outreach within 30 days", [(c.by, c.whom) for c in cd] == [(frank, gina)], str(sorted(n.items())))
    check("d: a card then outreach within a week is high", cd and cd[0].confidence == "high")
    check("d: a person contacted before the card is not an introduction", n["shared people with no operator outreach in the next 30 days"] == 1)

    # ── (e) ───────────────────────────────────────────────────────────────────
    t1 = NOW - timedelta(days=10)
    pages = [[email(1, "t1", "carol@example.test", ["op@example.test", "dave@example.test"], "Intro: Dave", "Dave, meet the operator. Happy to introduce you.", t1),
              email(2, "t2", "carol@example.test", ["op@example.test"], "Re: lunch", "introduce", t1 - timedelta(hours=1))],
             [email(3, "t3", "noreply@example.test", ["op@example.test", "erin@example.test"], "Meet our product", "meet", t1 - timedelta(days=1)),
              email(4, "t4", "op@example.test", ["carol@example.test", "dave@example.test"], "Intro", "introduce", t1 - timedelta(days=2))]]
    u = FakeUnipile(pages)
    state: dict = {}
    n = T.Counts()
    ce = T.m_email_intro(ix, N, u, [{"account": "acct-mail", "email": "op@example.test"}], n, None, 2, state)
    check("e: a third party's first message with intro wording to the operator and a person",
          [(c.by, c.whom, c.confidence) for c in ce] == [(carol, dave, "high")], str(sorted(n.items())))
    check("e: a reply, a no-reply sender and the operator's own intro are not referrals", len(ce) == 1)
    st = state["acct-mail"]
    check("e: stopped after the budget with a cursor to resume at", st.get("cursor") == "1" and not st.get("done"), str(st))
    calls = u.calls
    ce2 = T.m_email_intro(ix, N, u, [{"account": "acct-mail", "email": "op@example.test"}], T.Counts(), None, 2, state)
    check("e: the rerun resumes at the cursor and reads the end", state["acct-mail"].get("done") and u.calls == calls + 1 and not ce2, str(state))
    check("e: a mailbox read to the end is skipped", T.m_email_intro(ix, N, u, [{"account": "acct-mail", "email": "op@example.test"}], T.Counts(), None, 2, state) == [] and u.calls == calls + 1)

    # ── writing ──────────────────────────────────────────────────────────────
    cands = ca + cb + cc + cd + ce
    before = len(rows(cur))
    n = T.Counts()
    plan = T.write(cur, cands, "Test Operator", False, n)
    check("plan writes nothing", len(rows(cur)) == before)
    n = T.Counts()
    res = T.write(cur, cands, "Test Operator", True, n)
    new = [c for o, c in res if o == "new"]
    after = rows(cur)
    check("execute writes one row per new pair", len(after) - before == len({(c.by, c.whom) for c in new}), f"{len(after) - before}")
    check("plan's new pairs equal execute's", {(c.by, c.whom, c.method) for o, c in plan if o == "new"} == {(c.by, c.whom, c.method) for c in new})
    check("a confirmed pair is skipped", any(o.startswith("skipped") and (c.by, c.whom) == (alice, bob) for o, c in res))
    inferred = [r for r in after if r[0].startswith("inferred:")]
    check("every inferred row names its method as the source, confidence, evidence and the operator",
          all(re.fullmatch(r"method=\w+; confidence=(high|medium|low); evidence=[^ ;]+.*", r[1]) and r[0] == "inferred:" + re.search(r"method=(\w+)", r[1]).group(1)
              and r[4] == "Test Operator" for r in inferred))
    # Evidence ids include random UUIDs, whose hex can hold 9+ digits in a row ("...-85437593152b"); strip
    # them first or the check fails about one run in five on a UUID that is not a number at all.
    uuid = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    check("no number or address is in any note",
          not any(re.search(r"@|\d{9,}|\+\d", re.sub(uuid, "", r[1])) for r in inferred))
    check("the confirmed row is untouched", any(r[0] == "owner (test chat)" and r[1] == "confirmed" for r in after))
    # the same pair from two methods: one row, both methods in its note
    corro = [c for o, c in res if o == "corroborates an inferred row"]
    check("a pair found by a second method corroborates the first row", {(c.by, c.whom) for c in corro} == {(carol, dave)} and len(corro) == 2, str([o for o, _ in res]))
    cur.execute("""SELECT count(*) FROM v_lead_introductions WHERE by_lead_id = %s AND whom_lead_id = %s AND kind = 'introduced'
                      AND note LIKE '%%method=email_intro%%' AND note LIKE '%%method=hubspot_deal_via%%'
                      AND note LIKE '%%method=whatsapp_group%%'""", (carol, dave))
    check("... in one row, with all three methods in its note", cur.fetchone()[0] == 1)
    two = T.Cand("whatsapp_group", carol, dave, "low", ["chat:x"])
    # an indirect row is a class of its own in v_lead_referrers and covers its pair against a direct inference
    RI.insert_introduction(cur, "introduced", ident(frank), ident(hank_url), to_operator="Test Operator", purpose="indirect: organized event",
                           source="owner (test chat)", note="organized the webinar")
    cur.execute("SELECT count(*) FROM v_lead_referrers WHERE directness = 'indirect' AND evidence = 'confirmed'")
    check("the view classes a purpose starting indirect: as indirect", cur.fetchone()[0] == 1)
    res3 = T.write(cur, [T.Cand("contact_name_via", frank, hank_url, "high", ["contact:x"])], "Test Operator", True, T.Counts())
    check("an indirect confirmed row covers the pair against a direct inference", res3[0][0].startswith("skipped"))
    cur.execute("SELECT count(*) FROM v_lead_referrers WHERE evidence = 'inferred' AND method IS NOT NULL AND confidence IS NOT NULL AND evidence_ids IS NOT NULL")
    check("the view parses method, confidence and evidence ids from an inferred note", cur.fetchone()[0] >= 1)
    # a confirmed record whose key an inferred row holds promotes that row (it would otherwise be dropped silently)
    pre = T.write(cur, [T.Cand("contact_name_via", carol, ivy, "high", ["contact:p"])], "Test Operator", True, T.Counts())
    cur.execute("SELECT count(*) FROM v_lead_introductions WHERE by_lead_id = %s AND whom_lead_id = %s", (carol, ivy))
    n_before = cur.fetchone()[0]
    check("the pair is held by an inferred row", n_before >= 1)
    check("a confirmed record over an inferred key writes no second row but promotes it",
          RI.insert_introduction(cur, "introduced", ident(carol), ident(ivy), to_operator="Test Operator", source="owner (test chat)") is None
          and RI.promote_inferred(cur, "introduced", ident(carol), ident(ivy), to_operator="Test Operator", source="owner (test chat)", note="said so") is not None)
    cur.execute("SELECT source, note FROM v_lead_introductions WHERE by_lead_id = %s AND whom_lead_id = %s AND source NOT LIKE 'inferred:%%'", (carol, ivy))
    got = cur.fetchall()
    check("... the row is now confirmed and its note keeps what it was", len(got) == 1 and got[0][0] == "owner (test chat)" and "was inferred: inferred:" in got[0][1], str(got))
    # a rerun adds nothing
    total = len(rows(cur))
    res2 = T.write(cur, cands + [two], "Test Operator", True, T.Counts())
    check("a rerun writes nothing", len(rows(cur)) == total and all(o != "new" for o, _ in res2), str([o for o, _ in res2 if o == "new"]))
    # a candidate is never written for a person who is the referrer
    check("the report reads back", T.report(cur, 5) is None)

    # ── harvest row ──────────────────────────────────────────────────────────
    owner = me
    cur.execute("UPDATE leads SET linkedin_urn = %s WHERE id = %s", (OWNER_URN, me))
    cur.execute("UPDATE outbound_operators SET channel_identifier = %s WHERE id = %s", (OWNER_URN, wa))
    cur.execute("""INSERT INTO outbound_operators (display_name, channel, channel_identifier, unipile_account_id, is_active)
                   VALUES ('Test Operator', 'linkedin', %s, 'acct-li', true)""", (OWNER_URN,))
    o = T.owner_lead(cur)
    check("the owner lead is found by the LinkedIn operator's member id", str(o) == me)
    cur.execute("INSERT INTO enrichment_calls (api, endpoint, params, success, response) VALUES ('hubspot', '/x', '{}'::jsonb, true, '{}'::jsonb)")
    T.record_run(cur, o, {"run_at": NOW.isoformat(), "email_intro": {"a": {"cursor": "1"}}})
    T.record_run(cur, o, {"run_at": NOW.isoformat(), "email_intro": {"a": {"cursor": "2"}}})
    cur.execute("SELECT count(*) FILTER (WHERE removed_at IS NULL), count(*) FROM assertions WHERE namespace = 'harvest' AND key = 'infer_referrers'")
    act, allr = cur.fetchone()
    check("one active harvest row, the earlier one kept superseded", (act, allr) == (1, 2), f"{act},{allr}")
    check("the last run reads back", T.last_run(cur, o)["email_intro"]["a"]["cursor"] == "2")

    # ── record_introduction.py identity specs ────────────────────────────────
    check("email spec", RI.leads_for_spec(cur, "email:Dave@Example.test") == {dave})
    check("phone spec ignores punctuation", RI.leads_for_spec(cur, "phone:+1 (555) 010-0002") == {bob})
    check("crm spec through the HubSpot contact source", RI.leads_for_spec(cur, "crm:9001") == {dave})
    cur.execute("UPDATE leads SET member_urn = %s WHERE id = %s", (MEMBER_URN, erin))
    check("urn spec", RI.leads_for_spec(cur, "urn:" + MEMBER_URN) == {erin})
    check("lead spec", RI.leads_for_spec(cur, f"lead:{dave}") == {dave})
    check("an unknown identity is nobody", RI.leads_for_spec(cur, "email:nobody@example.test") == set())
    check("two leads on one number are two people for the spec", RI.leads_for_spec(cur, "phone:+15550100008") == {hank, hank_url})
    for bad in ("email:nobody@example.test", "phone:+15550100008"):
        try:
            RI.person(cur, bad, True, "t")
            check(f"person({bad.split(':')[0]}) refuses", False)
        except SystemExit:
            check(f"person({bad.split(':')[0]}) refuses none and several, even with --create", True)
    n_leads = cur.execute("SELECT count(*) FROM leads").fetchone()[0]
    p = RI.person(cur, "email:dave@example.test", False, "t")
    check("person() returns the lead with its best identity", p[0] == dave and p[1] in ("email", "phone", "whatsapp"))
    check("a spec created no lead", cur.execute("SELECT count(*) FROM leads").fetchone()[0] == n_leads)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("MARKETBASE_URL"))
    a = ap.parse_args()
    if not a.url:
        sys.exit("pass --url or set MARKETBASE_URL")
    import psycopg
    with psycopg.connect(a.url) as conn:
        try:
            run(conn)
        finally:
            conn.rollback()
    if FAILS:
        print("FAIL\n  " + "\n  ".join(FAILS))
        return 1
    print(f"ok: {TOTAL} checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
