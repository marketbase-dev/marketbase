---
name: marketbase-infer-referrers
description: Infer who referred each person in a MarketBase instance from signals already on file - contact names written "<Person> Via <Referrer>", CRM deal names with "via", WhatsApp groups and shared contact cards, and introduction emails - and record them as clearly marked inferences next to the confirmed introductions. Use when asked who referred or introduced someone, to find the key connectors in a network, to add referrers to everyone, or to keep referrers current after the daily chat sync.
argument-hint: "--client <instance> [--plan | --execute | --report] [--only <method>] [--since <date|last>]"
---

# marketbase-infer-referrers

Every person on file should say who referred them. Some of that is told to us and recorded as a confirmed
introduction (`record_introduction.py`, schema 099). Most of it is never told, but it is written down in places the
instance already reads: how the owner names a phone contact, how a deal is named, who opened a WhatsApp group,
which number a friend sent, who wrote the first email. This tool reads those places, deterministically, and
writes what they say as **inferences**.

Tool: `tools/infer_referrers.py`. Writes `lead_introductions` rows (kind `introduced`, to the operator) through
`record_introduction.insert_introduction`, the one writer. It is read-only unless `--execute`.

## What makes a row an inference

- `source` is `inferred:<method>`. A confirmed row has a person and a date in its source ("<who> (chat, <date>)"), a
  data-verified one names its record. Filter inferences out with `source NOT LIKE 'inferred:%'`.
- `note` is `method=<m>; confidence=high|medium|low; evidence=<id>,<id>`: ids of the contact, deal, chat, message or
  email thread, never message text, numbers or addresses. A second method that finds the same pair adds its
  `| method=...` segment to that one row's note; it does not add a row.
- A pair a confirmed or data-verified row already covers is never written. A rerun writes nothing.
- Confidence says how sure the match is: **high** when every identity resolved by number, address or id; **medium**
  when a name had to be matched (and was unique); **low** when the evidence is thin (a number pasted in text, an
  undated group, a deal with no contact so its company's contacts were used).

## Direct and indirect

A referrer who organized the event, webinar or program a person came through did not introduce them. Record that
with `purpose` starting `indirect:` (for example `indirect: organized event`, plus `--for-collective` when the event
is a collective). `v_lead_referrers` (schema 109) classes every introduced row: `evidence` inferred or confirmed,
`directness` direct or indirect, with method, confidence and evidence ids parsed from an inferred note. Count "people
with a referrer" on `directness = 'direct'`; an indirect row is its own class and never stands in for one. The tool
never infers an indirect row, and an indirect confirmed row covers its pair against a direct inference.

## Methods (`--only a,b`)

| method | evidence | person | referrer |
|---|---|---|---|
| `contact_name_via` | saved contacts, and leads whose own name carries the marker, named "<Person> Via <Referrer>" (also via, דרך, באמצעות, ב־) | by phone, else a unique name | a saved contact of that name (Hebrew and English meet through the shared phone), else a WhatsApp profile name or unique lead name; a near spelling or a lone surname of exactly one saved contact, at low |
| `hubspot_deal_via` | deal names "... Via <Name>" | the deal's contacts (company's, up to 3, at low) by CRM id, email, phone, then name | by name as above |
| `whatsapp_group` | a group with the operator and the target | the member the operator reached first (within 30 days of a dated group) | the stored first message's author; else, in a three-person group named "A <> B", "A x B", "A & B", "A / B" or "intro", the member the name does not name |
| `whatsapp_shared_contact` | a friend's contact card, number or LinkedIn link in a stored direct chat | the shared person, matched by phone, email or profile URL; unmatched are counted, never created | the friend, when the operator's first outreach (WhatsApp, LinkedIn message or invitation) followed within 30 days |
| `email_intro` | the first message of a thread: a third party writes to the operator and a person, with introduction wording (introduce, intro, connecting you, warm intro, meet at low; הכרות, מכיר אותך עם) | the other recipient, if the operator was not in touch before | the sender |

Several leads for one person (an email-only lead, a WhatsApp-only lead, a LinkedIn lead) are common; where a match
finds several, the one with a LinkedIn profile is taken, else the match is counted as ambiguous and skipped.

## What each source needs

- **Google Contacts.** The tool never calls Google. It reads the People API pages a contacts loader left in
  `enrichment_calls` (api `google_people`, endpoint `people/me/connections`), the newest complete read per account.
  Refresh them first with whatever loader stores there. Names and numbers are the only fields it uses.
- **HubSpot.** `--hubspot-token-env NAME` names the env var or secret holding a private-app token with
  `crm.objects.deals.read` and `crm.objects.contacts.read`. Responses are cached raw in `enrichment_calls`
  (api `hubspot`); `--refresh` re-reads.
- **WhatsApp.** What the chat sync stored. **Unipile returns no creator, admin or adder for a group** (checked
  2026-12-02): the chat object has a name, type and timestamps; the attendee list has id, name, number, WhatsApp id
  and whether it is the account itself, with no admin flag, no join time and no added-by; group membership events are
  not delivered (the only event messages are reactions and calls). So `whatsapp_group` can only use the first stored
  message (stored only for groups marked to monitor) and the group name. Group messages are stored only under
  `operator_sync_policy.store_group_messages`; this tool never changes that policy, and without stored group
  messages the rule that needs a date cannot run (a name-paired group is then written at low confidence, marked
  `undated`).
- **Email.** Read from each active Gmail operator through Unipile (`/api/v1/emails`), newest first, 50 a page. Each
  page is cached in `enrichment_calls` reduced to ids, addresses, date, subject and the first 1,000 characters of
  plain text. `--max-threads N` (default 2,000) bounds a run; it is resumable: the cursor and thread count are kept
  in the run record, and the next run without `--since` continues at the cursor until the mailbox ends. A thread whose
  first message on the page is a reply is skipped (its start is on a later page).

## Run it

```bash
python3 tools/infer_referrers.py --client "<instance>"                         # --plan: counts and a candidate list
python3 tools/infer_referrers.py --client "<instance>" --list-file ids.tsv      # ids only: method, confidence, outcome, by, whom, evidence
python3 tools/infer_referrers.py --client "<instance>" --execute --only contact_name_via,whatsapp_shared_contact
python3 tools/infer_referrers.py --client "<instance>" --execute --since last   # what is new since the recorded run
python3 tools/infer_referrers.py --client "<instance>" --report --top 30        # counts by method and confidence, top referrers by lead id
```

Output is counts: numbers and addresses are matched in memory and never printed or logged. `--since` limits the
methods whose evidence is dated (deal creation, message and email dates, outreach); contact names have no date and
are always read in full, which is cheap and writes nothing twice. `--execute` records the run as one
`harvest/infer_referrers` assertion on the operator's own lead (one active row; the previous is superseded).

## After the daily chat sync

The daily WhatsApp pull is `sync_operator_chats.py`, usually followed by `sync_collectives.py daily`. Add the
inference after them, so new members are leads before they are matched:

```
python3 tools/sync_operator_chats.py --all; python3 tools/sync_collectives.py daily --all; \
python3 tools/infer_referrers.py --client "<instance>" --execute --since last
```

One `--client` per instance with a messaging operator. The scheduler (launchd, cron, systemd) is yours; this repo
defines none. `--since last` reads the run record and goes back one day to cover a missed run.

## Confirming an inference

An inference is a lead, not a fact. When the owner confirms or corrects one, record the confirmed row with
`record_introduction.py add` (people may be named by LinkedIn URL or `email:<addr>`, `phone:<number>`,
`crm:<CRM contact id>`, `urn:<member urn>`, `lead:<lead id>`); a row an inference already holds for that pair is promoted: its source becomes the confirmed
one and its note keeps `was inferred: <method>; <old note>`. Nothing is dropped silently.
