-- Register two endpoints in enrichment_source_policy: the saleleads full-profile read and the Fresh
-- company-by-URL read.
--
-- Both went into use on 2026-12-07 as the first readers of a person's profile and of an employer's company
-- page, replacing a flat-rate seat that stopped answering. They were cached from the first call with no
-- policy row, so api_cache warned on each and the cached answers never expired. Keyed on the endpoint, as
-- 057 explains: a swap to another tool must arrive as an unregistered endpoint and warn, not inherit a
-- window. 112 is left for an open change that already carries that number.
--
-- saleleads /api/v1/user/profile, 7 days. With its include flags the reply carries certifications, the
-- connection count and the full work history, so it answers "where does this person work now" as well as
-- "who are they". The employment clock is the shorter one and must win when a payload carries both, the
-- rule 053 set for Fresh /enrich-lead. 7 days is also the default for a new endpoint (2026-10-28, see 063).
-- fresh /get-company-by-linkedinurl, 90 days: the same lookup as saleleads /api/v1/company/profile (047)
-- and blitz /v2/enrichment/company (069), so the same window. Headcount, industry and headquarters move
-- far more slowly than a person's job.

INSERT INTO enrichment_source_policy (api, endpoint, fresh_days, rationale) VALUES
  ('saleleads', '/api/v1/user/profile', 7,
   'Saleleads full profile read keyed on the vanity handle. With include_certifications, '
   'include_follower_and_connection and include_experiences the reply carries certifications, the '
   'connection count and the work history, so it answers a current-employer question too: the employment '
   'window, as fresh /enrich-lead. One request plus one per include flag.'),
  ('fresh', '/get-company-by-linkedinurl', 90,
   'Fresh company page by LinkedIn URL: employees on LinkedIn, industry, HQ country. The same lookup as '
   'saleleads /api/v1/company/profile (047), so the same 90-day window. 1 credit.')
ON CONFLICT (api, endpoint) DO NOTHING;
