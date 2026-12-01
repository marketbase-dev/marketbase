-- Where a client's buying-committee expansion rules live.
--
-- They lived in per-client JSON files next to the tools (rank floor, title lanes,
-- exclusions, geo, size bands, seed selector). The rule is that filters, rules and
-- lists live in the client's own database, so they can be changed without touching
-- code and are citable (territory_policy and enrichment_source_policy are the
-- precedents).
--
-- Append-only: a change is a new row, and the row it replaces is stamped superseded_at.
-- Nothing is overwritten or deleted, so "what rules did that expansion run under" is
-- always answerable. `config` is the document the expansion tools already read (seed
-- selector, expansion, output, blitz keys), unchanged in shape.
--
-- `scope` is keyed so a variant (a sample run pinned to a few companies) is a row, not
-- a second file; 'default' is the client's working config.

CREATE TABLE IF NOT EXISTS buying_committee_config (
    id             uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    scope          text        NOT NULL DEFAULT 'default',
    config         jsonb       NOT NULL,
    source         text        NOT NULL,
    rationale      text        NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    superseded_at  timestamptz,
    CONSTRAINT buying_committee_config_is_object CHECK (jsonb_typeof(config) = 'object')
);

-- One live row per scope.
CREATE UNIQUE INDEX IF NOT EXISTS uq_buying_committee_config_live
    ON buying_committee_config (scope) WHERE superseded_at IS NULL;

COMMENT ON TABLE buying_committee_config IS
    'Per-client buying-committee expansion rules, append-only (a change is a new row; the old one is stamped superseded_at). Read by expand_buying_committee and its sibling tools in place of the per-client JSON files.';
COMMENT ON COLUMN buying_committee_config.config IS
    'The document the expansion tools read: seed_selector, expansion, output, blitz.';
COMMENT ON COLUMN buying_committee_config.source IS
    'The artifact this came from, citable: a call, a doc, a person and a date, or the file it was loaded from.';

-- Refuse deletes and any change other than stamping superseded_at, so the history stays whole.
CREATE OR REPLACE FUNCTION buying_committee_config_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'buying_committee_config is append-only: supersede a row, never delete it'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.scope IS DISTINCT FROM OLD.scope
       OR NEW.config IS DISTINCT FROM OLD.config OR NEW.source IS DISTINCT FROM OLD.source
       OR NEW.rationale IS DISTINCT FROM OLD.rationale OR NEW.created_at IS DISTINCT FROM OLD.created_at
       OR (OLD.superseded_at IS NOT NULL AND NEW.superseded_at IS DISTINCT FROM OLD.superseded_at) THEN
        RAISE EXCEPTION 'buying_committee_config is append-only: only superseded_at may be set, once'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS buying_committee_config_append_only ON buying_committee_config;
CREATE TRIGGER buying_committee_config_append_only
    BEFORE UPDATE OR DELETE ON buying_committee_config
    FOR EACH ROW EXECUTE FUNCTION buying_committee_config_append_only();
