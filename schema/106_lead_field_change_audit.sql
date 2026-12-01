-- 106_lead_field_change_audit.sql
-- Overwriting a lead's profile field is an in-place UPDATE, so until now every enrichment,
-- repair and verification pass that replaced a country, title or company destroyed the value
-- it replaced. "Where did this country come from, and what was it before?" had no answer
-- (a US country value once had to be traced through cached vendor payloads by hand).
--
-- The database should be designed so nothing is ever lost, and the pattern for that is
-- 050: a TRIGGER, not a helper every caller must remember to import. The 25 tools that
-- UPDATE leads, and the next one, and ad-hoc psql, are all covered the same way.
--
-- When a profile field that held a value is replaced by a different one, one append-only
-- assertions row records the value that was replaced (namespace 'lead_field', key = the
-- column), already marked removed so it never collides with the one-active-claim index,
-- with the new value in `notes`. Attribution is the connection's marketbase.actor
-- (lib.connect() sets it from the script name).
--
-- Deliberately NOT audited:
--   * a field that was empty (nothing prior is lost: fill-if-empty is the safe pattern);
--   * identity columns (linkedin_url, urn, public_id, member_urn, email): identity history is
--     lead_identities and lead_merges, and merge_lead clears them by design;
--   * a lead that is, or is becoming, merged: merge_lead's own proof (104) counts the pair's
--     rows, and the merge already snapshots what it moves.
-- Bookkeeping never breaks the write it records: a failure is a WARNING.

CREATE OR REPLACE FUNCTION log_lead_field_change() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    c_cols constant text[] := ARRAY['name', 'headline', 'current_title', 'current_company',
                                    'current_company_url', 'city', 'country', 'bio'];
    v_col  text;
    v_old  jsonb := to_jsonb(OLD);
    v_new  jsonb := to_jsonb(NEW);
BEGIN
    IF OLD.merged_into IS NOT NULL OR NEW.merged_into IS NOT NULL THEN
        RETURN NEW;
    END IF;
    BEGIN
        FOREACH v_col IN ARRAY c_cols LOOP
            IF v_old ->> v_col IS NOT NULL AND (v_old ->> v_col) IS DISTINCT FROM (v_new ->> v_col) THEN
                INSERT INTO assertions (
                    subject_lead_id, namespace, key, value, notes,
                    asserted_by, asserted_at, removed_by, removed_at, removed_reason)
                VALUES (
                    NEW.id, 'lead_field', v_col, v_old ->> v_col,
                    'replaced by: ' || coalesce(v_new ->> v_col, '(empty)'),
                    'unrecorded', coalesce(OLD.updated_at, now()),
                    coalesce(nullif(current_setting('marketbase.actor', true), ''), 'unrecorded'),
                    now(), 'replaced');
            END IF;
        END LOOP;
    EXCEPTION WHEN OTHERS THEN
        RAISE WARNING 'lead field audit failed for lead %: %', NEW.id, SQLERRM;
    END;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_lead_field_change_audit ON leads;
CREATE TRIGGER trg_lead_field_change_audit
    AFTER UPDATE OF name, headline, current_title, current_company, current_company_url, city, country, bio
    ON leads
    FOR EACH ROW EXECUTE FUNCTION log_lead_field_change();

COMMENT ON FUNCTION log_lead_field_change() IS
    'Appends an assertions row (namespace lead_field) for every profile field a lead UPDATE replaces, '
    'so the replaced value is never lost. Set marketbase.actor on the connection to attribute it.';
