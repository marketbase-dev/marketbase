-- Register four cached endpoints that had no enrichment_source_policy row.
--
-- Without a row, api_cache warns on every call and the cached response never
-- expires. Each endpoint below was already being cached; this only gives the
-- cache a window and a reason.
--
-- deepline / contextdev_get_web_competitors: a free lookup of the competitors a
--   company's own site and comparison pages name. A landscape changes over
--   months, not days, and the call costs nothing, so staleness (a competitor
--   that appeared or vanished), not spend, is the cost. 30 days. Keyed on the
--   TOOL rather than on "deepline", for the reason given in 057.
-- saleleads / cli:company-profile: the same lookup as '/api/v1/company/profile'
--   (047, 90 days) made through the Saleleads CLI. Same window, same reason.
-- saleleads / cli:list-people: one page of a company's people. It feeds exec
--   sweeps, where a replayed page shows someone who has left, so it gets a
--   shorter window than the profile: 14 days.
-- unipile / /api/v1/accounts: the list of connected accounts and their status.
--   Used to check whether an account has linked or dropped, which is exactly
--   the question a replay answers wrongly. 7 days is the default for a new
--   endpoint (decision of 2026-10-28, see 063); a caller that needs the live
--   answer passes max_age_days explicitly.

INSERT INTO enrichment_source_policy (api, endpoint, fresh_days, rationale) VALUES
  ('deepline', 'contextdev_get_web_competitors', 30,
   'Deepline tool contextdev_get_web_competitors: competitors named on a '
   'company''s own site and comparison pages. Free. A landscape moves over '
   'months, so 30 days. Keyed on the TOOL so a swap to another tool cannot '
   'inherit this window.'),
  ('saleleads', 'cli:company-profile', 90,
   'Saleleads company-profile through the CLI: the same lookup as '
   '/api/v1/company/profile (047), so the same 90-day window.'),
  ('saleleads', 'cli:list-people', 14,
   'One page of a company''s people from Saleleads, used by exec sweeps. A '
   'replayed page can show someone who has left, so a shorter window than the '
   'company profile.'),
  ('unipile', '/api/v1/accounts', 7,
   'Connected-account list and status. Read to check whether an account has '
   'linked or dropped, so a replay answers the wrong question; 7 days is the '
   'default for a new endpoint (2026-10-28, see 063). Pass max_age_days for a '
   'live answer.')
ON CONFLICT (api, endpoint) DO NOTHING;
