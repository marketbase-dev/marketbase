-- 125_operator_confirmed_merges.sql
-- An operator's word can prove that two leads are one person.
--
-- Until now merge_lead() merged a pair only when both rows shared a verified linkedin_urn
-- identity. Many real duplicates have none: both rows name the same LinkedIn profile but
-- the URN was never fetched. Those were forced through by writing a URN onto the second
-- row by hand, which hid that the proof was a person's word.
--
--   lead_merge_confirmations  one row per confirmed pair: the duplicate, the keeper, who
--                             confirmed, when and why, and the merge that used it.
--   merge_lead()              also accepts an UNUSED confirmation for exactly that pair,
--                             in that direction, and marks it used. A shared URN wins
--                             when both exist.
--   lead_merges.proof         'linkedin_urn' or 'operator_confirmed'; confirmation_id names
--                             the confirmation. NULL proof: merged before 125, when only a
--                             shared linkedin_urn was accepted. Old rows are not backfilled.
--
-- Rules (DECIDED BY THE OWNER 2026-12-17, "Build it as designed"):
--   * a confirmation names one pair and works once;
--   * a name and a reason are required;
--   * merge_leads.py --auto never merges on a confirmation (the tool refuses it);
--   * only merge_leads.py --confirm writes confirmations; importers never do;
--   * nothing is deleted; the snapshot taken before every merge is unchanged.
--
-- The merge_lead() body below is 124's with exactly these changes: two c_special entries,
-- the confirmation fallback in the refusal, and the proof recorded on lead_merges.
--
-- Rollback: a new migration with THIS body minus the confirmation fallback (proof stays
-- 'linkedin_urn'). Never restore 124's body verbatim: its FK registry lacks the two
-- lead_merge_confirmations columns, so every merge would refuse while the table exists.

CREATE TABLE IF NOT EXISTS lead_merge_confirmations (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dup_id         uuid NOT NULL REFERENCES leads(id),
    keeper_id      uuid NOT NULL REFERENCES leads(id),
    confirmed_by   text NOT NULL,
    confirmed_at   timestamptz NOT NULL DEFAULT now(),
    reason         text NOT NULL,
    used_by_merge  uuid REFERENCES lead_merges(id),
    CONSTRAINT lead_merge_confirmations_not_self CHECK (dup_id <> keeper_id),
    CONSTRAINT lead_merge_confirmations_by CHECK (btrim(confirmed_by) <> ''),
    CONSTRAINT lead_merge_confirmations_reason CHECK (btrim(reason) <> '')
);
-- One open confirmation per pair and direction.
CREATE UNIQUE INDEX IF NOT EXISTS uq_lead_merge_confirmations_open
    ON lead_merge_confirmations (dup_id, keeper_id) WHERE used_by_merge IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_lead_merge_confirmations_used
    ON lead_merge_confirmations (used_by_merge) WHERE used_by_merge IS NOT NULL;
COMMENT ON TABLE lead_merge_confirmations IS
    'An operator''s confirmation that dup_id and keeper_id are one person. merge_lead() accepts '
    'an unused one for exactly that pair and direction, once. Written only by merge_leads.py --confirm.';

ALTER TABLE lead_merges ADD COLUMN IF NOT EXISTS proof text;
ALTER TABLE lead_merges ADD COLUMN IF NOT EXISTS confirmation_id uuid REFERENCES lead_merge_confirmations(id);
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'lead_merges_proof') THEN
    ALTER TABLE lead_merges ADD CONSTRAINT lead_merges_proof
      CHECK (proof IN ('linkedin_urn', 'operator_confirmed')
             AND (proof = 'operator_confirmed') = (confirmation_id IS NOT NULL));
  END IF;
END $$;
-- Rows merged before 125 keep proof NULL; the CHECK passes on NULL.
COMMENT ON COLUMN lead_merges.proof IS
    'What proved the pair one person: linkedin_urn (a shared verified URN) or operator_confirmed '
    '(confirmation_id). NULL: merged before 125, when only a shared linkedin_urn was accepted.';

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
    'lead_merge_confirmations.dup_id',            -- 125: the confirmation names the pair
    'lead_merge_confirmations.keeper_id',         --   as it was confirmed; never moved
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
  v_proof       text := 'linkedin_urn';
  v_conf        uuid;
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
  -- 125: or an operator confirmed this exact pair, in this direction, and the
  -- confirmation is unused. A shared URN wins when both exist.
  IF v_urn IS NULL THEN
    SELECT id INTO v_conf
      FROM lead_merge_confirmations
     WHERE dup_id = _dup AND keeper_id = _keeper AND used_by_merge IS NULL
       FOR UPDATE;
    IF v_conf IS NULL THEN
      RAISE EXCEPTION 'merge_lead: % and % share no linkedin_urn identity and have no unused operator confirmation; never merge without a verified URN or a confirmation',
        _dup, _keeper USING ERRCODE = '22023';
    END IF;
    v_proof := 'operator_confirmed';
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
  INSERT INTO lead_merges (id, dup_id, keeper_id, merged_by, moved, stayed, filled, cleared, replaced,
                           proof, confirmation_id)
  VALUES (v_merge_id, _dup, _keeper, _by, v_moved, v_stayed, v_filled, v_cleared, v_replaced,
          v_proof, v_conf);
  IF v_conf IS NOT NULL THEN
    UPDATE lead_merge_confirmations SET used_by_merge = v_merge_id
     WHERE id = v_conf AND used_by_merge IS NULL;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n <> 1 THEN
      RAISE EXCEPTION 'merge_lead: confirmation % was used concurrently; rolled back', v_conf;
    END IF;
  END IF;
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
