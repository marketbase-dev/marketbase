---
name: marketbase-moltsets-enrich
description: Enrich an instance's leads with MoltSets (current title, headline, summary, location, employer firmographics, a graded business email), a few at a time, in priority tiers, with every response cached. Use when asked to enrich people or a network with MoltSets, to continue or check a MoltSets enrichment queue, to see the MoltSets token balance or plan limits, or after a MoltSets plan change.
argument-hint: "--client <instance> [--plan | --execute] [--tier N] [--max-records N]"
---

# marketbase-moltsets-enrich

MoltSets (https://developer.moltsets.com) turns a LinkedIn profile URL into a business profile: current role,
headline, LinkedIn summary, location, a business email with a deliverability grade, and the employer's
firmographics. It bills one token per FOUND record; a miss costs nothing.

Tools (all in `tools/`):

| Tool | Does |
|---|---|
| `moltsets.py` | the client: `account`, `enrich`, `search`. Cache-first, batches of up to 100, retries only 429 and 5xx |
| `moltsets_enrich_people.py` | fetch and apply for a tier (`--tier N`) or a file of leads (`--leads-file`) |
| `moltsets_queue.py` | the tier queue: sizes, `done X of Y`, and the run that works through it |

## The rules

- **The plan is read, never assumed.** Every run starts with `/get_account`. The token balance, the plan and every
  fair-use window come from it, and are re-read before each batch. Nothing in the code or this file names a limit.
  A free plan, a 1,000-per-5-hours plan and an unlimited plan all run the same commands.
- **A reserve of 5 tokens is never spent.** A batch is sized so that even if every URL is found the balance stays
  at or above it. `--max-records N` caps the records charged in this run; the default is the balance minus the reserve
  (no cap on an unlimited plan).
- **A used-up window is waited out, not failed.** The run sleeps until the reset time the API names and continues.
- **Every answer is stored before it is read.** One `enrichment_calls` row per profile URL (api `moltsets`, endpoint
  `/reverse_linkedin_lookup`), written in one transaction per batch. A miss is stored as a successful lookup, so it is
  not asked for again inside its policy window (30 days, schema 108). A URL the API refuses as `invalid_input` (seen
  with non-ASCII and leading-hyphen slugs) is stored the same way, with that status. A URL it does not answer (dropped for a
  limit) is not stored and goes to the back of the run. Nothing is written to a file.
- **Search is not part of the queue.** `/search_people` is cached but never called by the queue; the free plan's search
  allowance is small and not renewed (`moltsets.py account` shows what is left).

## The tiers

Built from stored data, each lead in its first tier only:

1. `operator_ties` signals of tier strong or medium.
2. People who reacted to the operator's own posts (a `lead_sources.source_label` ending ` (own posts)`, or the label given
   with `--own-posts-label`), kept when they are in the network, in touch, or have a matching title.
3. Tagged `operator:in_touch` with a matching title.
4. The rest of the network (`source_type` `founder_network_export`) with a matching title.
5. The rest of the network.

Inside a tier: strong ties before medium, ICP fit before connector fit before neither, then the most recent connection.
The title test is `ICP_TITLE_RE` and `CONNECTOR_TITLE_RE` in `tools/moltsets_queue.py` (CRO, chief revenue, VP / Head /
Director of sales, marketing, growth, revenue, demand gen, RevOps, sales operations, GTM, go-to-market, business
development, SDR, BDR; and venture, VC, investor, angel, general or managing partner, advisor, advisory, fractional,
consultant, consulting, agency, community, podcast, coach), applied to the title and the headline. It orders and tiers;
it judges no one. A lead whose URL is a member-URN form is looked up through a vanity URL held in `lead_identities`, else skipped.

## Commands

Run from the toolkit folder. Plans print counts only.

```bash
python3 tools/moltsets.py account --client "<instance>"                      # plan, balance, windows (free)
python3 tools/moltsets_queue.py --client "<instance>" --plan                 # tier N: done X of Y, tokens that would be used
python3 tools/moltsets_queue.py --client "<instance>" --execute              # tiers in order until the cap or the reserve
python3 tools/moltsets_queue.py --client "<instance>" --execute --tier 2     # only tier 2
python3 tools/moltsets_enrich_people.py --client "<instance>" --leads-file leads.txt --plan   # one lead id or URL per line
```

`done` counts leads that were looked up (found and applied, or confirmed absent); it is read from the data
(`moltsets_person` signals and cached lookups), so a re-run carries on exactly where the last one stopped.

## What a found profile writes (id-keyed, row counts asserted, fill-only)

- `signals`, enricher `moltsets_person`: the profile as returned, including the email's risk grade. Append-only: a new
  row only when the profile differs from the lead's latest one.
- `leads`: `current_title`, `headline`, `bio`, `current_company`, `current_company_url`, `city`, `country` (a 2-letter
  code, only for a known country name), only where the field is empty.
- `companies`: the employer, through `upsert_company_from_qualification` (matched on the LinkedIn slug, fill-only).
- `lead_identities`: the business email, additive, through `lead_identity_claim` only; no `verified_at` (the grade measures
  deliverability, not that the address is theirs). An address another lead already holds is counted and left with its
  owner. `leads.email` is never touched.

## The run record

Each `--execute` is recorded as an `assertions` observation, namespace `harvest`, key `moltsets_enrich`, on the operator's
own lead (found from the active LinkedIn operator in `outbound_operators`): lookups answered, profiles found, tokens
spent, plan, balance after, and `done of size` per tier. The database allows one active row per subject, namespace and
key, so a later run's row is refused with a message unless `--supersede-previous` is passed; that stamps the earlier row
removed ("superseded by <new id>") and keeps it as history.

## After a plan change

Nothing to edit. A paid plan only changes what `/get_account` reports (balance, windows); the next `--plan` shows it and
`--execute` uses it. On an unlimited plan the token cap disappears and only the fair-use windows pace the run. To finish the
queue: `python3 tools/moltsets_queue.py --client "<instance>" --execute --supersede-previous`.
