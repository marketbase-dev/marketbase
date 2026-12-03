-- 109_lead_referrers_view.sql — who referred each person, as one reading of lead_introductions (099).
--
-- v_lead_referrers: one row per introduction of kind 'introduced', with the class it belongs to:
--   evidence     'inferred'   source starts 'inferred:' (tools/infer_referrers.py): a lead, not a fact
--                'confirmed'  anything else: a person said it, or a record verified it
--   directness   'indirect'   purpose starts 'indirect:' - the referrer did not introduce the person but
--                             organized the event, webinar or program they came through
--                'direct'     everything else
--   method, confidence, evidence_ids   parsed from an inferred row's note
--                ("method=<m>; confidence=<c>; evidence=<ids>"); null on a confirmed row.
-- Count "people with a referrer" as directness = 'direct'; an indirect row is a separate class and never
-- stands in for one. Read it instead of re-deriving the class from source and purpose.

CREATE OR REPLACE VIEW v_lead_referrers AS
SELECT x.id, x.by_lead_id AS referrer_lead_id, x.by_name AS referrer_name,
       x.whom_lead_id AS person_lead_id, x.whom_name AS person_name,
       CASE WHEN x.source LIKE 'inferred:%' THEN 'inferred' ELSE 'confirmed' END AS evidence,
       CASE WHEN x.purpose LIKE 'indirect:%' THEN 'indirect' ELSE 'direct' END AS directness,
       substring(x.source from '^inferred:(.*)$') AS method,
       substring(x.note from 'confidence=(high|medium|low)') AS confidence,
       substring(x.note from 'evidence=([^;|]*)') AS evidence_ids,
       x.to_name, x.for_collective_id, x.for_collective, x.purpose, x.happened_on, x.source, x.note, x.recorded_at
  FROM v_lead_introductions x
 WHERE x.kind = 'introduced';

COMMENT ON VIEW v_lead_referrers IS
    'Introductions of kind introduced, classed: evidence inferred or confirmed; directness direct or indirect (purpose starts "indirect:"). Count people with a referrer on directness = direct.';
