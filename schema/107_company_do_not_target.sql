-- 107_company_do_not_target.sql
-- A company-level "do not target" flag, so a de-scoped rival stays de-scoped.
--
-- The need: a company can be one whose people we may research but must not target (its salespeople may
-- be ingested and mined for public activity, but never handed to connection tracking or any other live
-- monitoring). Until now that lived as hand-removed per-lead tags, which the next audience backfill
-- recomputed and silently undid, because the audience rules know nothing about a company-level scope.
--
-- `do_not_target` is that fact, as a column the audience derivation can read. It is orthogonal to the
-- other axes on this table: `scope` (how close a competitor), `status` (conflict vetting),
-- `monitor_desired` (we chose to monitor it) and `rep_discovery` (how its reps are found). It means
-- "do not target"; it does NOT mean "do not research", so research data is kept and ACTIVITY_MINING
-- still applies.
--
-- Default false: no existing row changes behaviour. A row is set by a deliberate data write in the
-- instance that holds it, with the decider named in the writer's own provenance, never here.
--
-- Note for the company-link conversion (102/103): this column is not yet carried by
-- convert_company_relationship(); until the readers move to links, this column is where the audience
-- derivation reads it.

ALTER TABLE company_relationships
    ADD COLUMN IF NOT EXISTS do_not_target    boolean NOT NULL DEFAULT false;
ALTER TABLE company_relationships
    ADD COLUMN IF NOT EXISTS do_not_target_at timestamptz;

COMMENT ON COLUMN company_relationships.do_not_target IS
  'true = people at this company are never connection-tracking targets (research and activity mining stay allowed). Read by the audience derivation.';
