-- 112_relationship_strength_tag.sql — estimated relationship strength between a helper and a person in their network.
--
-- One assertion key in the namespace `network`, registered in tag_definitions. No table, column or trigger changes.
-- The row sits on the PERSON (the lead being scored); the key carries the helper: `relationship_strength:<helper lead id>`,
-- so one person can hold a strength for each helper who might introduce them. The tag_definitions row is the pattern
-- `network:relationship_strength`; written keys add the suffix, as `icp/buyer_title:<title>` does.
--
-- Written only by tools/estimate_relationship_strength.py, from stored data (a helper's post activity and engagers,
-- employment and education). Soft-removed and rewritten when the score changes; never deleted.

INSERT INTO tag_definitions (namespace, key, entity_type, layer, kind, description) VALUES
  ('network', 'relationship_strength', 'lead', 'attribute', 'observation',
   'Estimated relationship strength: 0-100, how well a helper (connector warmth willing) knows this person, from '
   'interaction (reactions, comments and reposts on each other''s posts) and shared context (same employer at the same '
   'time, same school and years, same YC batch). Written as network/relationship_strength:<helper lead id>; value = '
   'the score; notes = tool version, components and evidence. Versioned by the writing tool (asserted_by '
   'estimate_relationship_strength@<version>); the weights are defaults, not the operator''s. A tool estimate, never '
   'the operator''s judgement of a helper (that is connector warmth).')
ON CONFLICT (namespace, key, entity_type) DO NOTHING;
