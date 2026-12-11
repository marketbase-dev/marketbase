-- 118_connector_maxed_tag.sql — a willing connector who has given all the introductions they will give (2026-12-11).
--
--   connector:maxed   the person was willing to make introductions (connector:willing) and has now reached their limit:
--                     do not ask them for more. notes = who said so, the date it happened, and what the earlier
--                     connector:willing tag said, so the history is not lost.
-- Definition only, like 111 and 116. The operator's own judgment is the only source; a tool never infers it.
-- tagged_at on the tag row records when the tag was applied; the date it HAPPENED goes in notes.

INSERT INTO tag_definitions (namespace, key, entity_type, layer, kind, description) VALUES
  ('connector', 'maxed', 'lead', 'attribute', 'decision',
   'This person was willing to make introductions and has now reached their limit: do not ask them for more. '
   'Replaces connector:willing. notes = who said so, the date it happened, and the earlier connector:willing note. '
   'The operator''s own judgment is the only source; a tool never infers this tag.')
ON CONFLICT DO NOTHING;
