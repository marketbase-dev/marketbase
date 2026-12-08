-- 114_connector_pass_on_exploration_and_touch_base.sql — two relationship tags the operator already uses (2026-12-07).
--
--   connector:pass_on_exploration  the operator knows this person and does not want their network explored.
--   plan:touch_base                the operator has reached out (a DM) and is waiting; do not cold-approach.
-- Definitions only, like 111. Both are the operator's own judgment; a tool never infers them.

INSERT INTO tag_definitions (namespace, key, entity_type, layer, kind, description) VALUES
  ('connector', 'pass_on_exploration', 'lead', 'attribute', 'decision',
   'The operator knows this person and has decided not to explore their network. Scans of their network '
   '(CONNECTION_OF searches) skip them, like connector:cold, but this is not a judgment that the relationship is cold. '
   'notes = who said so and when.'),
  ('plan', 'touch_base', 'lead', 'attribute', 'decision',
   'The operator has contacted this person (usually a DM) to touch base and is waiting for the reply. Do not '
   'cold-approach or stage them in a campaign. notes = channel and date.')
ON CONFLICT DO NOTHING;
