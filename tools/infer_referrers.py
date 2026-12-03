#!/usr/bin/env python3
"""infer_referrers.py — who referred this person, inferred for everyone on file (schema 099).

Writes `lead_introductions` rows (kind 'introduced', to the instance's operator) that are INFERENCES:
source `inferred:<method>`, never a confirmed or data-verified source, and a note that carries the
method, a confidence word and the evidence ids (never message text, numbers or addresses):

    method=<method>; confidence=high|medium|low; evidence=<id>,<id>

Methods (each deterministic; `--only a,b` picks):

  contact_name_via         Google Contacts display names written "<Person> Via <Referrer>" (also via, דרך,
                           באמצעות, ב־). Reads the People API pages already stored in `enrichment_calls`
                           (api google_people, endpoint people/me/connections); it never calls Google.
                           The person is matched by phone; the referrer by contact name (Hebrew and English
                           spellings meet through the shared phone), then by WhatsApp profile name, then by
                           a lead name that is unique.
  hubspot_deal_via         HubSpot deal names "... Via <Name>". The introduced person is the deal's
                           associated contact(s); a deal with none falls back to its company's contacts
                           (at most 3, low confidence). Deals and contacts are fetched read-only and cached
                           raw in `enrichment_calls` (api hubspot). Token: --hubspot-token-env.
  whatsapp_group           A WhatsApp group the operator is in with exactly one third party and the target,
                           where the operator's first outreach to the target followed. Unipile returns no
                           creator, admin or adder for a group (see the skill), so the third party is the
                           first stored message's author, else the member the group's name does not name
                           ("A <> B", "A x B", "A & B", "A / B", "intro") in a three-person group.
  whatsapp_shared_contact  In a stored direct chat, a message from a friend carrying a contact card, a phone
                           number or a LinkedIn profile link, followed within 30 days by the operator's first
                           outreach to that person (WhatsApp, LinkedIn message or invitation).
  email_intro              The first email thread where a third party writes to the operator and a person
                           and the first message has introduction wording. Read from the operator's Gmail
                           through Unipile, 50 emails a page, resumable (harvest row).

Nothing is written where a confirmed row (any source not starting `inferred:`) already covers the same
pair; a second method finding a pair adds its evidence to the existing inferred row's note. Re-running adds
nothing. Phones and addresses are matched in memory and never printed or logged: output is counts.

  python3 infer_referrers.py --client "<Name>" --plan                      # counts, writes nothing (default)
  python3 infer_referrers.py --client "<Name>" --execute [--only m1,m2] [--since YYYY-MM-DD|last]
  python3 infer_referrers.py --client "<Name>" --report [--top 30]         # what is on file now
  options: --list-file PATH (ids only), --hubspot-token-env NAME, --operator "<display name>",
           --max-threads N (email_intro, default 2000), --no-record (skip the harvest row)
"""
from __future__ import annotations

import argparse
import collections
import dataclasses
import json
import os
import re
import sys
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api_cache  # noqa: E402
import record_introduction as ri  # noqa: E402
from lib import connect, lead_id_for_linkedin_url, load_client_env, normalize_linkedin_url  # noqa: E402

TOOL = "infer_referrers.py"
VERSION = "1"
HARVEST_KEY = "infer_referrers"
METHODS = ("contact_name_via", "hubspot_deal_via", "whatsapp_group", "whatsapp_shared_contact", "email_intro")
WINDOW = timedelta(days=30)
CONF = ("high", "medium", "low")

# ── names ──────────────────────────────────────────────────────────────────────
VIA = re.compile(r"\s(?:via|דרך|באמצעות)\s+|\sב[־]\s*|ב[־]\s+", re.I)


def norm_name(s: str | None) -> str:
    """A name as a comparison key: NFKC, casefolded, letters and digits only, one space between words."""
    s = unicodedata.normalize("NFKC", s or "").casefold()
    s = re.sub(r"[^\w\s]|_", " ", s)
    return " ".join(s.split())


def split_via(display: str) -> tuple[str, str] | None:
    """('<Person>', '<Referrer text>') from "<Person> Via <Referrer>", else None."""
    m = VIA.search(" " + (display or "").strip() + " ")
    if not m:
        return None
    text = (" " + display.strip() + " ")
    person, ref = text[:m.start()].strip(), text[m.end():].strip()
    return (person, ref) if person and ref else None


def deal_referrer(deal_name: str | None) -> str | None:
    """The name after the last "via" in a deal name, cut at the first separator: "Acme - Via Jane Roe (Acme)" -> "Jane Roe"."""
    ms = list(re.finditer(r"\bvia\b\s*:?\s*", deal_name or "", re.I))
    if not ms:
        return None
    tail = deal_name[ms[-1].end():]
    tail = re.split(r"\s[-–—|@]\s|[()\[\],;]|\s+for\s+", tail)[0].strip(" .-")
    return tail or None


INTRO_STRONG = re.compile(r"introduc|\bintro\b|connecting you|connect you (?:two|both|with)|warm intro|הכרות|מכיר אותך עם|מכירה אותך עם|להכיר", re.I)
INTRO_WEAK = re.compile(r"\bmeet\b", re.I)
NOT_HUMAN = re.compile(r"no-?reply|do-?not-?reply|notifications?@|mailer-daemon|calendar-notification|@.*\b(?:bounce|mailer)\b", re.I)
PAIR_TITLE = re.compile(r"<>|<->|\sx\s|×|\s&\s|\s/\s|\bintro(?:duction)?\b|הכרות|\s\+\s", re.I)
PROFILE = re.compile(r"linkedin\.com/in/[^\s/?#)>\"']+", re.I)
PHONE_TEXT = re.compile(r"(?<![\w+])\+?\d[\d\s().-]{7,17}\d(?!\w)")


def digits(v: str | None) -> str:
    return re.sub(r"\D", "", v or "")


def intro_words(text: str) -> str | None:
    """'strong', 'weak' or None: introduction wording in a subject and the head of a body."""
    if INTRO_STRONG.search(text or ""):
        return "strong"
    return "weak" if INTRO_WEAK.search(text or "") else None


def vcard_numbers(vcard: str | None) -> list[str]:
    return [digits(m) for m in re.findall(r"^[^:\n]*TEL[^:\n]*:([^\n\r]+)", vcard or "", re.M | re.I) if len(digits(m)) >= 7]


def title_pairs(title: str | None) -> bool:
    return bool(PAIR_TITLE.search(f" {title or ''} "))


# ── candidates ─────────────────────────────────────────────────────────────────
@dataclasses.dataclass
class Cand:
    method: str
    by: str                 # lead id of the referrer
    whom: str               # lead id of the person
    confidence: str
    evidence: list[str]
    on: date | None = None  # when it happened, when the evidence says

    def note(self) -> str:
        return f"method={self.method}; confidence={self.confidence}; evidence={','.join(self.evidence)}"


class Counts(collections.Counter):
    pass


class Index:
    """Everything the methods match against, loaded once: who holds which identity, which names are unique,
    who the operator's own leads are, the operator's first outreach to each person."""

    def __init__(self, cur):
        self.cur = cur
        self.by_ident: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
        cur.execute("""SELECT i.kind, i.value, COALESCE(l.merged_into, l.id)::text
                         FROM lead_identities i JOIN leads l ON l.id = i.lead_id
                        WHERE i.kind IN ('email', 'phone', 'whatsapp', 'whatsapp_lid')""")
        for kind, value, lead in cur.fetchall():
            if kind == "email":
                self.by_ident[("email", value.strip().lower())].add(lead)
            elif kind == "whatsapp_lid":
                self.by_ident[("lid", value.strip())].add(lead)
            else:
                self.by_ident[("tel", digits(value))].add(lead)
        self.names: dict[str, set[str]] = collections.defaultdict(set)
        cur.execute("SELECT id::text, name FROM leads WHERE merged_into IS NULL AND name IS NOT NULL")
        for lid, name in cur.fetchall():
            self.names[norm_name(name)].add(lid)
        cur.execute("SELECT id::text FROM leads WHERE merged_into IS NULL AND linkedin_url IS NOT NULL")
        self.with_url = {r[0] for r in cur.fetchall()}
        self.known = {l for (k, _), ls in self.by_ident.items() if k in ("tel", "lid") for l in ls}
        self.own = self._own()
        self.contact_names: dict[str, set[str]] = collections.defaultdict(set)   # name -> phones (digits)
        self.chat_names: dict[str, set[str]] = collections.defaultdict(set)      # WhatsApp profile name -> leads
        cur.execute("""SELECT display_name, provider_member_id, phone FROM operator_chat_members
                        WHERE NOT is_self AND display_name IS NOT NULL AND display_name <> ''""")
        for dn, pid, phone in cur.fetchall():
            if re.fullmatch(r"[+\d\s()-]{6,}", dn):
                continue
            for lead in self.leads_for_tel(phone) | self.by_ident.get(("lid", pid or ""), set()):
                self.chat_names[norm_name(dn)].add(lead)
        self._first_outreach: dict[str, datetime] | None = None
        self.operator_name: str | None = None

    def _own(self) -> set[str]:
        cur, own = self.cur, set()
        cur.execute("""SELECT phone, provider_member_id FROM operator_chat_members WHERE is_self""")
        for phone, pid in cur.fetchall():
            own |= self.leads_for_tel(phone) | self.by_ident.get(("lid", pid or ""), set())
        cur.execute("""SELECT DISTINCT l.id::text FROM leads l JOIN outbound_operators o
                         ON o.channel = 'linkedin' AND o.is_active AND o.channel_identifier IN (l.linkedin_urn, l.member_urn)
                        WHERE l.merged_into IS NULL""")
        own |= {r[0] for r in cur.fetchall()}
        cur.execute("SELECT lower(email) FROM outbound_operators WHERE is_active AND email IS NOT NULL")
        for (e,) in cur.fetchall():
            own |= self.by_ident.get(("email", e), set())
        return own

    def lead_label(self, lead: str | None) -> str:
        if lead is None:
            return ""
        if not hasattr(self, "_labels"):
            self.cur.execute("SELECT id::text, name FROM leads WHERE merged_into IS NULL")
            self._labels = dict(self.cur.fetchall())
        return self._labels.get(lead) or ""

    def leads_for_tel(self, phone: str | None) -> set[str]:
        d = digits(phone)
        return set(self.by_ident.get(("tel", d), ())) if len(d) >= 7 else set()

    def leads_for_email(self, email: str | None) -> set[str]:
        return set(self.by_ident.get(("email", (email or "").strip().lower()), ()))

    def unique(self, leads: set[str]) -> str | None:
        """The one person among these leads. Several leads for one person are common (an email-only lead, a
        WhatsApp-only lead, a LinkedIn lead), so when exactly one of them has a LinkedIn profile that is the one."""
        leads = set(leads) - self.own
        if len(leads) > 1:
            leads &= self.with_url
        return next(iter(leads)) if len(leads) == 1 else None

    def lead_by_name(self, name: str) -> tuple[str | None, str]:
        """(lead, 'ok' | 'none' | 'ambiguous') for a name: the one lead of that name, else the one of them the
        operator is in touch with."""
        found = self.names.get(norm_name(name), set()) - self.own
        if not found:
            return None, "none"
        if len(found) == 1:
            return next(iter(found)), "ok"
        for pool in (found & self.known, found & self.with_url):
            if len(pool) == 1:
                return next(iter(pool)), "ok"
        return None, "ambiguous"

    def lead_by_name_prefix(self, text: str) -> tuple[str | None, str]:
        """The one lead named by the longest leading run (two words or more) of a contact's name, which may
        carry a company or role after the person's name."""
        toks = norm_name(text).split()
        for k in range(min(len(toks), 4), 1, -1):
            lead, why = self.lead_by_name(" ".join(toks[:k]))
            if lead or why == "ambiguous":
                return lead, why
        return None, "none"

    def resolve_referrer(self, text: str) -> tuple[str | None, str, str]:
        """(lead, how, confidence) for the referrer text of a name or deal: the longest run of its leading words
        that names exactly one person, as a saved contact (high), else a lead or WhatsApp profile name (medium);
        a single word only by a saved contact (low). (None, reason, '') when it names nobody or several."""
        toks = [t for i, t in enumerate(norm_name(text).split()) if i == 0 or t != norm_name(text).split()[i - 1]]
        saved_no_lead = False
        for k in range(min(len(toks), 5), 0, -1):
            name = " ".join(toks[:k])
            if k == 1 and len(name) < 3:
                continue
            tels = self.contact_names.get(name, set())
            leads = set().union(*(self.leads_for_tel(t) for t in tels)) - self.own if tels else set()
            if leads:
                one = self.unique(leads)
                return (one, "contact", "high" if k > 1 else "low") if one else (None, "ambiguous", "")
            saved_no_lead = saved_no_lead or (bool(tels) and k > 1)
            if k == 1:
                break
            lead, why = self.lead_by_name(name)
            if lead:
                return lead, "lead_name", "medium"
            if why == "ambiguous":
                return None, "ambiguous", ""
            ch = self.chat_names.get(name, set()) - self.own
            if len(ch) == 1:
                return next(iter(ch)), "chat_name", "medium"
            if len(ch) > 1:
                return None, "ambiguous", ""
        fz = self.fuzzy_contact(toks)
        if fz:
            return fz, "contact_similar_spelling", "low"
        fz = self.fuzzy_lead(toks)
        if fz:
            return fz, "lead_similar_spelling", "low"
        return None, "saved contact has no lead" if saved_no_lead else "none", ""

    def fuzzy_lead(self, toks: list[str]) -> str | None:
        """The one lead whose name is a near spelling of these two or more words, or begins with them (a surname
        typed short), among the names that share the first word."""
        import difflib
        if len(toks) < 2:
            return None
        if not hasattr(self, "_by_first"):
            self._by_first = collections.defaultdict(list)
            for nm in self.names:
                if nm:
                    self._by_first[nm.split()[0]].append(nm)
        name = " ".join(toks[:3])
        near = [nm for nm in self._by_first.get(toks[0], [])
                if nm.startswith(name + " ")
                or difflib.SequenceMatcher(None, name, " ".join(nm.split()[:len(name.split())])).ratio() >= 0.9]
        leads = set().union(*(self.names[nm] for nm in near)) if near else set()
        return self.unique(leads) if leads else None

    def fuzzy_contact(self, toks: list[str]) -> str | None:
        """The one lead behind the saved contact whose name is a near spelling of these words (a typo, or a
        surname alone that only one saved contact ends with), else None."""
        import difflib
        if not toks:
            return None
        name = " ".join(toks[:3])
        keys = [k for k in self.contact_names if k and not k.isdigit()]
        if len(toks) == 1:
            hits = [k for k in keys if k.split()[-1:] == [name] and len(name) >= 4]
        else:
            hits = difflib.get_close_matches(name, [k for k in keys if len(k.split()) == len(name.split())], n=2, cutoff=0.9)
            hits = hits[:1] if len(hits) == 1 else []
        leads = set()
        for k in hits:
            for t in self.contact_names[k]:
                leads |= self.leads_for_tel(t)
        if leads and len(hits) == 1:
            return self.unique(leads)
        if len(toks) == 1 and len(name) >= 4 and not hits:
            if not hasattr(self, "_surnames"):
                self._surnames, self._surnames_known = collections.defaultdict(set), collections.defaultdict(set)
                for nm, ls in self.names.items():
                    if nm:
                        self._surnames[nm.split()[-1]] |= ls
                        self._surnames_known[nm.split()[-1]] |= ls & self.known
            return self.unique(self._surnames_known.get(name, set())) or self.unique(self._surnames.get(name, set()))
        return None

    def first_outreach(self) -> dict[str, datetime]:
        """lead -> when the operator first reached out: first outbound WhatsApp message in a direct chat, first
        outbound LinkedIn message, first sent invitation. Reactions and comments are not outreach."""
        if self._first_outreach is not None:
            return self._first_outreach
        cur, first = self.cur, {}

        def keep(lead, t):
            if lead and t and (lead not in first or t < first[lead]):
                first[lead] = t
        cur.execute("""SELECT c.id::text, min(m.sent_at) FROM operator_chat_messages m JOIN operator_chats c ON c.id = m.chat_id
                        WHERE c.kind = 'direct' AND m.from_operator AND NOT m.is_event GROUP BY 1""")
        firsts = dict(cur.fetchall())
        for chat, lead in self.direct_chat_leads().items():
            keep(lead, firsts.get(chat))
        cur.execute("""SELECT COALESCE(l.merged_into, l.id)::text, min(msg.sent_at)
                         FROM lead_messages msg JOIN lead_conversations cv ON cv.id = msg.conversation_id
                         JOIN leads l ON l.id = cv.lead_id WHERE msg.direction = 'outbound' GROUP BY 1""")
        for lead, t in cur.fetchall():
            keep(lead, t)
        cur.execute("""SELECT COALESCE(l.merged_into, l.id)::text, min(t.touched_at)
                         FROM lead_touches t JOIN leads l ON l.id = t.lead_id
                        WHERE t.direction = 'outbound' AND t.source = 'linkedin_archive:invitation' GROUP BY 1""")
        for lead, t in cur.fetchall():
            keep(lead, t)
        self._first_outreach = first
        return first

    def member_lead(self, phone, pid) -> str | None:
        return self.unique(self.leads_for_tel(phone) | set(self.by_ident.get(("lid", pid or ""), ())))

    def direct_chat_leads(self) -> dict[str, str]:
        """chat id -> the lead on the other side of a direct chat."""
        self.cur.execute("""SELECT c.id::text, m.phone, m.provider_member_id FROM operator_chats c
                              JOIN operator_chat_members m ON m.chat_id = c.id
                             WHERE c.kind = 'direct' AND NOT m.is_self""")
        out = {}
        for chat, phone, pid in self.cur.fetchall():
            lead = self.member_lead(phone, pid)
            if lead:
                out[chat] = lead
        return out


# ── loaders ────────────────────────────────────────────────────────────────────
def load_contacts(cur) -> list[dict]:
    """People API contacts from the pages the latest read left in enrichment_calls, per account the pages
    fetched within an hour of that account's newest (a complete read)."""
    cur.execute("""SELECT params->>'account', fetched_at, response FROM enrichment_calls
                    WHERE api = 'google_people' AND endpoint = 'people/me/connections' AND success ORDER BY fetched_at""")
    rows = cur.fetchall()
    newest: dict[str, datetime] = {}
    for acct, t, _ in rows:
        newest[acct] = max(newest.get(acct, t), t)
    people: dict[tuple[str, str], dict] = {}
    for acct, t, resp in rows:
        if t >= newest[acct] - timedelta(hours=1):
            for p in (resp or {}).get("connections", []):
                people[(acct, p["resourceName"])] = p
    return list(people.values())


def contact_name(p: dict) -> str:
    return ((p.get("names") or [{}])[0].get("displayName")) or ""


def contact_phones(p: dict) -> set[str]:
    return {d for n in p.get("phoneNumbers", []) if len(d := digits(n.get("canonicalForm") or n.get("value"))) >= 7}


# ── methods ────────────────────────────────────────────────────────────────────
def m_contact_name_via(ix: Index, contacts: list[dict], n: Counts, since) -> list[Cand]:
    """(a) The saved contacts that name their referrer."""
    for p in contacts:
        name = contact_name(p)
        if not split_via(name):
            ix.contact_names[norm_name(name)] |= contact_phones(p)
    # the part before the marker is also a name the person goes by, and the shared phone ties Hebrew to English
    for p in contacts:
        sv = split_via(contact_name(p))
        if sv:
            ix.contact_names[norm_name(sv[0])] |= contact_phones(p)
    out = []
    for p in contacts:
        sv = split_via(contact_name(p))
        if not sv:
            continue
        n["contacts: with a via marker"] += 1
        person_txt, ref_txt = sv
        whom, conf_w = None, "high"
        leads = set().union(*(ix.leads_for_tel(t) for t in contact_phones(p))) - ix.own if contact_phones(p) else set()
        if leads and ix.unique(leads):
            whom = ix.unique(leads)
        elif leads:
            n["contacts: person ambiguous (several leads share the number)"] += 1
            continue
        else:
            whom, why = ix.lead_by_name_prefix(person_txt)
            conf_w = "low"
            if not whom:
                n["contacts: person not matched to a lead"] += 1
                continue
        by, how, conf_r = ix.resolve_referrer(ref_txt)
        if not by:
            n[f"contacts: referrer {how}"] += 1
            continue
        if by == whom or by in ix.own:
            n["contacts: referrer is the person or the operator"] += 1
            continue
        conf = max(conf_w, conf_r, key=CONF.index)
        out.append(Cand("contact_name_via", by, whom, conf, [f"contact:{p['resourceName']}", f"referrer_by:{how}"]))
    # leads whose own name carries the marker ("<Person> Via <Referrer>" typed into a name field): the lead is the person
    ix.cur.execute("""SELECT id::text, name FROM leads WHERE merged_into IS NULL AND (name ~* '\\svia\\s' OR name ~ '\\sדרך\\s|באמצעות')""")
    for lid, name in ix.cur.fetchall():
        sv = split_via(name)
        if not sv:
            continue
        n["contacts: leads named with a via marker"] += 1
        by, how, conf_r = ix.resolve_referrer(sv[1])
        if not by:
            n[f"contacts: lead-name referrer {how}"] += 1
            continue
        if by == lid or by in ix.own or lid in ix.own:
            continue
        out.append(Cand("contact_name_via", by, lid, conf_r, [f"lead:{lid}", f"referrer_by:{how}"]))
    return out


class HubSpot:
    API = "https://api.hubapi.com"

    def __init__(self, conn, token: str, refresh: bool):
        self.conn, self.token, self.refresh, self.calls = conn, token, refresh, 0

    def get(self, path: str, params: dict, **qs):
        import urllib.parse
        import urllib.request

        def fetch():
            url = self.API + path + ("?" + urllib.parse.urlencode(qs, doseq=True) if qs else "")
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.token}"})
            self.calls += 1
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        try:
            data, _ = api_cache.cached_call(self.conn, "hubspot", path, params, fetch, use_cache=not self.refresh, cost=0)
        except Exception as e:  # noqa: BLE001  a 404 for a deleted record is an answer, not a failure
            if getattr(e, "code", None) == 404:
                return {}
            raise
        return data or {}

    def deals(self):
        after, day = None, date.today().isoformat()
        while True:
            qs = {"limit": 100, "properties": "dealname,createdate", "associations": "contacts,companies"}
            if after:
                qs["after"] = after
            r = self.get("/crm/v3/objects/deals", {"after": after or "", "day": day}, **qs)
            yield from r.get("results", [])
            after = (r.get("paging") or {}).get("next", {}).get("after")
            if not after:
                return

    def contact(self, cid: str) -> dict:
        return self.get(f"/crm/v3/objects/contacts/{cid}", {"id": cid},
                        properties="firstname,lastname,email,phone,mobilephone")

    def company_contacts(self, company: str) -> list[str]:
        r = self.get(f"/crm/v4/objects/companies/{company}/associations/contacts", {"company": company, "limit": 100},
                     limit=100)
        return [str(x["toObjectId"]) for x in r.get("results", [])]


def hubspot_contact_lead(ix: Index, c: dict) -> tuple[str | None, str]:
    """(lead, confidence): by CRM contact id, then email, then phone, then a unique full name."""
    cid, pr = str(c.get("id")), c.get("properties") or {}
    ix.cur.execute("""SELECT COALESCE(l.merged_into, l.id)::text FROM lead_sources s JOIN leads l ON l.id = s.lead_id
                       WHERE s.source_type = 'hubspot_contact' AND s.raw_data->>'hs_object_id' = %s""", (cid,))
    leads = {r[0] for r in ix.cur.fetchall()}
    if len(leads) == 1:
        return next(iter(leads)), "high"
    if pr.get("email") and (lead := ix.unique(ix.leads_for_email(pr["email"]))):
        return lead, "high"
    for k in ("mobilephone", "phone"):
        if pr.get(k) and (lead := ix.unique(ix.leads_for_tel(pr[k]))):
            return lead, "high"
    full = f"{pr.get('firstname') or ''} {pr.get('lastname') or ''}".strip()
    if len(full.split()) >= 2:
        lead, _ = ix.lead_by_name(full)
        if lead:
            return lead, "medium"
    return None, ""


def m_hubspot_deal_via(ix: Index, hs: HubSpot, n: Counts, since) -> list[Cand]:
    """(b) Deals whose name says who the opportunity came through."""
    out = []
    for d in hs.deals():
        n["deals: deals read"] += 1
        pr = d.get("properties") or {}
        ref_txt = deal_referrer(pr.get("dealname"))
        if not ref_txt:
            continue
        created = (pr.get("createdate") or "")[:10]
        if since and created and created < since.isoformat():
            continue
        n["deals: deals with a via marker"] += 1
        by, how, conf_r = ix.resolve_referrer(ref_txt)
        if not by:
            n[f"deals: referrer {how}"] += 1
            continue
        assoc = d.get("associations") or {}
        cids = [str(x["id"]) for x in (assoc.get("contacts") or {}).get("results", [])]
        fallback = False
        if not cids:
            comps = [str(x["id"]) for x in (assoc.get("companies") or {}).get("results", [])]
            cc = [c for comp in comps for c in hs.company_contacts(comp)]
            if 0 < len(cc) <= 3:
                cids, fallback = cc, True
        if not cids:
            head = re.split(r"\bvia\b", pr.get("dealname") or "", flags=re.I)[0].strip(" -–—(")
            whom, _ = ix.lead_by_name(head) if len(head.split()) >= 2 else (None, "none")
            if whom and whom != by and whom not in ix.own and by not in ix.own:
                out.append(Cand("hubspot_deal_via", by, whom, "low", [f"deal:{d['id']}", f"referrer_by:{how}", "person_from_deal_name"],
                                date.fromisoformat(created) if created else None))
                continue
            n["deals: deal has no contact to introduce"] += 1
            continue
        for cid in cids:
            c = hs.contact(cid)
            whom, conf_w = hubspot_contact_lead(ix, c) if c else (None, "")
            if not whom:
                n["deals: contact not matched to a lead"] += 1
                continue
            if whom == by or whom in ix.own or by in ix.own:
                n["deals: referrer is the person or the operator"] += 1
                continue
            conf = max(conf_w, conf_r, "low" if fallback else "high", key=CONF.index)
            out.append(Cand("hubspot_deal_via", by, whom, conf,
                            [f"deal:{d['id']}", f"contact:{cid}", f"referrer_by:{how}"] + (["via_company"] if fallback else []),
                            date.fromisoformat(created) if created else None))
    return out


def group_cands(ix: Index, n: Counts, since) -> list[Cand]:
    """(c) Groups with the operator, one third party and the target."""
    cur = ix.cur
    first = ix.first_outreach()
    cur.execute("""SELECT c.id::text, c.title,
                          (SELECT min(sent_at) FROM operator_chat_messages x WHERE x.chat_id = c.id AND NOT x.is_event)
                     FROM operator_chats c WHERE c.kind = 'group'""")
    groups = cur.fetchall()
    cur.execute("""SELECT m.chat_id::text, m.provider_member_id, m.phone, m.display_name, m.is_self
                     FROM operator_chat_members m JOIN operator_chats c ON c.id = m.chat_id
                    WHERE c.kind = 'group' AND m.left_at IS NULL""")
    members: dict[str, list] = collections.defaultdict(list)
    for chat, pid, phone, dn, is_self in cur.fetchall():
        members[chat].append((pid, ix.member_lead(phone, pid), dn, is_self))
    cur.execute("""SELECT DISTINCT ON (m.chat_id) m.chat_id::text, m.sender_member_id, m.from_operator
                     FROM operator_chat_messages m JOIN operator_chats c ON c.id = m.chat_id
                    WHERE c.kind = 'group' AND NOT m.is_event ORDER BY m.chat_id, m.sent_at, m.id""")
    opener = {c: (s, fo) for c, s, fo in cur.fetchall()}
    out = []
    for chat, title, t0 in groups:
        mem = members.get(chat, [])
        others = [m for m in mem if not m[3]]
        if not any(m[3] for m in mem) or len(others) < 2:
            continue
        n["groups with the operator and two or more others"] += 1
        pid_lead = {m[0]: m[1] for m in others}
        # rule 1: a stored first message by a third party; the targets are the others the operator then reached
        if t0 and chat in opener and not opener[chat][1] and len(others) <= 12:
            by = pid_lead.get(opener[chat][0])
            if by and by not in ix.own:
                n["groups with a stored opener (third party)"] += 1
                for _, whom, _, _ in others:
                    t = first.get(whom) if whom else None
                    if whom and whom != by and t and t0 <= t <= t0 + WINDOW and (not since or t.date() >= since):
                        conf = "medium" if len(others) <= 4 and title_pairs(title) else "low"
                        out.append(Cand("whatsapp_group", by, whom, conf, [f"chat:{chat}", "by:first_message"], t0.date()))
                continue
        # rule 2: a three-person group whose name pairs two people: the member the name does not name referred
        if len(others) == 2 and title_pairs(title):
            ttoks = set(norm_name(title).split())
            hit = []
            for pid, lead, dn, _ in others:
                toks = {w for w in norm_name(dn).split() + norm_name(ix.lead_label(lead)).split() if len(w) >= 3}
                hit.append(bool(toks & ttoks))
            if hit.count(True) == 1:
                target, ref = (others[0], others[1]) if hit[0] else (others[1], others[0])
                whom, by = target[1], ref[1]
                t = first.get(whom) if whom else None
                if whom and by and whom != by and by not in ix.own and t:
                    if t0 and not (t0 <= t <= t0 + WINDOW):
                        n["name-pair groups where outreach is outside 30 days of the group"] += 1
                    elif not since or t.date() >= since:
                        out.append(Cand("whatsapp_group", by, whom, "medium" if t0 else "low",
                                        [f"chat:{chat}", "by:group_name"] + ([] if t0 else ["undated"]), t0.date() if t0 else None))
    return out


def m_whatsapp_group(ix: Index, n: Counts, since) -> list[Cand]:
    return group_cands(ix, n, since)


def m_whatsapp_shared_contact(ix: Index, n: Counts, since) -> list[Cand]:
    """(d) A friend's shared contact card, number or profile link, then the operator's first outreach."""
    cur, first = ix.cur, ix.first_outreach()
    chat_lead = ix.direct_chat_leads()
    cur.execute("""SELECT c.id::text, m.id::text, m.sent_at, m.body, m.raw->'attachments', m.raw->>'original'
                     FROM operator_chat_messages m JOIN operator_chats c ON c.id = m.chat_id
                    WHERE c.kind = 'direct' AND NOT m.from_operator AND NOT m.is_event
                      AND (m.raw->'attachments' @> '[{"type":"contact_card"}]'
                           OR m.raw->>'original' ~ '(contactMessage|contactsArrayMessage)'
                           OR m.body ~* 'linkedin\\.com/in/' OR m.body ~ '\\d[\\d\\s().-]{7,}\\d')
                    ORDER BY m.sent_at""")
    out, unmatched = [], 0
    for chat, mid, sent, body, atts, original in cur.fetchall():
        friend = chat_lead.get(chat)
        if not friend or friend in ix.own or (since and sent.date() < since):
            continue
        n["friend messages carrying a card, number or link"] += 1
        found: list[tuple[str, set[str]]] = []                       # (kind, leads)
        card = False
        for a in (atts or []) if isinstance(atts, list) else []:
            if a.get("type") == "contact_card":
                card = True
                for ph in a.get("phones") or []:
                    found.append(("card", ix.leads_for_tel(ph.get("number"))))
                for em in a.get("emails") or []:
                    found.append(("card", ix.leads_for_email(em if isinstance(em, str) else em.get("address") or em.get("email"))))
        if original and re.search(r"contactMessage|contactsArrayMessage", original):
            try:
                msg = (json.loads(original).get("message") or {})
                cards = [msg.get("contactMessage") or {}] + list((msg.get("contactsArrayMessage") or {}).get("contacts") or [])
                for cm in cards:
                    for d in vcard_numbers(cm.get("vcard")):
                        card = True
                        found.append(("card", ix.leads_for_tel(d)))
            except ValueError:
                pass
        for url in PROFILE.findall(body or ""):
            lead = lead_id_for_linkedin_url(cur, normalize_linkedin_url("https://www." + url))
            found.append(("link", {lead} if lead else set()))
        if not card:
            for ph in PHONE_TEXT.findall(body or ""):
                found.append(("number", ix.leads_for_tel(ph)))
        seen = set()
        for kind, leads in found:
            target = ix.unique({ix_resolve(cur, l) for l in leads}) if leads else None
            if not target:
                unmatched += 1
                continue
            if target == friend or target in seen:
                continue
            seen.add(target)
            t = first.get(target)
            if not t or not (sent <= t <= sent + WINDOW):
                n["shared people with no operator outreach in the next 30 days"] += 1
                continue
            quick = (t - sent) <= timedelta(days=7)
            conf = ("high" if quick else "medium") if kind == "card" else ("medium" if quick else "low")
            out.append(Cand("whatsapp_shared_contact", friend, target, conf, [f"chat:{chat}", f"message:{mid}", f"shared:{kind}"],
                            sent.date()))
    n["shared people not matched to a lead"] += unmatched
    return out


def ix_resolve(cur, lead: str) -> str:
    cur.execute("SELECT COALESCE(merged_into, id)::text FROM leads WHERE id = %s", (lead,))
    return cur.fetchone()[0]


# ── (e) email, read through Unipile, resumable ──────────────────────────────────
def unipile_for(client: str):
    import sync_operator_chats as soc
    env = load_client_env(client)       # connect() may already have hydrated the secrets into os.environ
    return soc.Unipile({**{k: v for k, v in os.environ.items() if k.startswith("UNIPILE_")}, **env})


def reduce_email(e: dict) -> dict:
    """What is kept of an email: ids, addresses, date, subject, and the first 1,000 characters of plain text."""
    def who(a):
        return {"id": a.get("identifier"), "name": a.get("display_name")}
    return {"id": e.get("id"), "thread": e.get("thread_id"), "date": e.get("date"), "subject": e.get("subject"),
            "from": who(e.get("from_attendee") or {}),
            "to": [who(a) for a in e.get("to_attendees") or []], "cc": [who(a) for a in e.get("cc_attendees") or []],
            "head": (e.get("body_plain") or "")[:1000], "role": e.get("role")}


def email_pages(conn, u, account: str, state: dict, since, budget: int, n: Counts):
    """Emails newest first, 50 a page, each page cached reduced in enrichment_calls. Without `since` it resumes
    at state['cursor'] (the backlog); with `since` it starts at the newest and stops at that date, leaving the
    backlog state alone. Ends at the end of the mailbox or when `budget` threads have been seen."""
    cursor = None if since else state.get("cursor")
    day = date.today().isoformat()
    while budget > 0:
        qs = {"account_id": account, "limit": 50, **({"cursor": cursor} if cursor else {})}
        params = {"account": account, "cursor": cursor or "", "limit": 50, **({} if cursor else {"day": day})}
        page, hit = api_cache.cached_call(conn, "unipile", "/api/v1/emails#reduced", params,
                                          lambda: _fetch_reduced(u, qs), cost=0)
        n["email pages from the cache" if hit else "email pages fetched"] += 1
        items = page.get("items") or []
        for e in items:
            if since and (e.get("date") or "")[:10] < since.isoformat():
                return
            yield e
        budget -= len({e["thread"] for e in items if e.get("thread")})
        cursor = page.get("cursor")
        if not since:
            state["cursor"] = cursor
        if not cursor or not items:
            if not since:
                state["done"] = True
            return


def _fetch_reduced(u, qs):
    r = u.get("/api/v1/emails", **qs)
    return {"cursor": r.get("cursor"), "items": [reduce_email(e) for e in r.get("items") or []]}


def m_email_intro(ix: Index, conn, u, accounts: list[dict], n: Counts, since, max_threads: int, state: dict) -> list[Cand]:
    """(e) The first email thread where a third party introduces the operator and a person."""
    out = []
    remaining = max_threads
    for acct in accounts:
        if remaining <= 0:
            break
        st = state.setdefault(acct["account"], {})
        if st.get("done") and not since:
            n["email: mailboxes already read to the end"] += 1
            continue
        mine = {acct["email"].lower()} if acct.get("email") else set()
        threads: dict[str, list[dict]] = collections.defaultdict(list)
        for e in email_pages(conn, u, acct["account"], st, since, remaining, n):
            if e.get("thread"):
                threads[e["thread"]].append(e)
        n["email: threads seen"] += len(threads)
        remaining -= len(threads)
        if not since:
            st["threads_seen"] = st.get("threads_seen", 0) + len(threads)
        for tid, msgs in threads.items():
            msgs.sort(key=lambda e: e.get("date") or "")
            first = msgs[0]
            sender = (first["from"].get("id") or "").lower()
            if not sender or sender in mine or NOT_HUMAN.search(sender):
                continue
            addrs = {(a.get("id") or "").lower() for a in first["to"] + first["cc"]} - {""}
            if not (addrs & mine):
                continue
            others = sorted(addrs - mine - {sender})
            n["email: threads started by someone else to the operator"] += 1
            if not others or len(others) > 4:
                continue
            n["email: ... with one to four other recipients"] += 1
            words = intro_words((first.get("subject") or "") + "\n" + (first.get("head") or ""))
            if not words or re.match(r"(?i)\s*(invitation|accepted|declined|updated invitation)\b", first.get("subject") or ""):
                continue
            if re.match(r"(?i)\s*(re|fwd?|aw|השב|תגובה)\s*:", first.get("subject") or ""):
                n["email: threads whose start is not in the pages read"] += 1      # a reply: the start is on a later page
                continue
            n["email: threads with a third party and intro wording"] += 1
            by = ix.unique(ix.leads_for_email(sender))
            if not by:
                n["email: referrer not matched to a lead"] += 1
                continue
            for other in others:
                whom = ix.unique(ix.leads_for_email(other))
                if not whom or whom == by:
                    n["email: person not matched to a lead"] += 1
                    continue
                t = datetime.fromisoformat(first["date"].replace("Z", "+00:00"))
                earliest = ix.first_outreach().get(whom)
                if earliest and earliest < t - timedelta(days=1):
                    n["email: person was already in touch before the thread"] += 1
                    continue
                conf = "medium" if words == "strong" else "low"
                if words == "strong" and len(others) == 1 and (first["from"].get("id") or "").lower() == sender:
                    conf = "high"
                out.append(Cand("email_intro", by, whom, conf, [f"thread:{tid}", f"email:{first['id']}"], t.date()))
    return out


# ── writing ────────────────────────────────────────────────────────────────────
def existing(cur) -> dict[tuple[str, str], list[tuple[str, str, str]]]:
    """(referrer lead, person lead) -> [(row id, source, note)] over every introduced row."""
    cur.execute("""SELECT x.by_lead_id::text, x.whom_lead_id::text, x.id::text, x.source, x.note
                     FROM v_lead_introductions x WHERE x.kind = 'introduced' AND x.by_lead_id IS NOT NULL
                      AND x.whom_lead_id IS NOT NULL""")
    out = collections.defaultdict(list)
    for by, whom, rid, source, note in cur.fetchall():
        out[(by, whom)].append((rid, source, note or ""))
    return out


def write(cur, cands: list[Cand], operator: str, execute: bool, n: Counts) -> list[tuple[str, Cand]]:
    """The rows each candidate becomes. Returns [(outcome, cand)]; with execute=False nothing is written."""
    have = existing(cur)
    results = []
    for c in sorted(cands, key=lambda c: (CONF.index(c.confidence), c.method, c.by, c.whom)):
        rows = have.get((c.by, c.whom), [])
        if any(not s.startswith("inferred:") for _, s, _ in rows):
            outcome = "skipped: a confirmed row covers the pair"
        else:
            mine = [r for r in rows if r[1] == f"inferred:{c.method}"]
            other = [r for r in rows if r[1].startswith("inferred:")]
            if mine:
                outcome = "already on file"
            elif other:
                outcome = "corroborates an inferred row"
                rid, _, note = other[0]
                if f"method={c.method};" in note:
                    outcome = "already on file"
                else:
                    if execute:
                        cur.execute("UPDATE lead_introductions SET note = %s WHERE id = %s AND source LIKE 'inferred:%%'",
                                    (note + " | " + c.note(), rid))
                        if cur.rowcount != 1:
                            raise RuntimeError(f"expected 1 row, got {cur.rowcount}")
                    rows[rows.index(other[0])] = (rid, other[0][1], note + " | " + c.note())
            else:
                outcome = "new"
                if not execute:
                    have[(c.by, c.whom)].append((None, f"inferred:{c.method}", c.note()))
                else:
                    by = (c.by, *ri.identity_of(cur, c.by))
                    whom = (c.whom, *ri.identity_of(cur, c.whom))
                    rid = ri.insert_introduction(cur, "introduced", by, whom, to_operator=operator, happened_on=c.on,
                                                 source=f"inferred:{c.method}", note=c.note())
                    if rid is None:
                        outcome = "already on file"
                    else:
                        have[(c.by, c.whom)].append((rid, f"inferred:{c.method}", c.note()))
        results.append((outcome, c))
        n[(c.method, c.confidence, outcome)] += 1
    return results


# ── harvest row ────────────────────────────────────────────────────────────────
def owner_lead(cur):
    cur.execute("""SELECT DISTINCT l.id FROM leads l JOIN outbound_operators o
                     ON o.channel = 'linkedin' AND o.is_active AND o.channel_identifier IN (l.linkedin_urn, l.member_urn)
                    WHERE l.merged_into IS NULL""")
    rows = cur.fetchall()
    return rows[0][0] if len(rows) == 1 else None


def last_run(cur, owner) -> dict | None:
    if owner is None:
        return None
    cur.execute("""SELECT value FROM assertions WHERE subject_lead_id = %s AND namespace = 'harvest' AND key = %s
                    ORDER BY (removed_at IS NULL) DESC, asserted_at DESC, id DESC LIMIT 1""", (owner, HARVEST_KEY))
    row = cur.fetchone()
    return json.loads(row[0]) if row else None


def record_run(cur, owner, value: dict) -> str:
    """One harvest/infer_referrers row on the operator's lead; the previous active row is superseded."""
    if owner is None:
        return "run not recorded: the operator's own lead could not be identified"
    cur.execute("""INSERT INTO tag_definitions (namespace, key, entity_type, layer, kind, description)
                   VALUES ('harvest', %s, 'lead', 'attribute', 'observation', %s)
                   ON CONFLICT (namespace, key, entity_type) DO NOTHING""",
                (HARVEST_KEY, "Run record of infer_referrers.py. value = JSON {run_at, methods, counts, email_intro: "
                              "{account: {cursor, done, threads_seen}}}."))
    cur.execute("""SELECT id FROM assertions WHERE subject_lead_id = %s AND namespace = 'harvest' AND key = %s AND removed_at IS NULL""",
                (owner, HARVEST_KEY))
    active = [r[0] for r in cur.fetchall()]
    if len(active) > 1:
        raise RuntimeError(f"{len(active)} active harvest/{HARVEST_KEY} rows")
    if active:
        cur.execute("""UPDATE assertions SET removed_at = now(), removed_by = %s, removed_reason = 'superseded'
                        WHERE id = %s AND removed_at IS NULL""", (TOOL, active[0]))
        if cur.rowcount != 1:
            raise RuntimeError(f"superseding {active[0]}: expected 1 row, got {cur.rowcount}")
    cur.execute("""SELECT id FROM enrichment_calls WHERE success AND api IN ('google_people', 'hubspot', 'unipile')
                    ORDER BY fetched_at DESC LIMIT 1""")
    ev = cur.fetchone()
    if not ev:
        return "run not recorded: no stored API call to cite as evidence"
    cur.execute("""INSERT INTO assertions (subject_lead_id, namespace, key, value, kind, asserted_by, evidence_enrichment_call_id)
                   VALUES (%s, 'harvest', %s, %s, 'observation', %s, %s) RETURNING id""",
                (owner, HARVEST_KEY, json.dumps(value), TOOL, ev[0]))
    new_id = cur.fetchone()[0]
    if active:
        cur.execute("UPDATE assertions SET removed_reason = %s WHERE id = %s", (f"superseded by {new_id}", active[0]))
    cur.execute("""SELECT array_agg(id) FROM assertions WHERE subject_lead_id = %s AND namespace = 'harvest' AND key = %s
                      AND removed_at IS NULL""", (owner, HARVEST_KEY))
    if cur.fetchone()[0] != [new_id]:
        raise RuntimeError("after the write the active harvest row is not the new one")
    return f"run recorded: harvest/{HARVEST_KEY} {new_id}"


# ── review ─────────────────────────────────────────────────────────────────────
def report(cur, top: int) -> None:
    cur.execute("""SELECT evidence, directness, coalesce(method, '-'), coalesce(confidence, '-'), count(*)
                     FROM v_lead_referrers GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4""")
    print("introduced rows on file by evidence, directness, method, confidence:")
    for ev, d, m, c, k in cur.fetchall():
        print(f"  {ev} / {d} / {m} / {c}: {k}")
    cur.execute("""SELECT count(DISTINCT person_lead_id) FILTER (WHERE evidence = 'inferred'),
                          count(DISTINCT person_lead_id) FILTER (WHERE evidence = 'confirmed'),
                          count(DISTINCT person_lead_id)
                     FROM v_lead_referrers WHERE directness = 'direct' AND person_lead_id IS NOT NULL""")
    inf, conf, both = cur.fetchone()
    print(f"people with a direct referrer: inferred {inf}; confirmed or verified {conf}; either {both}")
    cur.execute("SELECT count(DISTINCT person_lead_id) FROM v_lead_referrers WHERE directness = 'indirect'")
    print(f"people reached through an organized event (indirect, a separate class): {cur.fetchone()[0]}")
    cur.execute("""SELECT referrer_lead_id::text, count(DISTINCT person_lead_id) FROM v_lead_referrers
                    WHERE evidence = 'inferred' AND directness = 'direct' AND referrer_lead_id IS NOT NULL
                    GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT %s""", (top,))
    print(f"top {top} inferred referrers (lead id: people referred):")
    for lead, k in cur.fetchall():
        print(f"  {lead}: {k}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--client", required=True)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--plan", action="store_true", help="the default: counts, writes nothing")
    g.add_argument("--execute", action="store_true")
    g.add_argument("--report", action="store_true")
    ap.add_argument("--only", help="comma list of: " + ", ".join(METHODS))
    ap.add_argument("--since", help="YYYY-MM-DD, or 'last' for the last recorded run; limits methods whose evidence is dated")
    ap.add_argument("--list-file", help="write the lead ids and evidence ids of every candidate here (no names)")
    ap.add_argument("--hubspot-token-env", default="HUBSPOT_ACCESS_TOKEN")
    ap.add_argument("--operator", help="display name the introductions are to (default: the one active operator name)")
    ap.add_argument("--max-threads", type=int, default=2000)
    ap.add_argument("--refresh", action="store_true", help="re-fetch HubSpot instead of reading the cache")
    ap.add_argument("--no-record", action="store_true")
    ap.add_argument("--top", type=int, default=30)
    a = ap.parse_args(argv)
    only = [m.strip() for m in a.only.split(",")] if a.only else list(METHODS)
    bad = [m for m in only if m not in METHODS]
    if bad:
        sys.exit(f"unknown method {bad}; choose from {', '.join(METHODS)}")
    conn = connect(a.client)
    cur = conn.cursor()
    if a.report:
        report(cur, a.top)
        return 0
    owner = owner_lead(cur)
    prior = last_run(cur, owner)
    since = None
    if a.since == "last":
        since = datetime.fromisoformat(prior["run_at"]).date() - timedelta(days=1) if prior else None
    elif a.since:
        since = date.fromisoformat(a.since)
    if not a.operator:
        cur.execute("SELECT DISTINCT display_name FROM outbound_operators WHERE is_active")
        names = [r[0] for r in cur.fetchall()]
        if len(names) != 1:
            sys.exit(f"{len(names)} operator names are active; pass --operator")
        a.operator = names[0]
    cur.execute("SELECT count(*) FROM outbound_operators WHERE display_name = %s", (a.operator,))
    if not cur.fetchone()[0]:
        sys.exit(f"no operator named {a.operator!r}")
    conn.commit()
    ix = Index(cur)
    n, cands = Counts(), []
    print(f"{a.client}: {'EXECUTE' if a.execute else 'PLAN'} methods {','.join(only)}"
          + (f" since {since}" if since else "") + f"; {len(ix.own)} own lead(s) excluded")
    state = (prior or {}).get("email_intro", {})
    if "contact_name_via" in only:
        contacts = load_contacts(cur)
        n["contacts read"] = len(contacts)
        cands += m_contact_name_via(ix, contacts, n, since)
    else:
        # the name index is also what the other methods resolve referrers with
        for p in load_contacts(cur):
            if not split_via(contact_name(p)):
                ix.contact_names[norm_name(contact_name(p))] |= contact_phones(p)
    if "hubspot_deal_via" in only:
        from lib import _use_secret_tools
        tok = os.environ.get(a.hubspot_token_env)
        if not tok and _use_secret_tools():
            try:
                from secret_store import secret
                tok = secret(a.hubspot_token_env, "__private__")
            except Exception:  # noqa: BLE001
                tok = None
        if not tok:
            print(f"hubspot_deal_via: no token in {a.hubspot_token_env}; skipped")
        else:
            hs = HubSpot(conn, tok, a.refresh)
            cands += m_hubspot_deal_via(ix, hs, n, since)
            print(f"  hubspot: {hs.calls} API call(s), the rest from the cache")
    if "whatsapp_group" in only:
        cands += m_whatsapp_group(ix, n, since)
    if "whatsapp_shared_contact" in only:
        cands += m_whatsapp_shared_contact(ix, n, since)
    if "email_intro" in only:
        cur.execute("SELECT unipile_account_id, email FROM outbound_operators WHERE channel = 'gmail' AND is_active AND unipile_account_id IS NOT NULL")
        accts = [{"account": r[0], "email": r[1]} for r in cur.fetchall()]
        if not accts:
            print("email_intro: no active Gmail operator with a Unipile account; skipped")
        else:
            cands += m_email_intro(ix, conn, unipile_for(a.client), accts, n, since, a.max_threads, state)
    results = write(cur, cands, a.operator, a.execute, n)
    if a.execute:
        conn.commit()
    else:
        conn.rollback()
    print("evidence counts:")
    for k, v in sorted((k, v) for k, v in n.items() if isinstance(k, str)):
        print(f"  {k}: {v}")
    print("candidates by method, confidence, outcome:")
    for k, v in sorted((k, v) for k, v in n.items() if isinstance(k, tuple)):
        print(f"  {k[0]} / {k[1]} / {k[2]}: {v}")
    if a.list_file:
        Path(a.list_file).write_text("\n".join(
            f"{c.method}\t{c.confidence}\t{outcome}\tby={c.by}\twhom={c.whom}\t{','.join(c.evidence)}" for outcome, c in results) + "\n")
        print(f"  list of {len(results)} candidate(s), ids only: {a.list_file}")
    if a.execute and not a.no_record:
        value = {"run_at": datetime.now(timezone.utc).isoformat(), "tool": TOOL, "tool_version": VERSION, "methods": only,
                 "since": since.isoformat() if since else None,
                 "counts": {f"{k[0]}/{k[1]}/{k[2]}": v for k, v in n.items() if isinstance(k, tuple)},
                 "email_intro": state}
        print(" ", record_run(cur, owner, value))
        conn.commit()
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
