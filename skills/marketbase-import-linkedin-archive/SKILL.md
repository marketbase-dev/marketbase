---
name: marketbase-import-linkedin-archive
description: Import a member's LinkedIn data archive (the basic and the full installment) into a MarketBase instance - connections, direct messages, invitations, and the member's own posts, comments and reactions. Use when asked to import, load or back up a LinkedIn data export, to build a CRM from LinkedIn, or when a LinkedIn "Your data archive is ready" email arrives.
argument-hint: "--client <instance> --archive <zip or folder> [--archive <second zip>] [--plan | --execute]"
---

# marketbase-import-linkedin-archive

Turns the data archive LinkedIn gives every member into rows in a MarketBase instance. It is the
fastest way to start a CRM from nothing: no API key, no vendor, only the member's own file.

Tool: `tools/import_linkedin_archive.py`. It is read-only by default.

## Get the archive

1. LinkedIn, **Settings & privacy > Data privacy > Download my data** (also called "Get a copy of your data").
2. Choose the **larger data archive** (the full export, not "the data files you're most interested in")
   and press **Request archive**. LinkedIn asks for your password.
3. LinkedIn emails the archive in **two installments**:
   - **Installment 1, the basic archive**: within minutes of the request. Connections, messages,
     invitations, endorsements, company follows, positions, skills.
   - **Installment 2, the full archive**: about **24 hours later**, a second email. Everything above plus
     your own activity (Shares, Comments, Reactions, and more). Its download link is valid for **72 hours**.
     Download it inside that window; after it, the request has to be made again.
4. Save the zips where they land (`~/Downloads`). The files are named like
   `Basic_LinkedInDataExport_12-02-2026.zip`; the date in the name is the archive date. Do not unzip them,
   copy them, or commit them: the tool reads the zip where it is.

**Import Connections before 2026-12-20.** From that date LinkedIn removes company, position and email
from `Connections.csv`, so an archive requested later carries names, profile URLs and connection dates only.

## Run it

Both commands print counts only: never message text, names or profile URLs.

```bash
cd <the MarketBase checkout or plugin root>
python3 tools/import_linkedin_archive.py --client "<instance>" --archive ~/Downloads/<installment 1>.zip            # plan
python3 tools/import_linkedin_archive.py --client "<instance>" --archive ~/Downloads/<installment 1>.zip --execute  # write
```

Installment 2 later, same command with its zip (the tool detects which installment it is from the files it
holds). Both at once is fine, and so is running one twice: a rerun adds nothing.

```bash
python3 tools/import_linkedin_archive.py --client "<instance>" \
    --archive ~/Downloads/<installment 1>.zip --archive ~/Downloads/<installment 2>.zip --execute
```

Options: `--skip connections` (or any of `messages invitations posts comments reactions`) leaves a file out;
`--only` runs just those; `--operator "<name>"` picks the LinkedIn operator when there are several;
`--create-operator "<name>"` adds an inactive one when the instance has none (a member who never connected
Unipile); `--owner-url <profile URL>` names the member when the archive does not show it;
`--include-recent` (below); `--place-pending` (below); `--no-supersede` and `--no-create-leads` (below); `--json` also prints the counts as JSON.

Always run the plan first and read it. `--plan` opens the database read-only, so it cannot write.

## What goes where

| File | Written to | Notes |
| --- | --- | --- |
| `Connections.csv` | `leads` + `lead_sources` (`founder_network_export`, label `<operator> LinkedIn data export <archive date> ...`) | Uses the same upsert as `marketbase-upload-leads`: blanks are filled, nothing overwritten. `Connected On` and `Email Address` stay in `lead_sources.raw_data`. A lead whose latest export row has the same content is skipped, so a second archive adds only what changed. |
| `messages.csv` | `lead_conversations` + `lead_messages` | 1:1 chats, matched by profile URL (or member id) to a lead; a person who is not a lead yet is made one first (below). Drafts, the SPAM folder, group chats and chats with no profile URL are counted, not imported. No `they:replied` tag is applied: it is history. |
| `Invitations.csv` | `lead_touches` (`linkedin`, `invitation_sent` / `invitation_received`) | The note is kept in `subject` and `raw`. `Sent At` has minute precision and no zone; it is read as UTC. An invitee who is not a lead yet is made one first (below). |
| `Shares.csv` | `posts` (`poster_lead_id` = the member) | Skips a post already stored (same post number, or same text on the same day). |
| `Comments.csv`, `Reactions.csv` | `lead_touches` (outbound `comment` / `reaction`, on the post author's lead) | The same shape `sync_operator_linkedin.py made` writes. The author is read from `posts`. An engagement whose author is not known yet is kept in `post_engagements` (below). |
| `Company Follows`, `Endorsement_*`, `Positions`, `Skills`, `Rich_Media`, and similar | nothing | Listed as "read, not imported". No table fits them yet. |
| anything else | nothing | Listed as unknown files and ignored. |

The run is recorded as one `assertions` row (`harvest` / `linkedin_archive`, an observation on the member's
lead) whose evidence is an `enrichment_calls` row holding the run's counts. The database allows one active
row per subject, namespace and key, so a later run **supersedes** the older row by default: it is stamped
`removed_at`, `removed_by` and `removed_reason` (by id, rowcount asserted) and stays as history. The row is
only a "last run" bookmark; the full counts are in each run's evidence row. `--no-supersede` refuses instead
(the run says so and carries on).

## Comments and reactions on posts the instance has not stored

The archive gives the post's link, not its author, so an engagement on a post that is not stored (or whose
author is not a lead) cannot become a touch yet. It is kept instead: a `post_engagements` row of the member on
that post (`raw_data._source` = `linkedin_archive`), on a **placeholder post** when the post is not stored. A
placeholder holds the post's key and its own link only (no author, text or date; `last_scraped_at` empty;
`raw_data._placeholder` = true). Nothing is fetched to fill it.

Every tool that stores posts fills a stored row's blank fields, so the first one that reads the post fills the
placeholder in place (a writer that matches posts by content id, such as the private toolkit's `post_identity`,
also finds a placeholder keyed by the post's content id). The member's own share fills a placeholder of the same
post and nothing else. A tool that refetches a post's engagers rewrites its engagement rows: the member's
engagement comes back as an ordinary row, and rerunning the archive keeps it for placing again. Then turn the kept engagements whose author is now a lead into touches; it needs no archive:

```bash
python3 tools/import_linkedin_archive.py --client "<instance>" --place-pending            # plan
python3 tools/import_linkedin_archive.py --client "<instance>" --place-pending --execute  # write
```

It writes the same touch an archive run writes for a post it can place, so a rerun of either adds nothing.

## People who are not leads yet

By default (`--create-leads`; `--no-create-leads` leaves them out) everyone in a 1:1 chat that has something
importable, and everyone in an invitation, who is not a lead is made one, through the same
`upload_leads.ingest_row` the Connections file uses: matched by profile URL or member id first, so there is no
duplicate; the name from the archive fills a blank only. Each gets a `lead_sources` row of type
`founder_network_export` labelled `<operator> LinkedIn data export <date> (messages.csv | Invitations.csv)`.
A sender who appears only in the SPAM folder or in drafts is not made a lead. The tool writes no in-touch tag:
the DM rule (2+ messages from them or from the operator) is evaluated from the stored conversations by
`marketbase-operator-in-touch`, so run it afterwards; an invitee who never wrote is a lead and not "in touch".
Nothing is enriched here.

## If the instance also syncs through Unipile

`sync_operator_linkedin.py` stores the same messages and engagement under its own ids, and this tool cannot
tell its copy from yours afterwards. So the tool leaves alone anything newer than the Unipile sync's last
run ("left for it") and imports only the older history Unipile does not hold. A message Unipile kept only the
start of, or kept without its attachment, is recognised as the same message. Pass `--include-recent` to
import the newer ones anyway (an instance with no Unipile sync needs nothing: it has no watermark).

## What the tool will not do

- Tag anyone as in touch, or enrich anyone: those are `marketbase-operator-in-touch` and the enrichment skills.
- Import group chats, or anything it cannot place on a lead already in the instance.
- Write the archive anywhere. It is read in place, never extracted or copied.

## Verify

```sql
SELECT source_label, count(*) FROM lead_sources WHERE source_type = 'founder_network_export' GROUP BY 1;
SELECT disposition, count(*) FROM lead_touches WHERE source LIKE 'linkedin_archive:%' GROUP BY 1;
SELECT count(*) FROM lead_messages WHERE provider_message_id LIKE 'archive:%';
SELECT engagement_type, count(*) FROM post_engagements WHERE raw_data->>'_source' = 'linkedin_archive' GROUP BY 1;  -- kept
SELECT count(*) FROM posts WHERE (raw_data->>'_placeholder')::boolean AND poster_linkedin_url IS NULL;            -- not filled yet
```

## The one prompt

```text
Import my LinkedIn data archive into my MarketBase instance "<name>".
Use the marketbase-import-linkedin-archive skill. The zip is in ~/Downloads;
the full archive arrives about 24 hours after the basic one, so expect two.
1. Run the importer with --plan and show me the counts.
2. If they look right, run it again with --execute.
3. Do the same for the second zip when it is downloaded.
Read the zips where they are: never copy them, and never print message text,
names or profile URLs. Counts only.
Then tell me what was imported, what was read but not imported, and what is left.
```
