-- Register the three MoltSets endpoints in enrichment_source_policy.
--
-- MoltSets is the B2B contact-data API that replaces Blitz's person enrichment (tools/moltsets.py). Its
-- calls were cached from the first one with no policy row, so api_cache warned on each and the cached
-- answers never expired. Keyed on the endpoint, as 057 explains: a swap to another tool must arrive as an
-- unregistered endpoint and warn, not inherit a window.
--
-- /reverse_linkedin_lookup, 30 days. A profile (title, employer, headline, location, business email and its
-- deliverability grade) drifts over months, not days, and every FOUND profile is a billed token, so a
-- shorter window re-bills what has barely changed. A MISS is cached as a successful lookup under the same
-- window, so a profile MoltSets does not hold is not asked for again within it.
-- /search_people, 7 days: the default for a new endpoint (decision of 2026-10-28, see 063). A search
-- answers "who matches today", and the free plan's search allowance is small and not renewed.
-- /get_account, 1 day: the smallest window the table allows (fresh_days must be > 0; NULL means
-- immutable). The answer is the live token balance and fair-use windows, true only now, so the client never
-- reads it from the cache (use_cache=False); the row exists so the call is registered, and each call is
-- still logged in enrichment_calls as the balance history.

INSERT INTO enrichment_source_policy (api, endpoint, fresh_days, rationale) VALUES
  ('moltsets', '/reverse_linkedin_lookup', 30,
   'MoltSets LinkedIn URL -> business profile (title, employer, headline, location, business email with a '
   'deliverability grade, firmographics). 1 token per FOUND record; a miss is free and cached as a '
   'successful lookup. Profiles drift over months, so 30 days.'),
  ('moltsets', '/search_people', 7,
   'MoltSets people search. Default window for a new endpoint (2026-10-28, see 063); the free plan''s '
   'search allowance is small and not renewed, so a repeat search is served from the cache.'),
  ('moltsets', '/get_account', 1,
   'MoltSets account state: plan, live token balance, fair-use windows. True only now, so callers pass '
   'use_cache=False and every call is logged as the balance history. 1 day is the smallest window the '
   'table allows (fresh_days > 0).')
ON CONFLICT (api, endpoint) DO NOTHING;
