#!/usr/bin/env python3
"""record_introduction.py — who introduced or nominated whom (schema 099).

  add    --client X --kind introduced|nominated|supported --by PERSON --whom PERSON
         [--to PERSON | --to-operator NAME] [--for-collective ID] [--purpose TEXT] [--on YYYY-MM-DD]
         --source WHO [--note TEXT] [--create]
         Records one introduction or nomination. PERSON is a LinkedIn URL, or an identity spec:
         email:<addr>, phone:<number>, whatsapp:<number>, crm:<CRM contact id>, urn:<member urn>, lead:<lead id>; a
         spec must match exactly one person on file and never creates one. A person with a URL
         who is not on file is refused, unless --create: then a person is added with the URL alone
         and a manual_add source naming this tool, for an enrichment run to fill in.
         Recording the same introduction again writes nothing.
         --kind supported: --by SUPPORTS the operator in a deal or relationship with --whom (not an introduction,
         never a referrer; read it in v_lead_supporters). Needs --to-operator; purpose e.g. "deal support".
         A purpose starting "attempted:" marks an introduction that was tried and did not convert: it is not
         counted as the person's referrer (v_lead_referrers) and is listed in v_lead_introduction_attempts.
  amend  --client X --id ID [--for-collective ID] [--purpose TEXT] [--to-operator NAME]
         [--on YYYY-MM-DD] [--note TEXT] --source WHO
         Corrects one recorded introduction, by the id `list` prints. Only the fields given change;
         the row as it was is printed first. --source names who gave the correction.
  list   --client X [--person URL-or-spec]
         Introductions made by, about or to one person, or all of them, each with its id.

People are stored by an identity (their LinkedIn URL when it is on file), so a later merge of
either person keeps the row pointing at the right one.

  python3 record_introduction.py add --client "<Name>" --kind nominated \
      --by https://www.linkedin.com/in/a --whom https://www.linkedin.com/in/b \
      --to-operator "<operator display name>" --purpose speaker --source "<who said so> (<where>, <date>)"
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import connect, lead_id_for_linkedin_url, normalize_linkedin_url  # noqa: E402

ME = "record_introduction.py"
PRIORITY = {"linkedin_url": 0, "email": 1, "phone": 2, "whatsapp": 3, "linkedin_urn": 4, "whatsapp_lid": 5}


SPEC_PREFIXES = ("email:", "phone:", "whatsapp:", "crm:", "urn:", "lead:")


def digits(v: str) -> str:
    return "".join(ch for ch in v if ch.isdigit())


def leads_for_spec(cur, spec: str) -> set[str]:
    """The live leads one identity spec points at: `email:<addr>`, `phone:<number>` (matches phone and
    whatsapp identities by digits), `whatsapp:<number>`, `lead:<lead id>` (that lead, or the one it was merged into), `crm:<CRM contact id>` (a crm_contact_id identity, a
    HubSpot contact source row, or a crm_contacts row) and `urn:<member urn>`. A LinkedIn URL is not handled here."""
    kind, _, val = spec.partition(":")
    val = val.strip()
    if kind == "email":
        cur.execute("SELECT lead_id::text FROM lead_identities WHERE kind = 'email' AND lower(value) = lower(%s)", (val,))
    elif kind in ("phone", "whatsapp"):
        d = digits(val)
        if len(d) < 7:
            sys.exit(f"not a phone number: {spec}")
        cur.execute("""SELECT lead_id::text FROM lead_identities
                        WHERE kind IN ('phone', 'whatsapp') AND regexp_replace(value, '\\D', '', 'g') = %s""", (d,))
    elif kind == "lead":
        cur.execute("SELECT id::text FROM leads WHERE id::text = %s", (val,))
    elif kind == "urn":
        cur.execute("""SELECT lead_id::text FROM lead_identities WHERE kind IN ('linkedin_urn', 'linkedin_urn_search') AND value = %s
                       UNION SELECT id::text FROM leads WHERE linkedin_urn = %s OR member_urn = %s""", (val, val, val))
    elif kind == "crm":
        cur.execute("""SELECT lead_id::text FROM lead_identities WHERE kind = 'crm_contact_id' AND value = %s
                       UNION SELECT lead_id::text FROM lead_sources WHERE source_type = 'hubspot_contact'
                                                                    AND raw_data->>'hs_object_id' = %s
                       UNION SELECT lead_id::text FROM crm_contacts WHERE id = %s AND lead_id IS NOT NULL""", (val, val, val))
    else:
        sys.exit(f"unknown identity form {spec!r}; use a LinkedIn URL or one of {', '.join(SPEC_PREFIXES)}")
    found = {r[0] for r in cur.fetchall()}
    if not found:
        return set()
    cur.execute("SELECT DISTINCT COALESCE(merged_into, id)::text FROM leads WHERE id = ANY(%s::uuid[])", (list(found),))
    return {r[0] for r in cur.fetchall()}


def identity_of(cur, lead: str, prefer: tuple[str, str] | None = None) -> tuple[str, str]:
    """(identity kind, value) a row for this lead should carry: `prefer` when the lead holds it, else the
    best one by PRIORITY (LinkedIn URL first)."""
    cur.execute("SELECT kind, value FROM lead_identities WHERE lead_id = %s", (lead,))
    ids = cur.fetchall()
    if prefer and prefer in ids:
        return prefer
    if not ids:
        sys.exit(f"lead {lead} has no identity on file")
    return min(ids, key=lambda kv: (PRIORITY.get(kv[0], 9), kv[1]))


def person(cur, url: str, create: bool, why: str) -> tuple[str, str, str]:
    """(lead id, identity kind, identity value) for a LinkedIn URL or an identity spec (`email:`, `phone:`,
    `whatsapp:`, `crm:`, `urn:`). A spec must resolve to exactly one live lead and never creates one."""
    if url.startswith(SPEC_PREFIXES):
        found = leads_for_spec(cur, url)
        if len(found) != 1:
            sys.exit(f"{url.split(':', 1)[0]}: {'nobody' if not found else len(found)} on file for that identity"
                     + ("" if found else "; a person is only created from a LinkedIn URL (--create)"))
        lead = next(iter(found))
        return (lead, *identity_of(cur, lead))
    norm = normalize_linkedin_url(url)
    if not norm:
        sys.exit(f"not a LinkedIn profile URL or identity spec: {url}")
    lead = lead_id_for_linkedin_url(cur, norm)
    if lead:
        cur.execute("SELECT COALESCE(merged_into, id)::text FROM leads WHERE id = %s", (lead,))
        lead = cur.fetchone()[0]
    elif create:
        cur.execute("INSERT INTO leads (linkedin_url) VALUES (%s) RETURNING id::text", (norm,))
        lead = cur.fetchone()[0]
        cur.execute("""INSERT INTO lead_sources (lead_id, source_type, source_label, source_date, raw_data)
                       VALUES (%s, 'manual_add', %s, current_date, %s::jsonb)""",
                    (lead, why, json.dumps({"_source": ME, "linkedin_url": norm})))
        print(f"  added {norm} (lead {lead})")
    else:
        sys.exit(f"nobody on file for {norm}; pass --create to add them")
    return (lead, *identity_of(cur, lead, prefer=("linkedin_url", norm)))


def insert_introduction(cur, kind, by, whom, *, to=None, to_operator=None, for_collective=None, purpose=None,
                        happened_on=None, source, note=None):
    """The one INSERT: by / whom / to are (lead, identity kind, identity value) as `person` returns them.
    Returns the new row's id, or None when the same introduction is already on file (nothing written)."""
    cur.execute("""
        INSERT INTO lead_introductions (kind, by_kind, by_value, whom_kind, whom_value, to_kind, to_value, to_operator,
                                        for_collective_id, purpose, happened_on, source, note)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT ON CONSTRAINT uq_lead_introductions DO NOTHING
        RETURNING id::text""",
                (kind, by[1], by[2], whom[1], whom[2], to[1] if to else None, to[2] if to else None,
                 to_operator, for_collective, purpose, happened_on, source, note))
    row = cur.fetchone()
    return row[0] if row else None


def promote_inferred(cur, kind, by, whom, *, to=None, to_operator=None, for_collective=None, purpose=None,
                     happened_on=None, source, note=None):
    """When the unique key is already held by an INFERRED row (source `inferred:...`), the insert is a no-op and a
    confirmed record would be lost. Turn that row into the confirmed one: its source becomes `source`, its note
    `note` plus what it was (" | was inferred: <old source>; <old note>"). Returns its id, or None when no
    inferred row holds the key."""
    cur.execute("""SELECT id::text, source, note FROM lead_introductions
                    WHERE kind = %s AND by_kind = %s AND by_value = %s AND whom_kind = %s AND whom_value = %s
                      AND to_kind IS NOT DISTINCT FROM %s AND to_value IS NOT DISTINCT FROM %s
                      AND to_operator IS NOT DISTINCT FROM %s AND for_collective_id IS NOT DISTINCT FROM %s
                      AND purpose IS NOT DISTINCT FROM %s AND source LIKE 'inferred:%%'""",
                (kind, by[1], by[2], whom[1], whom[2], to[1] if to else None, to[2] if to else None,
                 to_operator, for_collective, purpose))
    rows = cur.fetchall()
    if len(rows) != 1:
        return None
    rid, old_source, old_note = rows[0]
    new_note = (note + " | " if note else "") + f"was inferred: {old_source}; {old_note or ''}".rstrip("; ")
    cur.execute("""UPDATE lead_introductions SET source = %s, note = %s, happened_on = COALESCE(%s, happened_on)
                    WHERE id = %s AND source LIKE 'inferred:%%'""", (source, new_note, happened_on, rid))
    if cur.rowcount != 1:
        raise RuntimeError(f"promoting {rid}: expected 1 row, got {cur.rowcount}")
    return rid


def shown(spec: str) -> str:
    """A person as echoed back: a LinkedIn URL as given, an identity spec by its kind only (no email or number)."""
    return f"<{spec.split(':', 1)[0]}>" if spec.startswith(SPEC_PREFIXES) else spec


def cmd_add(conn, a) -> int:
    cur = conn.cursor()
    why = f"{a.kind} by {a.by}" + (f" for {a.purpose}" if a.purpose else "") + f" ({a.source})"
    by = person(cur, a.by, a.create, why)
    whom = person(cur, a.whom, a.create, why)
    if by[0] == whom[0]:
        sys.exit("by and whom are the same person")
    to = person(cur, a.to, a.create, why) if a.to else None
    if a.kind == "supported" and not a.to_operator:
        sys.exit("--kind supported needs --to-operator: the operator being supported")
    if a.kind == "supported" and a.to:
        sys.exit("--kind supported takes --to-operator, not --to")
    if a.to_operator:
        cur.execute("SELECT count(*) FROM outbound_operators WHERE display_name = %s", (a.to_operator,))
        if not cur.fetchone()[0]:
            sys.exit(f"no operator named {a.to_operator!r}")
    if a.for_collective:
        cur.execute("SELECT name FROM collectives WHERE id = %s", (a.for_collective,))
        if not cur.fetchone():
            sys.exit(f"no collective {a.for_collective}")
    row = insert_introduction(cur, a.kind, by, whom, to=to, to_operator=a.to_operator,
                              for_collective=a.for_collective, purpose=a.purpose, happened_on=a.on,
                              source=a.source, note=a.note)
    promoted = None
    if row is None:
        promoted = promote_inferred(cur, a.kind, by, whom, to=to, to_operator=a.to_operator,
                                    for_collective=a.for_collective, purpose=a.purpose, happened_on=a.on,
                                    source=a.source, note=a.note)
    # invariant, inside the transaction: exactly one row now says this, and it resolves to both people
    cur.execute("""SELECT count(*) FROM v_lead_introductions
                    WHERE kind = %s AND by_lead_id = %s AND whom_lead_id = %s
                      AND for_collective_id IS NOT DISTINCT FROM %s AND purpose IS NOT DISTINCT FROM %s""",
                (a.kind, by[0], whom[0], a.for_collective, a.purpose))
    n = cur.fetchone()[0]
    if n < 1:
        conn.rollback()
        sys.exit(f"rolled back: the introduction does not read back ({n} rows)")
    conn.commit()
    print(f"{'recorded' if row else 'confirmed (was inferred)' if promoted else 'already on file'}: {a.kind} {shown(a.by)} -> {shown(a.whom)}"
          + (f" to {shown(a.to) if a.to else a.to_operator}" if (a.to or a.to_operator) else "")
          + (f" for {a.purpose}" if a.purpose else ""))
    return 0


AMENDABLE = ("for_collective_id", "purpose", "to_operator", "happened_on", "note")


def cmd_amend(conn, a) -> int:
    cur = conn.cursor()
    change = {k: v for k, v in (("for_collective_id", a.for_collective), ("purpose", a.purpose),
                                ("to_operator", a.to_operator), ("happened_on", a.on), ("note", a.note)) if v}
    if not change:
        sys.exit("nothing to change: give at least one of --for-collective, --purpose, --to-operator, --on, --note")
    cur.execute(f"SELECT {', '.join(AMENDABLE)}, source FROM lead_introductions WHERE id = %s", (a.id,))
    before = cur.fetchone()
    if not before:
        sys.exit(f"no introduction {a.id}")
    if a.to_operator:
        cur.execute("SELECT count(*) FROM outbound_operators WHERE display_name = %s", (a.to_operator,))
        if not cur.fetchone()[0]:
            sys.exit(f"no operator named {a.to_operator!r}")
    if a.for_collective:
        cur.execute("SELECT name FROM collectives WHERE id = %s", (a.for_collective,))
        if not cur.fetchone():
            sys.exit(f"no collective {a.for_collective}")
    print("  was: " + ", ".join(f"{k}={v}" for k, v in zip(AMENDABLE + ("source",), before) if v is not None))
    change["source"] = a.source
    try:
        cur.execute(f"UPDATE lead_introductions SET {', '.join(f'{k} = %s' for k in change)} WHERE id = %s",
                    (*change.values(), a.id))
    except Exception as e:  # the unique key or a check constraint: another row already says this, or the shape is wrong
        conn.rollback()
        sys.exit(f"not changed: {str(e).splitlines()[0]}")
    if cur.rowcount != 1:
        conn.rollback()
        sys.exit(f"rolled back: expected 1 row, got {cur.rowcount}")
    # invariant, inside the transaction: the row reads back through the view with every field as given
    cur.execute(f"SELECT {', '.join(change)} FROM v_lead_introductions WHERE id = %s", (a.id,))
    got = cur.fetchone()
    if not got or [str(v) for v in got] != [str(v) for v in change.values()]:
        conn.rollback()
        sys.exit(f"rolled back: the row does not read back as given ({got})")
    conn.commit()
    print("  now: " + ", ".join(f"{k}={v}" for k, v in change.items()))
    return 0


def cmd_list(conn, a) -> int:
    cur = conn.cursor()
    where, args = "", []
    if a.person:
        if a.person.startswith(SPEC_PREFIXES):
            found = leads_for_spec(cur, a.person)
            lead = next(iter(found)) if len(found) == 1 else None
        else:
            lead = lead_id_for_linkedin_url(cur, normalize_linkedin_url(a.person))
        if not lead:
            sys.exit(f"nobody (or more than one person) on file for {shown(a.person)}")
        where, args = "WHERE %s IN (by_lead_id, whom_lead_id, to_lead_id)", [lead]
    cur.execute(f"""SELECT id::text, kind, by_name, whom_name, to_name, for_collective, purpose, happened_on, source
                      FROM v_lead_introductions {where} ORDER BY recorded_at""", args)
    rows = cur.fetchall()
    for iid, kind, by, whom, to, coll, purpose, on, source in rows:
        if kind == "supported":  # "to" is the operator being supported
            print(f"  {by or '?'} supports {to or 'the operator'} with {whom or '?'}" + (f" for {purpose}" if purpose else "")
                  + (f" on {on}" if on else "") + f"  [{source}]  id {iid}")
            continue
        print(f"  {by or '?'} {kind} {whom or '?'}" + (f" to {to}" if to else "") + (f" for {purpose}" if purpose else "")
              + (f" ({coll})" if coll else "") + (f" on {on}" if on else "") + f"  [{source}]  id {iid}")
    print(f"{len(rows)} introduction(s)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("add")
    s.add_argument("--client", required=True)
    s.add_argument("--kind", required=True, choices=["introduced", "nominated", "supported"])
    s.add_argument("--by", required=True, help="LinkedIn URL, or email:/phone:/crm:/urn: spec, of the person who made it")
    s.add_argument("--whom", required=True, help="LinkedIn URL, or email:/phone:/crm:/urn: spec, of the person it was about")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--to", help="LinkedIn URL or identity spec of the person they were introduced to")
    g.add_argument("--to-operator", help="display name of the operator they were introduced to")
    s.add_argument("--for-collective", help="id of the event or group it was for")
    s.add_argument("--purpose", help='what for, in words: "speaker", "customer intro"')
    s.add_argument("--on", help="the date it happened, YYYY-MM-DD, when known")
    s.add_argument("--source", required=True, help="who reported it, and where")
    s.add_argument("--note")
    s.add_argument("--create", action="store_true", help="add a person who is not on file")
    s = sub.add_parser("amend")
    s.add_argument("--client", required=True)
    s.add_argument("--id", required=True, help="the introduction's id, as `list` prints it")
    s.add_argument("--for-collective", help="id of the event or group it was for")
    s.add_argument("--purpose")
    s.add_argument("--to-operator", help="display name of the operator they were introduced to")
    s.add_argument("--on", help="the date it happened, YYYY-MM-DD")
    s.add_argument("--note")
    s.add_argument("--source", required=True, help="who gave the correction, and where")
    s = sub.add_parser("list")
    s.add_argument("--client", required=True)
    s.add_argument("--person", help="LinkedIn URL")
    a = ap.parse_args()
    conn = connect(a.client)
    try:
        return {"add": cmd_add, "amend": cmd_amend, "list": cmd_list}[a.cmd](conn, a)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
