-- 124_missions_attempts_touchpoints.sql
-- Network selling, tracked: what the operator wants with each person, every try at it, and
-- every interaction along the way, with a full history of how each record moved.
--
--   mission     the lasting goal with one person. Two kinds today: 'prospect' (make this
--               person a client) and 'connector' (have this person introduce the operator).
--               The same person can hold one of each. A mission survives a failed try.
--   attempt     one try at a prospect mission: through one connector (via_mission_id, the
--               connector's own mission), or direct (via_mission_id NULL). An attempt can
--               fail and a new one be opened through another connector.
--   touchpoint  one interaction: a message, a meeting set, a meeting held, an introduction
--               asked or made. Done (occurred_at) or planned (due_at only). A planned one is
--               closed by the done one that names it in fulfills_id.
--   stage change  one row per stage a mission or attempt entered, written by a trigger, so
--               no caller can move a stage without leaving the trace.
--
-- Kinds, stages and goals are rows, not CHECKs or enums: a new mission kind, stage or
-- touchpoint kind is an INSERT into its definition table.
--
-- What stays where it is: how strong a relationship is (the connector tags, relationship
-- strength assertions) is the operator's judgement and is not a stage. A stage says where
-- things stand; it never replaces that judgement.
--
-- Nothing here is deleted or rewritten. A touchpoint recorded wrongly is marked removed
-- (removed_at, removed_by, removed_reason) and a correct one inserted. stage_changes
-- refuses UPDATE and DELETE; missions, attempts and touchpoints refuse DELETE.

-- ── 1. definitions ───────────────────────────────────────────────────────────
-- DECIDED BY THE OWNER 2026-12-16: the names (mission, attempt, touchpoint), the two mission
-- kinds, and the stage lists seeded below. A later stage is a new row, never an edit of these.

CREATE TABLE IF NOT EXISTS mission_stages (
    kind         text    NOT NULL,                 -- the mission kind this stage belongs to
    stage        text    NOT NULL,
    position     integer NOT NULL,                 -- order on a board, low to high
    is_terminal  boolean NOT NULL DEFAULT false,   -- true: nothing more is expected to happen
    description  text    NOT NULL,
    PRIMARY KEY (kind, stage)
);

INSERT INTO mission_stages (kind, stage, position, is_terminal, description) VALUES
  ('prospect',  'found',          10, false, 'Identified as someone worth reaching. Nothing sent yet.'),
  ('prospect',  'contacted',      20, false, 'The operator, or a connector on the operator''s behalf, reached out.'),
  ('prospect',  'replied',        30, false, 'The person answered.'),
  ('prospect',  'meeting_booked', 40, false, 'A meeting is on the calendar.'),
  ('prospect',  'met',            50, false, 'The meeting took place.'),
  ('prospect',  'qualifying',     60, false, 'Both sides are checking whether there is a fit.'),
  ('prospect',  'proposal',       70, false, 'Terms are in front of the person.'),
  ('prospect',  'won',            80, true,  'The person''s company became a client.'),
  ('prospect',  'lost',           90, true,  'The person said no.'),
  ('prospect',  'deferred',       91, true,  'Not now. Come back later; notes say when.'),
  ('prospect',  'disqualified',   92, true,  'Not a fit after all.'),
  ('connector', 'found',          10, false, 'Identified as someone who could introduce the operator. Not asked.'),
  ('connector', 'asked',          20, false, 'The operator asked whether the person would make introductions.'),
  ('connector', 'willing',        30, false, 'The person agreed to make introductions.'),
  ('connector', 'made_intro',     40, false, 'The person has made at least one introduction.'),
  ('connector', 'maxed',          80, true,  'Everyone worth asking this person for has been asked.'),
  ('connector', 'declined',       90, true,  'The person said no to making introductions.'),
  ('connector', 'cold',           91, true,  'No answer, or the relationship is too thin to ask.')
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS attempt_stages (
    stage        text    PRIMARY KEY,
    position     integer NOT NULL,
    is_terminal  boolean NOT NULL DEFAULT false,
    description  text    NOT NULL
);

INSERT INTO attempt_stages (stage, position, is_terminal, description) VALUES
  ('candidate',        10, false, 'A possible way to the person. The operator has not decided to use it.'),
  ('planned',          20, false, 'The operator decided to try this way. Nothing asked yet.'),
  ('asked',            30, false, 'The operator asked the connector for the introduction, or wrote to the person directly.'),
  ('connector_agreed', 40, false, 'The connector said yes to this introduction.'),
  ('intro_sent',       50, false, 'The connector sent the introduction.'),
  ('target_replied',   60, false, 'The person answered.'),
  ('meeting',          70, true,  'A meeting was set through this attempt. The mission carries on from here.'),
  ('declined',         90, true,  'The connector or the person said no.'),
  ('stalled',          91, true,  'No answer after follow-up. Try another way.')
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS touchpoint_kinds (
    kind                text    PRIMARY KEY,
    position            integer NOT NULL,
    counts_as_activity  boolean NOT NULL DEFAULT true,  -- counted toward the operator's activity goal
    description         text    NOT NULL
);

INSERT INTO touchpoint_kinds (kind, position, counts_as_activity, description) VALUES
  ('messaged',        10, true,  'The actor wrote to the person. One per person, channel and day, however many messages.'),
  ('called',          20, true,  'A phone or video call that was not a scheduled meeting.'),
  ('meeting_set',     30, true,  'A meeting was put on the calendar. Dated the day it was set, not the day it takes place.'),
  ('met',             40, true,  'A meeting took place.'),
  ('intro_requested', 50, true,  'The operator asked a connector to introduce a person. The attempt names that person.'),
  ('intro_made',      60, true,  'A connector introduced the operator to the person. actor is connector.'),
  ('replied',         70, false, 'The person wrote back. actor is counterpart. Not the operator''s own activity.')
ON CONFLICT DO NOTHING;

-- ── 2. missions and attempts ─────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS missions (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    lead_id              uuid NOT NULL REFERENCES leads(id),
    kind                 text NOT NULL,
    stage                text NOT NULL,
    stage_changed_at     timestamptz NOT NULL DEFAULT now(),
    stage_changed_by     text,
    stage_reason         text,                 -- why the mission is in this stage
    stage_touchpoint_id  uuid,                 -- the touchpoint that caused it, when one did
    opened_at            timestamptz NOT NULL DEFAULT now(),
    opened_by            text NOT NULL,
    notes                text,
    merged_from_lead_id  uuid,                 -- set by merge_lead() when the row was re-pointed
    FOREIGN KEY (kind, stage) REFERENCES mission_stages (kind, stage)
);
-- One mission of each kind per person. merge_lead() leaves a colliding one on the duplicate.
CREATE UNIQUE INDEX IF NOT EXISTS uq_missions_lead_kind ON missions (lead_id, kind);
CREATE INDEX IF NOT EXISTS idx_missions_kind_stage ON missions (kind, stage);

CREATE TABLE IF NOT EXISTS attempts (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    mission_id           uuid NOT NULL REFERENCES missions(id),   -- the prospect mission being tried
    via_mission_id       uuid REFERENCES missions(id),            -- the connector's mission; NULL = direct
    stage                text NOT NULL REFERENCES attempt_stages (stage),
    stage_changed_at     timestamptz NOT NULL DEFAULT now(),
    stage_changed_by     text,
    stage_reason         text,
    stage_touchpoint_id  uuid,
    opened_at            timestamptz NOT NULL DEFAULT now(),
    opened_by            text NOT NULL,
    notes                text,
    CHECK (via_mission_id IS NULL OR via_mission_id <> mission_id)
);
CREATE INDEX IF NOT EXISTS idx_attempts_mission ON attempts (mission_id);
CREATE INDEX IF NOT EXISTS idx_attempts_via ON attempts (via_mission_id);

-- An attempt tries a prospect mission, and goes through a connector mission.
CREATE OR REPLACE FUNCTION attempts_check_mission_kinds() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_kind text;
BEGIN
    SELECT kind INTO v_kind FROM missions WHERE id = NEW.mission_id;
    IF v_kind IS DISTINCT FROM 'prospect' THEN
        RAISE EXCEPTION 'attempts.mission_id % is a % mission; an attempt tries a prospect mission',
            NEW.mission_id, coalesce(v_kind, 'missing') USING ERRCODE = '23514';
    END IF;
    IF NEW.via_mission_id IS NOT NULL THEN
        SELECT kind INTO v_kind FROM missions WHERE id = NEW.via_mission_id;
        IF v_kind IS DISTINCT FROM 'connector' THEN
            RAISE EXCEPTION 'attempts.via_mission_id % is a % mission; an attempt goes through a connector mission',
                NEW.via_mission_id, coalesce(v_kind, 'missing') USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_attempts_check_mission_kinds ON attempts;
CREATE TRIGGER trg_attempts_check_mission_kinds
    BEFORE INSERT OR UPDATE OF mission_id, via_mission_id ON attempts
    FOR EACH ROW EXECUTE FUNCTION attempts_check_mission_kinds();

-- ── 3. touchpoints ───────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS touchpoints (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    mission_id      uuid NOT NULL REFERENCES missions(id),   -- who it was with, and in which capacity
    attempt_id      uuid REFERENCES attempts(id),            -- the attempt it belongs to, when it does
    kind            text NOT NULL REFERENCES touchpoint_kinds (kind),
    actor           text NOT NULL DEFAULT 'operator'
                    CHECK (actor IN ('operator', 'connector', 'counterpart')),
    channel         text,                    -- whatsapp, linkedin, email, phone, in_person, calendar
    occurred_at     timestamptz,             -- when it happened; NULL while it is only planned
    due_at          timestamptz,             -- when a planned one should happen
    fulfills_id     uuid REFERENCES touchpoints(id),   -- the planned touchpoint this one closes
    source          text NOT NULL,           -- 'dictated', or the table a sync derived it from
    source_ref      text,                    -- the source's own key; (source, source_ref, kind) is unique
    notes           text,
    recorded_at     timestamptz NOT NULL DEFAULT now(),
    recorded_by     text NOT NULL,
    removed_at      timestamptz,
    removed_by      text,
    removed_reason  text,
    CHECK (occurred_at IS NOT NULL OR due_at IS NOT NULL),
    CHECK ((removed_at IS NULL) = (removed_by IS NULL))
);
-- A sync is idempotent on its own key. Removed rows keep their key, so a touchpoint the
-- operator removed is not derived again on the next run.
CREATE UNIQUE INDEX IF NOT EXISTS uq_touchpoints_source_ref
    ON touchpoints (source, source_ref, kind) WHERE source_ref IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_touchpoints_mission ON touchpoints (mission_id, occurred_at);
CREATE INDEX IF NOT EXISTS idx_touchpoints_occurred ON touchpoints (occurred_at) WHERE removed_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_touchpoints_due ON touchpoints (due_at)
    WHERE occurred_at IS NULL AND removed_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_touchpoints_fulfills ON touchpoints (fulfills_id) WHERE fulfills_id IS NOT NULL;

-- ── 4. stage history, written by trigger ─────────────────────────────────────

CREATE TABLE IF NOT EXISTS stage_changes (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    mission_id     uuid REFERENCES missions(id),
    attempt_id     uuid REFERENCES attempts(id),
    from_stage     text,                     -- NULL on the row that records the opening
    to_stage       text NOT NULL,
    changed_at     timestamptz NOT NULL,
    changed_by     text NOT NULL,
    reason         text,
    touchpoint_id  uuid REFERENCES touchpoints(id),
    recorded_at    timestamptz NOT NULL DEFAULT now(),
    CHECK (num_nonnulls(mission_id, attempt_id) = 1)
);
CREATE INDEX IF NOT EXISTS idx_stage_changes_mission ON stage_changes (mission_id, changed_at) WHERE mission_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_stage_changes_attempt ON stage_changes (attempt_id, changed_at) WHERE attempt_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_stage_changes_changed_at ON stage_changes (changed_at);

-- A stage change always carries its own time, author, reason and touchpoint, never the
-- previous stage's. "Restated" cannot be read from the values: the same author moves two
-- stages running, and two backdated moves can share one time. So a column-specific trigger
-- (it fires only when its column is in the UPDATE's SET list) notes which of the four the
-- caller wrote, for this row, and the stamp below reads and clears the note.
CREATE OR REPLACE FUNCTION stage_mark_restated() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_said text := coalesce(current_setting('marketbase.stage_restated', true), '');
BEGIN
    PERFORM set_config('marketbase.stage_restated',
                       CASE WHEN v_said LIKE NEW.id::text || ':%' THEN v_said || ',' || TG_ARGV[0]
                            ELSE NEW.id::text || ':' || TG_ARGV[0] END, true);
    RETURN NEW;
END;
$$;

-- BEFORE: what the caller did not write on a stage move gets the wall-clock time, the
-- connection's marketbase.actor, and no reason or touchpoint. The four stage fields change
-- only with a stage move, so the row and its history cannot drift apart. A mission never
-- changes kind.
CREATE OR REPLACE FUNCTION stage_row_stamp() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_actor text := nullif(current_setting('marketbase.actor', true), '');
    v_said  text;
    v_cols  text[] := '{}';
BEGIN
    IF TG_OP = 'INSERT' THEN
        NEW.stage_changed_by := coalesce(NEW.stage_changed_by, NEW.opened_by, v_actor, 'unrecorded');
        RETURN NEW;
    END IF;
    v_said := coalesce(current_setting('marketbase.stage_restated', true), '');
    IF v_said <> '' THEN
        IF v_said LIKE NEW.id::text || ':%' THEN
            v_cols := string_to_array(split_part(v_said, ':', 2), ',');
        END IF;
        PERFORM set_config('marketbase.stage_restated', '', true);
    END IF;
    IF TG_TABLE_NAME = 'missions' THEN
        IF NEW.kind IS DISTINCT FROM OLD.kind THEN
            RAISE EXCEPTION 'a mission never changes kind (% to %): open a mission of the other kind', OLD.kind, NEW.kind
                USING ERRCODE = '0A000';
        END IF;
    END IF;
    IF NEW.stage IS NOT DISTINCT FROM OLD.stage THEN
        IF NEW.stage_changed_at IS DISTINCT FROM OLD.stage_changed_at
           OR NEW.stage_changed_by IS DISTINCT FROM OLD.stage_changed_by
           OR NEW.stage_reason IS DISTINCT FROM OLD.stage_reason
           OR NEW.stage_touchpoint_id IS DISTINCT FROM OLD.stage_touchpoint_id THEN
            RAISE EXCEPTION 'the time, author, reason and touchpoint of a stage change only with a stage move (% %)',
                TG_TABLE_NAME, NEW.id USING ERRCODE = '0A000';
        END IF;
        RETURN NEW;
    END IF;
    IF NOT ('at' = ANY (v_cols)) OR NEW.stage_changed_at IS NULL THEN
        NEW.stage_changed_at := clock_timestamp();
    END IF;
    IF NOT ('by' = ANY (v_cols)) OR NEW.stage_changed_by IS NULL THEN
        NEW.stage_changed_by := coalesce(v_actor, 'unrecorded');
    END IF;
    IF NOT ('reason' = ANY (v_cols)) THEN
        NEW.stage_reason := NULL;
    END IF;
    IF NOT ('touchpoint' = ANY (v_cols)) THEN
        NEW.stage_touchpoint_id := NULL;
    END IF;
    RETURN NEW;
END;
$$;

-- AFTER: one stage_changes row for the opening and for every stage entered after it.
CREATE OR REPLACE FUNCTION stage_row_log() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.stage IS NOT DISTINCT FROM OLD.stage THEN
        RETURN NULL;
    END IF;
    -- recorded_at is the wall clock, so several moves in one transaction keep their order.
    INSERT INTO stage_changes (mission_id, attempt_id, from_stage, to_stage,
                               changed_at, changed_by, reason, touchpoint_id, recorded_at)
    VALUES (CASE WHEN TG_TABLE_NAME = 'missions' THEN NEW.id END,
            CASE WHEN TG_TABLE_NAME = 'attempts' THEN NEW.id END,
            CASE WHEN TG_OP = 'UPDATE' THEN OLD.stage END,
            NEW.stage, NEW.stage_changed_at, NEW.stage_changed_by,
            NEW.stage_reason, NEW.stage_touchpoint_id, clock_timestamp());
    RETURN NULL;
END;
$$;

-- BEFORE row triggers fire in name order: the four "_0_" markers, then the stamp.
DO $$
DECLARE t text; c record;
BEGIN
  FOREACH t IN ARRAY ARRAY['missions', 'attempts'] LOOP
    FOR c IN SELECT * FROM (VALUES ('at', 'stage_changed_at'), ('by', 'stage_changed_by'),
                                   ('reason', 'stage_reason'), ('touchpoint', 'stage_touchpoint_id')) v(tag, col) LOOP
      EXECUTE format('DROP TRIGGER IF EXISTS trg_%s_stage_0_%s ON %I', t, c.tag, t);
      EXECUTE format('CREATE TRIGGER trg_%s_stage_0_%s BEFORE UPDATE OF %I ON %I '
                     'FOR EACH ROW EXECUTE FUNCTION stage_mark_restated(%L)', t, c.tag, c.col, t, c.tag);
    END LOOP;
  END LOOP;
END $$;

DROP TRIGGER IF EXISTS trg_missions_stage_stamp ON missions;
CREATE TRIGGER trg_missions_stage_stamp BEFORE INSERT OR UPDATE ON missions
    FOR EACH ROW EXECUTE FUNCTION stage_row_stamp();
DROP TRIGGER IF EXISTS trg_missions_stage_log ON missions;
CREATE TRIGGER trg_missions_stage_log AFTER INSERT OR UPDATE ON missions
    FOR EACH ROW EXECUTE FUNCTION stage_row_log();
DROP TRIGGER IF EXISTS trg_attempts_stage_stamp ON attempts;
CREATE TRIGGER trg_attempts_stage_stamp BEFORE INSERT OR UPDATE ON attempts
    FOR EACH ROW EXECUTE FUNCTION stage_row_stamp();
DROP TRIGGER IF EXISTS trg_attempts_stage_log ON attempts;
CREATE TRIGGER trg_attempts_stage_log AFTER INSERT OR UPDATE ON attempts
    FOR EACH ROW EXECUTE FUNCTION stage_row_log();

CREATE OR REPLACE FUNCTION stage_changes_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'stage_changes is append-only: % refused. Record a correction as a new stage change.',
        TG_OP USING ERRCODE = '0A000';
END;
$$;

DROP TRIGGER IF EXISTS trg_stage_changes_append_only ON stage_changes;
CREATE TRIGGER trg_stage_changes_append_only BEFORE UPDATE OR DELETE ON stage_changes
    FOR EACH ROW EXECUTE FUNCTION stage_changes_append_only();

-- Missions, attempts and touchpoints are never deleted: a mission or attempt ends in a
-- closing stage, a wrong touchpoint is marked removed.
CREATE OR REPLACE FUNCTION tracker_rows_not_deleted() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% rows are never deleted: move it to a closing stage, or mark a touchpoint removed.',
        TG_TABLE_NAME USING ERRCODE = '0A000';
END;
$$;

DROP TRIGGER IF EXISTS trg_missions_not_deleted ON missions;
CREATE TRIGGER trg_missions_not_deleted BEFORE DELETE ON missions
    FOR EACH ROW EXECUTE FUNCTION tracker_rows_not_deleted();
DROP TRIGGER IF EXISTS trg_attempts_not_deleted ON attempts;
CREATE TRIGGER trg_attempts_not_deleted BEFORE DELETE ON attempts
    FOR EACH ROW EXECUTE FUNCTION tracker_rows_not_deleted();
DROP TRIGGER IF EXISTS trg_touchpoints_not_deleted ON touchpoints;
CREATE TRIGGER trg_touchpoints_not_deleted BEFORE DELETE ON touchpoints
    FOR EACH ROW EXECUTE FUNCTION tracker_rows_not_deleted();

-- ── 5. activity goals ────────────────────────────────────────────────────────
-- How much activity the operator aims for. A changed goal is a new row with a later
-- starts_on; the goal in force on a day is the latest row that has started.

CREATE TABLE IF NOT EXISTS activity_goals (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    metric     text NOT NULL,                 -- what is counted, e.g. 'touchpoints'
    period     text NOT NULL CHECK (period IN ('day', 'week')),
    target     integer NOT NULL CHECK (target >= 0),
    starts_on  date NOT NULL,
    set_by     text NOT NULL,
    set_at     timestamptz NOT NULL DEFAULT now(),
    notes      text
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_activity_goals ON activity_goals (metric, period, starts_on);

-- ── 6. views ─────────────────────────────────────────────────────────────────

CREATE OR REPLACE VIEW v_missions
WITH (security_invoker = true) AS
SELECT m.id AS mission_id, m.kind, m.stage, ms.position AS stage_position, ms.is_terminal,
       m.stage_changed_at, m.stage_changed_by, m.stage_reason,
       m.lead_id, l.name, l.current_title, l.current_company, l.linkedin_url,
       m.opened_at, m.opened_by, m.notes,
       (SELECT max(t.occurred_at) FROM touchpoints t
         WHERE t.mission_id = m.id AND t.removed_at IS NULL) AS last_touchpoint_at,
       (SELECT min(t.due_at) FROM touchpoints t
         WHERE t.mission_id = m.id AND t.removed_at IS NULL AND t.occurred_at IS NULL
           AND NOT EXISTS (SELECT 1 FROM touchpoints f
                            WHERE f.fulfills_id = t.id AND f.removed_at IS NULL)) AS next_due_at,
       (SELECT count(*) FROM attempts a JOIN attempt_stages s ON s.stage = a.stage
         WHERE (a.mission_id = m.id OR a.via_mission_id = m.id) AND NOT s.is_terminal) AS open_attempts,
       -- set when the person's record was merged into another that already held a mission of
       -- this kind: this mission stayed behind, and the live one is on lead_merged_into
       l.merged_into AS lead_merged_into
  FROM missions m
  JOIN mission_stages ms ON ms.kind = m.kind AND ms.stage = m.stage
  JOIN leads l ON l.id = m.lead_id;

CREATE OR REPLACE VIEW v_attempts
WITH (security_invoker = true) AS
SELECT a.id AS attempt_id, a.stage, s.position AS stage_position, s.is_terminal,
       a.stage_changed_at, a.stage_changed_by, a.stage_reason,
       a.mission_id, pm.stage AS mission_stage,
       pm.lead_id AS target_lead_id, pl.name AS target_name, pl.current_title AS target_title,
       pl.current_company AS target_company,
       a.via_mission_id, cm.stage AS connector_stage,
       cm.lead_id AS connector_lead_id, cl.name AS connector_name,
       a.opened_at, a.opened_by, a.notes
  FROM attempts a
  JOIN attempt_stages s ON s.stage = a.stage
  JOIN missions pm ON pm.id = a.mission_id
  JOIN leads pl ON pl.id = pm.lead_id
  LEFT JOIN missions cm ON cm.id = a.via_mission_id
  LEFT JOIN leads cl ON cl.id = cm.lead_id;

-- Touchpoints that stand (not removed), with who they were with and which of the three
-- directions they count under:
--   operator_to_prospect    the operator with a prospect
--   operator_to_connector   the operator with a connector
--   connector_to_prospect   a connector with a prospect, on the operator's behalf
CREATE OR REPLACE VIEW v_touchpoints
WITH (security_invoker = true) AS
SELECT t.id AS touchpoint_id, t.kind, k.counts_as_activity, t.actor, t.channel,
       t.occurred_at, t.due_at,
       CASE WHEN t.occurred_at IS NOT NULL THEN 'done'
            WHEN EXISTS (SELECT 1 FROM touchpoints f
                          WHERE f.fulfills_id = t.id AND f.removed_at IS NULL) THEN 'fulfilled'
            ELSE 'planned' END AS status,
       CASE WHEN t.actor = 'connector' THEN 'connector_to_prospect'
            WHEN m.kind = 'connector' THEN 'operator_to_connector'
            ELSE 'operator_to_prospect' END AS direction,
       t.mission_id, m.kind AS mission_kind, m.lead_id, l.name, l.current_company,
       t.attempt_id, t.fulfills_id, t.source, t.source_ref, t.notes, t.recorded_at, t.recorded_by
  FROM touchpoints t
  JOIN touchpoint_kinds k ON k.kind = t.kind
  JOIN missions m ON m.id = t.mission_id
  JOIN leads l ON l.id = m.lead_id
 WHERE t.removed_at IS NULL;

CREATE OR REPLACE VIEW v_stage_history
WITH (security_invoker = true) AS
SELECT c.id AS stage_change_id, c.changed_at, c.changed_by,
       CASE WHEN c.mission_id IS NOT NULL THEN 'mission' ELSE 'attempt' END AS record,
       coalesce(c.mission_id, a.mission_id) AS mission_id, c.attempt_id,
       m.kind AS mission_kind, m.lead_id, l.name,
       c.from_stage, c.to_stage, c.reason, c.touchpoint_id, c.recorded_at
  FROM stage_changes c
  LEFT JOIN attempts a ON a.id = c.attempt_id
  JOIN missions m ON m.id = coalesce(c.mission_id, a.mission_id)
  JOIN leads l ON l.id = m.lead_id;

COMMENT ON TABLE missions IS
    'The lasting goal with one person: kind prospect (make them a client) or connector (have them introduce the operator). One per person and kind. Stage moves are logged to stage_changes by trigger.';
COMMENT ON TABLE attempts IS
    'One try at a prospect mission, through one connector mission (via_mission_id) or direct (NULL). Can fail; a new attempt is then opened another way.';
COMMENT ON TABLE touchpoints IS
    'One interaction on a mission, done (occurred_at) or planned (due_at only; closed by the done row whose fulfills_id names it). Never deleted: a wrong row is marked removed.';
COMMENT ON TABLE stage_changes IS
    'Append-only history of every stage a mission or attempt entered, written by trigger with time, author, reason and the causing touchpoint.';
COMMENT ON TABLE activity_goals IS
    'The operator''s activity goal per metric and period. The row in force is the latest whose starts_on has passed.';

-- ── 7. merge_lead(): missions.lead_id moves with the person ─────────────────
-- missions.lead_id is a new FK to leads, and merge_lead() refuses to run while one is
-- unclassified. The body below is 104's (the live one) with exactly one change: the
-- c_moves list gains 'missions.lead_id'. The generic move re-points a duplicate's missions
-- to the keeper and stamps merged_from_lead_id; one that collides with the keeper's own
-- mission of the same kind stays on the duplicate and is listed in lead_merges.stayed.
-- Attempts, touchpoints and stage changes hang off the mission id and follow it.

DO $$
BEGIN
  EXECUTE 'DROP TRIGGER IF EXISTS trg_refuse_merged_lead_ins ON missions';
  EXECUTE 'CREATE TRIGGER trg_refuse_merged_lead_ins AFTER INSERT ON missions '
          'REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT '
          'EXECUTE FUNCTION refuse_inserts_of_merged_lead(''lead_id'')';
  EXECUTE 'DROP TRIGGER IF EXISTS trg_refuse_merged_lead_upd ON missions';
  EXECUTE 'CREATE TRIGGER trg_refuse_merged_lead_upd BEFORE UPDATE OF lead_id ON missions '
          'FOR EACH ROW EXECUTE FUNCTION refuse_updates_to_merged_lead(''lead_id'')';
END $$;

CREATE OR REPLACE FUNCTION public.merge_lead(_dup uuid, _keeper uuid, _by text)
 RETURNS jsonb
 LANGUAGE plpgsql
AS $function$
DECLARE
  -- Every lead-id column that MOVES. Checked against pg_constraint below.
  c_moves constant text[] := ARRAY[
    'enrichment_calls.lead_id', 'lead_sources.lead_id', 'lead_qualifications.lead_id',
    'campaign_members.lead_id', 'lead_actions.lead_id', 'posts.poster_lead_id',
    'post_engagements.lead_id', 'lead_tags.lead_id', 'lead_signals.lead_id',
    'lead_conversations.lead_id', 'lead_meetings.lead_id', 'signals.subject_lead_id',
    'assertions.subject_lead_id', 'targets.lead_id', 'lead_touches.lead_id',
    'crm_leads.lead_id', 'crm_contacts.lead_id', 'missions.lead_id'];
  -- Lead-id columns handled on their own terms, never by the generic move.
  c_special constant text[] := ARRAY[
    'lead_identities.lead_id',                    -- step 3: moved as non-primary
    'lead_identity_conflicts.lead_id',            -- step 5: the pair's finding resolved,
    'lead_identity_conflicts.owner_lead_id',      --   the dup's others handed to the keeper
    'lead_merges.dup_id', 'lead_merges.keeper_id',
    'leads.merged_into'];
  -- leads columns copied onto the keeper where the keeper's is NULL. Every other
  -- column is in c_keep or c_ident. A column in none of them makes the merge refuse.
  c_fill constant text[] := ARRAY[
    'name', 'headline', 'current_title', 'current_company', 'current_company_url', 'city',
    'country', 'bio', 'last_enriched_at'];
  -- The dup's identity columns: cleared on the dup (leads.linkedin_url is UNIQUE,
  -- and an upsert keyed on it must land on the keeper, not the retired row), then
  -- given to the keeper where the keeper's is NULL. The values are never lost:
  -- they are the keeper's lead_identities now, and lead_merges.cleared keeps them.
  c_ident constant text[] := ARRAY['linkedin_url', 'linkedin_urn', 'member_urn', 'public_id'];
  -- email: moved by merge_lead_move_email() after the merge row exists (086)
  c_keep constant text[] := ARRAY['id', 'created_at', 'updated_at', 'merged_into', 'email'];

  v_dup         leads;
  v_keeper      leads;
  v_urn         text;
  v_unlisted    text;
  v_entry       text;
  v_tbl         text;
  v_col         text;
  v_n           bigint;
  v_moved       jsonb := '{}';
  v_stayed      jsonb := '{}';
  v_filled      jsonb := '{}';
  v_cleared     jsonb := '{}';
  v_replaced    jsonb := '{}';
  v_ids         jsonb;
  v_rid         uuid;
  v_merge_id    uuid := gen_random_uuid();
  v_rows_before jsonb;
  v_where       jsonb;
  v_before      bigint;
  v_after       bigint;
  v_val         jsonb;
  v_retired     int;
  v_email       text;
BEGIN
  -- ── 1. refusals ──────────────────────────────────────────────────────────
  -- First, before anything about the pair: the registry must cover every FK to
  -- leads, and c_fill/c_ident/c_keep every leads column.
  SELECT string_agg(x, ', ') INTO v_unlisted FROM (
    SELECT c.conrelid::regclass::text || '.' || a.attname AS x
      FROM pg_constraint c
      JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
     WHERE c.contype = 'f' AND c.confrelid = 'leads'::regclass
    EXCEPT SELECT unnest(c_moves || c_special)) u;
  IF v_unlisted IS NOT NULL THEN
    RAISE EXCEPTION 'merge_lead: unclassified FK column(s) to leads: %. Add each to c_moves or c_special (and a merged_from_ column, and the refusal trigger) first.',
      v_unlisted USING ERRCODE = '0A000';
  END IF;
  SELECT string_agg(column_name, ', ') INTO v_unlisted FROM (
    SELECT column_name::text FROM information_schema.columns
     WHERE table_schema = current_schema() AND table_name = 'leads'
    EXCEPT SELECT unnest(c_fill || c_ident || c_keep)) u;
  IF v_unlisted IS NOT NULL THEN
    RAISE EXCEPTION 'merge_lead: unclassified leads column(s): %. Add each to c_fill, c_ident or c_keep first.',
      v_unlisted USING ERRCODE = '0A000';
  END IF;

  IF _dup IS NULL OR _keeper IS NULL OR _by IS NULL OR btrim(_by) = '' THEN
    RAISE EXCEPTION 'merge_lead: dup, keeper and by are all required' USING ERRCODE = '22004';
  END IF;
  IF _dup = _keeper THEN
    RAISE EXCEPTION 'merge_lead: dup and keeper are the same row %', _dup USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_dup FROM leads WHERE id = _dup FOR UPDATE;
  SELECT * INTO v_keeper FROM leads WHERE id = _keeper FOR UPDATE;
  IF v_dup.id IS NULL OR v_keeper.id IS NULL THEN
    RAISE EXCEPTION 'merge_lead: no such lead (dup %, keeper %)', _dup, _keeper USING ERRCODE = '22023';
  END IF;
  IF v_dup.merged_into IS NOT NULL OR v_keeper.merged_into IS NOT NULL THEN
    RAISE EXCEPTION 'merge_lead: already merged (dup % into %, keeper % into %)',
      _dup, v_dup.merged_into, _keeper, v_keeper.merged_into USING ERRCODE = '22023';
  END IF;
  -- The identity system must already say they are one human: one of them owns a
  -- linkedin_urn identity and the other holds an open conflict on that value.
  SELECT i.value INTO v_urn
    FROM lead_identities i
    JOIN lead_identity_conflicts c
      ON c.kind = i.kind AND c.value = i.value AND c.owner_lead_id = i.lead_id
     AND c.resolved_by_merge IS NULL
   WHERE i.kind = 'linkedin_urn'
     AND ((i.lead_id = _keeper AND c.lead_id = _dup) OR (i.lead_id = _dup AND c.lead_id = _keeper))
   LIMIT 1;
  IF v_urn IS NULL THEN
    RAISE EXCEPTION 'merge_lead: % and % share no linkedin_urn identity; never merge without a verified URN',
      _dup, _keeper USING ERRCODE = '22023';
  END IF;

  -- Row counts of the PAIR's rows in every table touched, to prove nothing is lost (104).
  -- A whole-table count fails when a live writer lands rows mid-merge, and hides a real
  -- loss that a stranger's new row cancels out. The predicate is built from c_moves, so a
  -- column added there is counted automatically.
  SELECT jsonb_object_agg(t, w) INTO v_where
    FROM (SELECT split_part(e, '.', 1) AS t,
                 string_agg(format('%I = any($1)', split_part(e, '.', 2)), ' OR ' ORDER BY e) AS w
            FROM unnest(c_moves || ARRAY['lead_identities.lead_id', 'leads.id']) e
           GROUP BY 1) s;
  v_rows_before := '{}';
  FOR v_tbl IN SELECT jsonb_object_keys(v_where) LOOP
    EXECUTE format('SELECT count(*) FROM %I WHERE %s', v_tbl, v_where ->> v_tbl)
      USING ARRAY[_dup, _keeper] INTO v_n;
    v_rows_before := v_rows_before || jsonb_build_object(v_tbl, v_n);
  END LOOP;

  -- ── 2. re-point, colliding rows stay ─────────────────────────────────────
  FOREACH v_entry IN ARRAY c_moves LOOP
    v_tbl := split_part(v_entry, '.', 1);
    v_col := split_part(v_entry, '.', 2);
    v_n := 0;
    IF v_tbl = 'lead_tags' THEN
      -- The dup's own "I am a duplicate" pair describes the dup, not the human:
      -- it stays, or the keeper would come out flagged and never pushed. A
      -- do_not_push is part of that pair only when the dup also carries the flag.
      EXECUTE $q$
        WITH m AS (UPDATE lead_tags t SET lead_id = $2, merged_from_lead_id = $1
                    WHERE t.lead_id = $1
                      AND t.tag <> 'flag:duplicate_lead'
                      AND NOT (t.tag = 'expansion:do_not_push'
                               AND EXISTS (SELECT 1 FROM lead_tags f
                                            WHERE f.lead_id = $1 AND f.tag = 'flag:duplicate_lead'))
                      AND NOT EXISTS (SELECT 1 FROM lead_tags k WHERE k.lead_id = $2 AND k.tag = t.tag)
                    RETURNING 1) SELECT count(*) FROM m $q$
        USING _dup, _keeper INTO v_n;
    ELSE
      BEGIN
        -- Fast path: everything moves in one statement.
        EXECUTE format('WITH m AS (UPDATE %I SET %I = $2, %I = $1 WHERE %I = $1 RETURNING 1)
                        SELECT count(*) FROM m', v_tbl, v_col, 'merged_from_' || v_col, v_col)
          USING _dup, _keeper INTO v_n;
      EXCEPTION WHEN unique_violation THEN
        -- Something collides: row by row, so each colliding row stays where it
        -- is. The real unique indexes decide, partial ones included.
        v_n := 0;
        FOR v_rid IN EXECUTE format('SELECT id FROM %I WHERE %I = $1', v_tbl, v_col) USING _dup LOOP
          BEGIN
            EXECUTE format('UPDATE %I SET %I = $2, %I = $1 WHERE id = $3',
                           v_tbl, v_col, 'merged_from_' || v_col)
              USING _dup, _keeper, v_rid;
            v_n := v_n + 1;
          EXCEPTION WHEN unique_violation THEN
            NULL;   -- stays on the dup
          END;
        END LOOP;
      END;
    END IF;
    IF v_n > 0 THEN
      v_moved := v_moved || jsonb_build_object(v_entry, v_n);
    END IF;

    -- What stayed, by id (every child table's primary key is id).
    EXECUTE format('SELECT jsonb_agg(id ORDER BY id) FROM %I WHERE %I = $1', v_tbl, v_col)
      USING _dup INTO v_ids;
    IF v_ids IS NOT NULL THEN
      v_stayed := v_stayed || jsonb_build_object(v_entry, v_ids);
    END IF;
  END LOOP;

  -- ── 3. identities: the dup's become the keeper's, never primary ──────────
  UPDATE lead_identities
     SET lead_id = _keeper, is_primary = false, merged_from_lead_id = _dup
   WHERE lead_id = _dup;
  GET DIAGNOSTICS v_n = ROW_COUNT;
  IF v_n > 0 THEN
    v_moved := v_moved || jsonb_build_object('lead_identities.lead_id', v_n);
  END IF;

  -- ── 4. the dup's identity columns cleared; the keeper's NULLs filled ─────
  FOREACH v_col IN ARRAY c_ident LOOP
    v_val := to_jsonb(v_dup) -> v_col;
    IF v_val IS NOT NULL AND v_val <> 'null'::jsonb THEN
      v_cleared := v_cleared || jsonb_build_object(v_col, v_val);
    END IF;
  END LOOP;
  IF v_cleared <> '{}'::jsonb THEN
    -- one statement, so the BEFORE trigger cannot re-derive member_urn/public_id
    -- from a column cleared in the same breath
    UPDATE leads SET linkedin_url = NULL, linkedin_urn = NULL, member_urn = NULL, public_id = NULL
     WHERE id = _dup;
  END IF;
  -- A keeper keyed on its URN-form URL (/in/ACoAA...) takes the dup's vanity URL:
  -- a URN-form URL is not a vanity identity, and left in place an upsert keyed on
  -- the vanity URL would create the twin again. The replaced value is kept in
  -- lead_merges.replaced; the keeper's member_urn is untouched.
  IF v_keeper.linkedin_url ~* '/in/AC[A-Za-z0-9_-]{15,}'
     AND (v_cleared ->> 'linkedin_url') IS NOT NULL
     AND (v_cleared ->> 'linkedin_url') !~* '/in/AC[A-Za-z0-9_-]{15,}' THEN
    UPDATE leads SET linkedin_url = v_cleared ->> 'linkedin_url' WHERE id = _keeper;
    v_replaced := jsonb_build_object('linkedin_url', v_keeper.linkedin_url);
    v_filled := v_filled || jsonb_build_object('linkedin_url', v_cleared -> 'linkedin_url');
  END IF;
  FOREACH v_col IN ARRAY c_fill || c_ident LOOP
    v_val := CASE WHEN v_col = ANY(c_ident) THEN v_cleared -> v_col ELSE to_jsonb(v_dup) -> v_col END;
    IF (to_jsonb(v_keeper) -> v_col) IS NULL OR (to_jsonb(v_keeper) -> v_col) = 'null'::jsonb THEN
      IF v_val IS NOT NULL AND v_val <> 'null'::jsonb THEN
        -- "AND IS NULL" again: filling linkedin_url lets the BEFORE trigger derive
        -- member_urn/public_id, so a later column may already be set.
        EXECUTE format('UPDATE leads SET %1$I = ($2::jsonb ->> 0)::%2$s WHERE id = $1 AND %1$I IS NULL',
                       v_col,
                       (SELECT format_type(atttypid, atttypmod) FROM pg_attribute
                         WHERE attrelid = 'leads'::regclass AND attname = v_col))
          USING _keeper, jsonb_build_array(v_val);
        GET DIAGNOSTICS v_n = ROW_COUNT;
        IF v_n > 0 THEN
          v_filled := v_filled || jsonb_build_object(v_col, v_val);
        END IF;
      END IF;
    END IF;
  END LOOP;

  -- ── 5. mark, record, resolve ─────────────────────────────────────────────
  UPDATE leads SET merged_into = _keeper WHERE id = _dup;
  INSERT INTO lead_merges (id, dup_id, keeper_id, merged_by, moved, stayed, filled, cleared, replaced)
  VALUES (v_merge_id, _dup, _keeper, _by, v_moved, v_stayed, v_filled, v_cleared, v_replaced);
  UPDATE lead_identity_conflicts
     SET resolved_by_merge = v_merge_id
   WHERE resolved_by_merge IS NULL
     AND ((lead_id = _dup AND owner_lead_id = _keeper) OR (lead_id = _keeper AND owner_lead_id = _dup));
  -- The dup's other open findings now describe the keeper: the identities a third
  -- lead collided with moved to the keeper (step 3), and what the dup carried is
  -- the keeper's now. Re-pointed with provenance, so a group of three or more
  -- merges one pair at a time. One the keeper already holds stays where it is.
  UPDATE lead_identity_conflicts c
     SET owner_lead_id = _keeper, merged_from_owner_lead_id = _dup
   WHERE c.resolved_by_merge IS NULL AND c.owner_lead_id = _dup AND c.lead_id <> _keeper;
  UPDATE lead_identity_conflicts c
     SET lead_id = _keeper, merged_from_lead_id = _dup
   WHERE c.resolved_by_merge IS NULL AND c.lead_id = _dup AND c.owner_lead_id <> _keeper
     AND NOT EXISTS (SELECT 1 FROM lead_identity_conflicts k
                      WHERE k.lead_id = _keeper AND k.kind = c.kind AND k.value = c.value);
  -- The keeper's own "same person as <the dup>" flags are resolved by this merge.
  v_retired := retire_merge_flags(v_merge_id);
  -- The dup's email: cleared, given to the keeper or filed as its identity (086).
  v_email := merge_lead_move_email(v_merge_id);

  -- ── 6. nothing lost: every touched table has exactly its row count, except
  -- the retired flags, each of which left exactly one assertions row (083); the counts are the
  -- pair's rows only (104) ──
  FOR v_tbl IN SELECT jsonb_object_keys(v_rows_before) LOOP
    EXECUTE format('SELECT count(*) FROM %I WHERE %s', v_tbl, v_where ->> v_tbl)
      USING ARRAY[_dup, _keeper] INTO v_after;
    v_before := (v_rows_before ->> v_tbl)::bigint
                + CASE v_tbl WHEN 'lead_tags' THEN -v_retired WHEN 'assertions' THEN v_retired
                              WHEN 'lead_identities' THEN CASE WHEN v_email = 'identity' THEN 1 ELSE 0 END
                              ELSE 0 END;
    IF v_after <> v_before THEN
      RAISE EXCEPTION 'merge_lead: %.count changed % -> %; rolled back', v_tbl, v_before, v_after;
    END IF;
  END LOOP;

  RETURN (SELECT to_jsonb(m) FROM lead_merges m WHERE m.id = v_merge_id);
END;
$function$;
