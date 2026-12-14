-- 122_prospect_disqualified.sql - a prospect the operator has ruled out, kept apart from one put off for later (2026-12-14).
--
-- The house instance's prospect stages (103) had prospect_candidate, prospect and prospect_deferred. Deferred was the
-- only way to take a company off the prospect list, so "not now" and "not a fit" read the same: a prospect put off
-- because of whom it sells to for the time being, and one ruled out because the company is struggling, were stored alike.
--
--   relationship/prospect_deferred      a prospect put off for later; it may come back. notes = why and until when.
--   relationship/prospect_disqualified  a prospect ruled out: do not pursue it. notes = why, who decided, when.
--
-- Definition only, like 116, 118 and 121: written through set_company_relationship() like the other prospect stages.
-- The description of prospect_deferred is sharpened to say it may come back; its key and kind do not change.
--
-- Rollback: nothing reads the registry row except the door's registration check. To retire it, a later migration sets
-- retired_message (and deprecated_by when a replacement exists); rows are never deleted.

INSERT INTO tag_definitions (namespace, key, entity_type, layer, description, kind) VALUES
  ('relationship', 'prospect_deferred', 'company_edge', 'relationship',
   'The from-company was a prospect of the to-company and is put off for later; it may come back. '
   'notes = why and, when known, until when. Live marker.', NULL),
  ('relationship', 'prospect_disqualified', 'company_edge', 'relationship',
   'The from-company was a prospect or candidate of the to-company and is ruled out: do not pursue it. '
   'notes = why, who decided and when. Live marker.', NULL)
ON CONFLICT (namespace, key, entity_type) DO UPDATE
   SET description = EXCLUDED.description, layer = EXCLUDED.layer, kind = EXCLUDED.kind;
