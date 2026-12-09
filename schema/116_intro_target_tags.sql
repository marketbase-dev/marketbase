-- 116_intro_target_tags.sql — who the operator wants introduced, through whom, and what came of it (2026-12-09).
--
--   intro_target:ask_via   the operator wants an introduction to this person and will ask a friend for it.
--                          notes = the friend (LinkedIn URL and name), who agreed, and the date.
--   intro_target:declined  the person was asked (directly or through a friend) and turned the introduction down.
--                          notes = who asked, what they said, and the date.
-- Definitions only, like 111 and 114. Both are the operator's own record; a tool never infers them.
-- Good fit, gate result and score are NOT tags: they are assertions written by a versioned processor.

INSERT INTO tag_definitions (namespace, key, entity_type, layer, kind, description) VALUES
  ('intro_target', 'ask_via', 'lead', 'attribute', 'decision',
   'The operator wants an introduction to this person and will request it through a friend. '
   'notes = the friend (name and LinkedIn URL), the date, and that the friend agreed.'),
  ('intro_target', 'declined', 'lead', 'attribute', 'decision',
   'This person was asked for an introduction, directly or through a friend, and turned it down. '
   'Leave them out of introduction lists. notes = who asked, what the person said, and the date.')
ON CONFLICT DO NOTHING;
