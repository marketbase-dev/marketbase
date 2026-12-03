-- 111_connector_warmth_tags.sql — how warm the operator's relationship with a person is, for introduction purposes.
--
-- A controlled vocabulary of three lead tags in the namespace `connector`. Rows in tag_definitions only; no
-- table, column or trigger changes. Exactly one of the three is on a person at a time; moving from one to another
-- is the operator's call and is written as a new tag, with a new note that carries who said so and when.
--
-- Scans of a person's network (Sales Navigator CONNECTION_OF searches, see docs/CONVENTIONS.md) skip a lead
-- tagged connector:cold, so no scan spend goes to the network of someone the operator has judged cold.

INSERT INTO tag_definitions (namespace, key, entity_type, layer, kind, description) VALUES
  ('connector', 'cold', 'lead', 'attribute', 'decision',
   'The operator has judged the relationship with this person cold: do not rely on them as a connector, and do '
   'not spend scans on their network. notes = who said so and when, e.g. "<operator> (chat, <date>): <reason>". '
   'The operator''s own judgment is the only source; a tool never infers this tag, and never removes it.'),
  ('connector', 'warm', 'lead', 'attribute', 'decision',
   'The operator has a good relationship with this person and has not yet asked them for introductions. '
   'notes = who said so and when. The operator''s own judgment is the only source; a tool never infers this tag.'),
  ('connector', 'willing', 'lead', 'attribute', 'decision',
   'This person has said they will help with introductions. notes = who heard it said and when (the person '
   'themselves said it; the note names the channel and the date). The operator''s own judgment is the only '
   'source; a tool never infers this tag.')
ON CONFLICT (namespace, key, entity_type) DO NOTHING;
