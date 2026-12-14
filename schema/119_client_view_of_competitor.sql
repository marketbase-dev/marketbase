-- 119_client_view_of_competitor.sql: what the CLIENT's own competitor list says about a company (2026-12-11).
--
-- The client's list is a source, so everything read from it is an OBSERVATION (072): what the
-- source showed, citing the cached read of the file (enrichment_calls) as its evidence. The file
-- itself lives in enrichment_calls (raw text in `response`), never on disk and never only in a
-- chat, so nobody needs to open it again except to inspect the source.
--
--   client_view:name         the name the client wrote ("Acme", not the LinkedIn page's
--                            "Acme Software Inc."; "Acme Planning Cloud" for a product line).
--                            Client-facing pages show it, linked to the company's LinkedIn page.
--   client_view:category     the client's own label (e.g. "Route planning", "Fleet tracking").
--                            Client-facing pages show it.
--   client_view:description  the client's own words on why the company competes.
--   client_view:domain       the web domain the client gave.
--   client_view:requested    the client asked Tipline to cover this company (a pick marked in a
--                            file the client sent back). value = what they asked for.
--
-- OUR classification stays ours: company_relationships.scope (direct / adjacent), deduced from
-- these observations and citing them in its source. Where the client's label and ours differ,
-- the client's wins on anything the client reads.
--
-- An earlier draft of this migration (applied to one instance only, never merged) registered name
-- and category as decisions; the upsert below turns them into observations.
--
-- Rollback: a later migration retires the keys (tag_definitions.deprecated_by). Rows are never
-- deleted, here or in assertions.

INSERT INTO tag_definitions (namespace, key, entity_type, layer, kind, description) VALUES
  ('client_view', 'name', 'company', 'attribute', 'observation',
   'The name the client''s own competitor list uses for this company. value = the name as written; '
   'notes = where in the file. Evidence: the cached read of the file. Client-facing pages show it.'),
  ('client_view', 'category', 'company', 'attribute', 'observation',
   'The client''s own label for this competitor (e.g. Route planning, Fleet tracking). '
   'value = the label as written. Evidence: the cached read of the file. Client-facing '
   'pages show it in place of our direct / adjacent scope.'),
  ('client_view', 'description', 'company', 'attribute', 'observation',
   'The client''s own words on why this company competes with them. value = the text as written. '
   'Evidence: the cached read of the file.'),
  ('client_view', 'domain', 'company', 'attribute', 'observation',
   'The web domain the client''s list gives for this company. value = the domain as written. '
   'Evidence: the cached read of the file.'),
  ('client_view', 'requested', 'company', 'attribute', 'observation',
   'The client asked Tipline to cover this company: a pick marked in a file the client sent back. '
   'value = what was asked (e.g. sellers); notes = the cell and its mark. Evidence: the cached read of the file.')
ON CONFLICT (namespace, key, entity_type) DO UPDATE
  SET kind = EXCLUDED.kind, layer = EXCLUDED.layer, description = EXCLUDED.description;
