-- 127_vendor_approval.sql
-- Which paid or metered data vendors a script may call live, and in what order each job tries them.
--
-- Until now each script chose its own vendor in code, so a paid people search was added as a
-- "backup" that nobody had approved, and the cache layer had no way to refuse it. Two small tables
-- move that decision into the database, where every tool reads it and it changes without a code release:
--
--   vendor_approval  one row per (api, endpoint): may a LIVE call be made? endpoint '*' covers every
--                    endpoint of an api that has no row of its own. A (api, endpoint) pair with no row
--                    at all is refused. A cached read never needs an approval.
--   vendor_order     one row per (job, rank): the vendors a job tries, first to last. A job reads its
--                    own list instead of hard-coding one.
--
-- api_cache.cached_call reads vendor_approval before every live call (tools/marketbase/api_cache.py).
-- The first rows are loaded HERE, in the same file as the tables, so applying this migration is one atomic step per
-- instance: there is never a moment when the tables exist and are empty (which would refuse every live call).
-- Rows are ON CONFLICT DO NOTHING: a re-run, or a row changed since, is never overwritten. The list below is the
-- owner's decision of 2026-12-22; later changes are rows in the database, not edits to this file.
--
-- Additive and idempotent: two new tables, no existing row touched.
--
-- Rollback: nothing else references these tables. Callers that cannot read vendor_approval refuse the
-- live call (fail closed), so do not drop them while any tool still runs; a later migration may drop
-- them with IF EXISTS after the guard is removed.

CREATE TABLE IF NOT EXISTS vendor_approval (
    api          text        NOT NULL,
    endpoint     text        NOT NULL DEFAULT '*',
    allowed      boolean     NOT NULL,
    rationale    text        NOT NULL,
    approved_by  text        NOT NULL,
    approved_on  date        NOT NULL,
    PRIMARY KEY (api, endpoint)
);

CREATE TABLE IF NOT EXISTS vendor_order (
    job          text        NOT NULL,
    rank         integer     NOT NULL CHECK (rank > 0),
    api          text        NOT NULL,
    endpoint     text        NOT NULL DEFAULT '*',
    note         text,
    PRIMARY KEY (job, rank)
);

-- vendor_approval: live-call approvals
INSERT INTO vendor_approval (api, endpoint, allowed, rationale, approved_by, approved_on) VALUES
  ('up2data', '*', true, 'People, company and post lookups. Replaces saleleads and Fresh (the owner 2026-12-07); chosen again as the only people source on 2026-12-22 (decisions inbox card n-icypeas-rca-1222).', 'owner', '2026-12-22'),
  ('saleleads', '*', true, 'RapidAPI subscription, paid until the 2026-12-29 billing; from 2026-12-30 the sunset guard refuses live calls (the owner 2026-12-05, 2026-12-07).', 'owner', '2026-12-07'),
  ('fresh', '*', true, 'RapidAPI subscription, same as saleleads (the owner 2026-12-05, 2026-12-07).', 'owner', '2026-12-07'),
  ('fresh-linkedin-profile-data', '*', true, 'Same RapidAPI subscription as fresh.', 'owner', '2026-12-07'),
  ('icypeas', '/api/find-people/count', true, 'Free count call (no credits). The only Icypeas use allowed (decisions inbox card n-icypeas-rca-1222, 2026-12-22).', 'owner', '2026-12-22'),
  ('icypeas', '/api/a/actions/subscription-information', true, 'Free account read.', 'owner', '2026-12-22'),
  ('icypeas', '/api/find-people', false, 'Paid people search (0.02 credit a person). Refused: people lookups use Up2Data (decisions inbox card n-icypeas-rca-1222, 2026-12-22).', 'owner', '2026-12-22'),
  ('deepline', '*', false, 'Needs the owner''s yes for the exact use (rule of 2026-12-05). Earlier free-allowance uses (2026-12-06 seller counts, 2026-12-07 tip scorer) are withdrawn until he says yes again.', 'owner', '2026-12-22'),
  ('blitz', '*', false, 'Capped until 2027-01-05 and needs the owner''s yes for the exact use (rule of 2026-12-05; found 2026-12-22: 682 unapproved Blitz searches).', 'owner', '2026-12-22'),
  ('parallel', '*', false, 'Paid web research; needs the owner''s yes for the exact use (rule of 2026-12-05).', 'owner', '2026-12-22'),
  ('apollo', '*', false, 'Needs the owner''s yes for the exact use (rule of 2026-12-05).', 'owner', '2026-12-22'),
  ('moltsets', '*', false, 'Needs the owner''s yes for the exact use (rule of 2026-12-05).', 'owner', '2026-12-22'),
  ('clay', '*', true, 'Not a paid people-data vendor: own account, own data, or a free public source.', 'owner', '2026-12-22'),
  ('unipile', '*', true, 'Not a paid people-data vendor: own account, own data, or a free public source.', 'owner', '2026-12-22'),
  ('http', '*', true, 'Not a paid people-data vendor: own account, own data, or a free public source.', 'owner', '2026-12-22'),
  ('web', '*', true, 'Not a paid people-data vendor: own account, own data, or a free public source.', 'owner', '2026-12-22'),
  ('x', '*', true, 'Not a paid people-data vendor: own account, own data, or a free public source.', 'owner', '2026-12-22'),
  ('sessionize', '*', true, 'Not a paid people-data vendor: own account, own data, or a free public source.', 'owner', '2026-12-22'),
  ('mac_contacts', '*', true, 'Not a paid people-data vendor: own account, own data, or a free public source.', 'owner', '2026-12-22'),
  ('google_people', '*', true, 'Not a paid people-data vendor: own account, own data, or a free public source.', 'owner', '2026-12-22'),
  ('census', '*', true, 'Not a paid people-data vendor: own account, own data, or a free public source.', 'owner', '2026-12-22'),
  ('ats', '*', true, 'Not a paid people-data vendor: own account, own data, or a free public source.', 'owner', '2026-12-22'),
  ('ats_public', '*', true, 'Not a paid people-data vendor: own account, own data, or a free public source.', 'owner', '2026-12-22'),
  ('closely', '*', true, 'Own Closely subscription; no per-call cost.', 'owner', '2026-12-23'),
  ('unipile-gmail', '*', true, 'Own Unipile subscription (own mailbox); no per-call cost.', 'owner', '2026-12-23'),
  ('luma', '*', true, 'Own Luma account, free.', 'owner', '2026-12-23'),
  ('salesforce', '*', true, 'Own CRM access; no per-call cost.', 'owner', '2026-12-23'),
  ('salesforce_soql', '*', true, 'Own CRM access through the workspace; no per-call cost.', 'owner', '2026-12-23'),
  ('claude-cli', '*', true, 'Claude Code CLI signed in with the claude.ai subscription (checked 2026-12-23: authMethod claude.ai); not metered.', 'owner', '2026-12-23'),
  ('claude-reader', '*', true, 'Claude Code CLI on the subscription, same as claude-cli; not metered.', 'owner', '2026-12-23'),
  ('claude_plan', '*', true, 'Claude Code CLI on the subscription (''plan'' engine, API key stripped); not metered.', 'owner', '2026-12-23'),
  ('codex-cli', '*', true, 'Codex CLI signed in with ChatGPT (checked 2026-12-23: ''Logged in using ChatGPT''); not metered.', 'owner', '2026-12-23'),
  ('agy-cli', '*', true, 'Antigravity CLI on the owner''s Google account quota, not an API key; not metered.', 'owner', '2026-12-23'),
  ('openai', '*', false, 'Billed per call through an API key; only the subscription CLIs are allowed (answer of 2026-12-23).', 'owner', '2026-12-23'),
  ('anthropic', '*', false, 'Billed per call through an API key; only the subscription CLI is allowed (answer of 2026-12-23).', 'owner', '2026-12-23'),
  ('gemini', '*', false, 'Billed through an API key (free tier is capped); only the subscription CLI is allowed (answer of 2026-12-23).', 'owner', '2026-12-23'),
  ('perplexity', '*', false, 'Billed per call through an API key (answer of 2026-12-23).', 'owner', '2026-12-23'),
  ('loopster', '*', false, 'Paid research source; needs the owner''s yes for the exact use (answer of 2026-12-23).', 'owner', '2026-12-23'),
  ('exa', '*', false, 'Paid research source; needs the owner''s yes for the exact use (answer of 2026-12-23).', 'owner', '2026-12-23'),
  ('aiark', '*', false, 'Paid research source; needs the owner''s yes for the exact use (answer of 2026-12-23).', 'owner', '2026-12-23'),
  ('grok-cli', '*', false, 'The Grok CLI is not signed in on the agent box (2026-12-23); allow it when it is and billing is checked.', 'owner', '2026-12-23')
ON CONFLICT (api, endpoint) DO NOTHING;

-- vendor_order: one vendor order per job
INSERT INTO vendor_order (job, rank, api, endpoint, note) VALUES
  ('people_search', 1, 'up2data', '/v1/search/people/standard', 'People at a company page, by title. 1 credit per page of 25. The only paid source for people.'),
  ('company_info', 1, 'up2data', '/v1/companies/enrich', 'Industry and headcount of a company page. 1 credit.'),
  ('seller_count', 1, 'up2data', '/v1/search/people/standard', 'Seller-titled people at a company page. 1 credit per 25.'),
  ('people_count_free', 1, 'icypeas', '/api/find-people/count', 'Free count; a second opinion on a function''s size.')
ON CONFLICT (job, rank) DO NOTHING;

COMMENT ON TABLE vendor_approval IS
  'Live-call approvals per (api, endpoint); endpoint * = whole api. No row = refused. Read by api_cache.cached_call.';
COMMENT ON TABLE vendor_order IS
  'Vendor order per job, rank 1 first. Each (api, endpoint) here must also be allowed in vendor_approval to be called.';
