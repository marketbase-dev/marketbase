-- Register two endpoints in enrichment_source_policy: the saleleads lists of the posts a person reacted to and
-- commented on.
--
-- They went into use on 2026-12-14 to read a helper's OWN engagement (the people whose posts the helper liked or
-- commented on) for the relationship-strength estimate, which until then only saw the helper's engagement when
-- another source happened to carry it. Pages are keyed on the vanity handle plus the vendor's pagination token
-- (the page number is ignored by the vendor: page 2 without a token returns page 1).
--
-- 7 days, the default for a new endpoint (2026-10-28, see 063). Page 1 moves every day (the newest reactions);
-- the older pages a token reaches do not change, but their tokens are re-issued from page 1, so a re-run after
-- the window starts again from a fresh page 1 and reaches the same history through new tokens.

INSERT INTO enrichment_source_policy (api, endpoint, fresh_days, rationale) VALUES
  ('saleleads', '/api/v1/user/reactions', 7,
   'Posts a person reacted to (20 a page, newest first, reaction type and the post with its author). Keyed on '
   'the vanity handle and the pagination token. Dates are relative on the vendor side, so approximate to the '
   'day. 1 request a page.'),
  ('saleleads', '/api/v1/user/comments', 7,
   'Comments a person wrote, with the post each is on and its author. Keyed on the vanity handle and the '
   'pagination token. 1 request a page.')
ON CONFLICT (api, endpoint) DO NOTHING;
