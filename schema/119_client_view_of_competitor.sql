-- 119_client_view_of_competitor.sql — how the CLIENT names and classifies a competitor (2026-12-11).
--
--   client_view:name      the name the client uses for this company ("OneStream", not the
--                         LinkedIn page's "OneStream Software"; "Oracle EPM Cloud" for a product
--                         line). Client-facing pages show it, linked to the company's LinkedIn page.
--   client_view:category  the client's own classification ("FP&A", "CFO office suite",
--                         "Month-end close", "Cash management").
--
-- Definitions only, like 116 and 117. Each is a decision on the company: one active row,
-- value = the client's text, decided_by = the client person who sent it, notes = where they
-- said it (the file or message). Where the client's label and ours differ
-- (company_relationships.scope = direct / adjacent), the client's wins on anything the client
-- reads (nimo, 2026-12-11). Ours stays as our own record; it is not overwritten.

INSERT INTO tag_definitions (namespace, key, entity_type, layer, kind, description) VALUES
  ('client_view', 'name', 'company', 'attribute', 'decision',
   'The name the client uses for this company, as the client wrote it. value = the name; '
   'notes = where the client wrote it. Client-facing pages show it instead of the LinkedIn page name.'),
  ('client_view', 'category', 'company', 'attribute', 'decision',
   'The client''s own classification of this competitor, as the client wrote it (e.g. FP&A, '
   'CFO office suite, Month-end close, Cash management). value = the label; notes = where the '
   'client wrote it. On client-facing pages it takes precedence over our direct / adjacent scope.')
ON CONFLICT DO NOTHING;
