-- 110_lead_introductions_supported.sql — a third kind of link between two people: one SUPPORTS the operator
-- in a deal or relationship with the other. And a way to say an introduction was tried and did not convert.
--
-- lead_introductions.kind gains 'supported' (the check is replaced; no row changes):
--   by           the supporter, who helps the operator
--   whom         the other party: the person the deal or relationship is with
--   to_operator  the operator being helped (required for this kind)
--   purpose      free text, such as 'deal support'; note and happened_on as for any row
-- It is not an introduction. The supporter did not put anyone in touch with anyone, so a 'supported' row is
-- never a referrer: v_lead_referrers (109) reads kind = 'introduced' only and v_lead_supporters (below) reads
-- kind = 'supported' only. tools/infer_referrers.py never writes one.
--
-- An introduction that was tried and did not lead to the contact keeps kind 'introduced' and a purpose that starts
-- 'attempted:' (for example 'attempted: did not convert'). It is a fact about the person who tried, but it is not
-- the referrer, so v_lead_referrers leaves it out and v_lead_introduction_attempts lists it.

ALTER TABLE lead_introductions DROP CONSTRAINT IF EXISTS lead_introductions_kind_check;
ALTER TABLE lead_introductions ADD CONSTRAINT lead_introductions_kind_check
    CHECK (kind IN ('introduced', 'nominated', 'supported'));

ALTER TABLE lead_introductions DROP CONSTRAINT IF EXISTS lead_introductions_supported_operator;
ALTER TABLE lead_introductions ADD CONSTRAINT lead_introductions_supported_operator
    CHECK (kind <> 'supported' OR to_operator IS NOT NULL);

COMMENT ON COLUMN lead_introductions.kind IS
    'introduced: by put whom in touch with the to side. nominated: by suggested whom for something. supported: by helps the operator (to_operator) in a deal or relationship with whom; never a referrer.';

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
 WHERE x.kind = 'introduced'
   AND COALESCE(x.purpose, '') NOT LIKE 'attempted:%';

COMMENT ON VIEW v_lead_referrers IS
    'Introductions of kind introduced that took place, classed: evidence inferred or confirmed; directness direct or indirect (purpose starts "indirect:"). Tried-and-failed ones (purpose starts "attempted:") and kind supported are not referrers and are not here. Count people with a referrer on directness = direct.';

CREATE OR REPLACE VIEW v_lead_supporters AS
SELECT x.id, x.whom_lead_id AS person_lead_id, x.whom_name AS person_name,
       x.by_lead_id AS supporter_lead_id, x.by_name AS supporter_name,
       x.to_operator AS operator, x.purpose, x.happened_on, x.source, x.note, x.recorded_at
  FROM v_lead_introductions x
 WHERE x.kind = 'supported';

COMMENT ON VIEW v_lead_supporters IS
    'For each person: who supports the operator in a deal or relationship with them (lead_introductions kind supported). Not referrers.';

CREATE OR REPLACE VIEW v_lead_introduction_attempts AS
SELECT x.id, x.by_lead_id AS referrer_lead_id, x.by_name AS referrer_name,
       x.whom_lead_id AS person_lead_id, x.whom_name AS person_name,
       x.to_name, x.purpose, x.happened_on, x.source, x.note, x.recorded_at
  FROM v_lead_introductions x
 WHERE x.kind = 'introduced' AND x.purpose LIKE 'attempted:%';

COMMENT ON VIEW v_lead_introduction_attempts IS
    'Introductions that were tried and did not convert (kind introduced, purpose starts "attempted:"). Not in v_lead_referrers.';
