---
name: marketbase-unipile-sync
description: Read and sync a member's connected LinkedIn account into a MarketBase instance through Unipile - 1st-degree connections, every direct message, and the likes and comments they received and made - and, optionally, their WhatsApp chats. Use when asked to sync, refresh or keep up to date a member's LinkedIn connections, DMs or engagement, to build a CRM from a connected LinkedIn account, or to schedule that sync.
argument-hint: "--client <instance> [--operator <display name>] [--refresh]"
---

# marketbase-unipile-sync

Unipile is a service a member connects their LinkedIn (and WhatsApp, Gmail) account to. It keeps its own
copy of that account's connections, chats and activity and serves it over an API. These tools read that
API and write the result into a MarketBase instance, so the member's network, conversations and
engagement become queryable rows with provenance, without the member exporting anything.

No Unipile? Use `marketbase-import-linkedin-archive` instead: the member's own LinkedIn data export,
no vendor, no account connection. The two can be combined (see the end).

## How safe is it, honestly

- **The tools only read.** They call Unipile's list and get endpoints. They never send a message or an
  invitation, never open a profile, never search.
- **What Unipile documents.** The list-relations reference says nothing about a stored copy and tells
  integrators to "consult provider limits and restrictions"; it documents a 429 for "the provider
  cannot accept any more requests". Do not read more into it than that.
- **What we observed (2026-12-02).** The connection list (200 per page), the chat list and the account
  status answered in 0.3 to 1.2 seconds. That fits a stored copy; it does not prove one.
- **Where the exposure is.** Connections, chats and messages are listings of what Unipile holds. The
  `received` and `made` stages also look up single posts and their reactions and comments, and those
  may reach LinkedIn through the member's account. They are the stages to run slowly, off-hours, on a
  schedule that re-reads only recent posts, and to stop if Unipile answers 429 (the tool waits and
  retries; do not loop around it).
- **Cost.** No Unipile call is metered by these tools (`cost` is recorded as 0). Your Unipile plan
  bills per connected account.

## Prerequisites

1. **A connected account.** The member connects LinkedIn in the Unipile dashboard. Its account id
   (about 22 characters) is on the account's page.
2. **Two secrets**, `UNIPILE_BASE_URL` (with scheme, your DSN) and `UNIPILE_API_KEY`, in the environment
   of the process. The tools also accept `UNIPILE_BASE_SERVER` + `UNIPILE_ACCESS_TOKEN`, the older
   spelling. They never print them.
3. **The database.** `MARKETBASE_DB_CONNSTRING` (or `MARKETBASE_URL`) in the environment, or a secret
   store: the toolkit looks for `secret_store.py` in `$MARKETBASE_SECRETS_DIR` and the plugin layout.
4. **A registered operator.** One active `outbound_operators` row with the Unipile account id:

```bash
python3 tools/register_operator.py --client "<instance>" --unipile-account-id <id>     # fills name and member id from Unipile
python3 tools/register_operator.py --client "<instance>" --list                        # check it is active
```

Run every command below from the MarketBase checkout (`git pull` it first), with the secrets in the
environment (`infisical run --projectId <id> -- ...`, or your own `env` wrapper; a machine identity
needs the `--projectId`). More than one LinkedIn operator on the
instance: add `--operator "<display name>"` to the sync stages and `--operator-name` to the connections
import.

## Order

```bash
# 1. Connections. Every 1st-degree connection becomes a lead.
python3 tools/import_founder_connections.py --client "<instance>"
# 2. Direct messages, every direction.
python3 tools/sync_operator_linkedin.py dms --client "<instance>" --refresh
# 3. Likes and comments the member received on their posts, then those they made on others' posts.
python3 tools/sync_operator_linkedin.py received --client "<instance>" --refresh
python3 tools/sync_operator_linkedin.py made     --client "<instance>" --refresh
# Counts, no Unipile call:
python3 tools/sync_operator_linkedin.py status --client "<instance>"
```

`--refresh` re-reads the listing pages to see new activity. Leave it off to replay what is already
stored (no Unipile call at all). The first run of `received` and `made` takes long (hundreds of posts,
thousands of single-post lookups): start it detached, read its log, and rerun if it stops; it resumes
from the stored pages.

## What each stage writes

| Stage | Tables | Source type or source | Notes |
| --- | --- | --- | --- |
| connections | `leads`, `lead_identities`, `lead_sources` | `lead_sources.source_type = 'founder_network_export'`, label `<operator> 1st-degree connections (Unipile sync)` | Upsert by canonical profile URL; an existing name and headline are never overwritten; the member id is filed through `lead_identity_claim`. One source row per connection per day, so a daily refresh adds one row per connection per day. No tag is added. |
| `dms` | `lead_conversations`, `lead_messages`, `lead_message_reactions` | none | One conversation per operator and lead; message bodies are kept. Only people already in `leads` (matched by member id); a chat with anyone else is counted ("chats with people not in leads") and waits in the stored pages. Group and organisation chats are skipped. No `they:replied` tag: these are personal chats. |
| `received` | `lead_touches` | `unipile:linkedin_post_reaction`, `unipile:linkedin_post_comment`, direction `inbound` | Only existing leads. |
| `made` | `lead_touches` | `unipile:linkedin_reaction_made`, `unipile:linkedin_comment_made`, direction `outbound` | Keyed on the post's author. A post Unipile cannot read (deleted, private, or not found) is counted as "post not readable" and cached so it is not asked twice. |

Every Unipile page is stored in `enrichment_calls` (`api = 'unipile'`) before it is read, so a crash, a
parsing fix or a rerun never reads Unipile again for a page already held. The connections import stores
its pages the same way (endpoint `/api/v1/users/relations`) but always fetches fresh unless you pass
`--from-cache`.

Two things to know about the data:

- A reaction has no time on LinkedIn. Its `touched_at` is the post's time and `raw.date_basis` says
  `post time`. Never read it as when they liked it.
- Everyone in `received`/`made` who is not yet a lead is not written. Run the connections import first:
  it is what makes most of them leads.

## Idempotent, and what a refresh costs

- Every stage is safe to rerun. Touches are unique on `(source, external_id)`; a chat is re-read only
  when its listing time is newer than the conversation's `last_synced_at`; a connection already recorded
  today is not recorded again.
- A refresh of a mature instance (11,100 connections, 4,000 chats, 360 own posts, measured 2026-12-02):
  connections 21 minutes (the page reads take about a minute; the rest is matching each connection to an
  existing lead against a remote database); `dms` 37 seconds; `received` 4 minutes; `made` 14 minutes
  (about 11,700 likes and comments, each on a post that is looked up once and then cached). `received`
  re-reads the engagement of posts newer than `--recent-days` (45); `made` re-reads the member's latest
  likes and comments.
- Database growth: one `lead_sources` row per connection per day of refresh, plus new messages and
  touches. Refresh connections weekly, not hourly.

## Schedule it

A daily or weekly job that runs the four commands above in order, with `--refresh`, from the checkout
(cron, launchd, a CI schedule). Give it the secrets from your secret store, run `git pull --ff-only`
first, and have it fail loudly: each command exits non-zero on an error. A serverless Postgres that
suspends when idle can drop the connection mid-run after about 5 minutes of waiting on Unipile; rerun
and it carries on.

## WhatsApp (optional)

For a connected WhatsApp account: register it (`register_operator.py --unipile-account-id <id>
--channel whatsapp`), set the sync policy (`tools/operator_chat_settings.py policy`), then
`python3 tools/sync_operator_chats.py --client "<instance>"`. 1:1 chats store messages; groups store
members, and messages only for groups the member marks to monitor (`operator_chat_settings.py monitor`).
Unipile lists at most the 400 most recently active WhatsApp groups (observed 2026-11-15; unconfirmed
with Unipile).

## Known limits (observed 2026-12-02)

- **The DM marker only moves when you refresh.** Without `--refresh` the chat list is read from the
  stored pages, so messages after the last run are not stored (on 2026-12-02 the marker was 16 days
  old). After `--refresh` the newest stored message equalled the newest chat Unipile listed, from the
  same morning: Unipile itself did not lag. Schedule with `--refresh`.
- **Messages and engagement only for existing leads.** A DM partner who is not a lead is counted, not
  stored. Add the connections first; for the people left over, add them as leads with your own rule.
- **Posts Unipile cannot read** (deleted, private, or not found) are counted and skipped: 1,072 of about
  11,700 likes and comments in the `made` run (9%). They are cached as unreadable, so they are not asked twice.
- **Reactions have no time of their own** (post time is used).
- **Unipile's copy is Unipile's.** Anything it has not synced, or that LinkedIn withholds from it, is
  not here. Compare against a LinkedIn data archive to see the gap.
- LinkedIn drops email, company and job title from the connections export on 2026-12-20 (dated note,
  not a Unipile fact). A Unipile connection record carries a name, headline and member id, not an email.

## Verify

```sql
SELECT source_label, count(*), max(source_date) FROM lead_sources
 WHERE source_type = 'founder_network_export' AND source_label LIKE '%(Unipile sync)' GROUP BY 1;
SELECT count(*), max(last_message_at), max(last_synced_at) FROM lead_conversations WHERE channel = 'linkedin';
SELECT source, direction, count(*), max(touched_at) FROM lead_touches WHERE source LIKE 'unipile:%' GROUP BY 1, 2;
SELECT endpoint, count(*), max(fetched_at) FROM enrichment_calls WHERE api = 'unipile' GROUP BY 1 ORDER BY 3 DESC;
```

## With the archive importer

Run the archive first for history older than Unipile holds, then these syncs for what is new. The
archive importer leaves alone anything newer than this sync's last run, so the two do not double up.

## The one prompt

```text
Set up a Unipile read-and-sync of my LinkedIn into my MarketBase instance "<name>".
Use the marketbase-unipile-sync skill. My Unipile account id is <id>; UNIPILE_BASE_URL
and UNIPILE_API_KEY are in my environment.
1. Check I have a registered operator (register_operator.py --list); register the account if not.
2. Import my connections, then sync my DMs, then the likes and comments I received and made,
   each with --refresh. Run the long ones detached and read their logs.
3. After each step print counts only (conversations, messages, touches, new leads, errors).
4. If Unipile answers 429, wait and resume; never loop around it.
Never print message text, names or profile URLs. Counts only.
Then tell me what was written, what was skipped, and how to schedule it weekly.
```
