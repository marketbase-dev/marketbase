-- 115_pdl_companies.sql — People Data Labs company dataset as local reference data.
--
-- Why: gating a company (size, website, HQ country) cost one paid call per company and left thousands of employers
-- "unverified" in a report on a helper's LinkedIn network. PDL publishes a company dataset (free to request, per
-- https://www.peopledatalabs.com/data-lab/dataset/company-dataset). Loaded once into this table, a gate lookup is a
-- local query, not an API call.
--
-- The DATA is never committed to this public repository and never stored on disk next to the code: the loader reads the
-- downloaded file and writes rows here. `dataset_version` records which PDL release each row came from. Rows are
-- reference facts about the world, not judgements: the operator's judgement stays in assertions and tags.

CREATE TABLE IF NOT EXISTS pdl_companies (
    pdl_id          text PRIMARY KEY,
    name            text,
    website         text,
    domain          text,          -- lower-case host of website, no www.
    linkedin_url    text,
    linkedin_slug   text,          -- the part after /company/
    employee_count  integer,
    size_bucket     text,          -- PDL's own range label, e.g. '51-200'
    industry        text,
    country         text,          -- HQ country as PDL writes it (lower-case name)
    region          text,
    locality        text,
    founded         integer,
    company_type    text,
    dataset_version text NOT NULL,
    loaded_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS pdl_companies_domain_idx ON pdl_companies (domain) WHERE domain IS NOT NULL;
CREATE INDEX IF NOT EXISTS pdl_companies_slug_idx   ON pdl_companies (linkedin_slug) WHERE linkedin_slug IS NOT NULL;

COMMENT ON TABLE pdl_companies IS
  'People Data Labs company dataset, loaded by tools/pdl_company_ingest.py. Reference data, refreshed by reloading a newer '
  'dataset_version. Not a source of truth for size: PDL''s employee_count lags LinkedIn; check dates before trusting it.';

-- The link from a MarketBase company to its PDL record. Set by the loader only when EXACTLY ONE PDL row matches the
-- company's LinkedIn slug (preferred) or website domain; ambiguous matches stay null and are counted in the loader report.
ALTER TABLE companies ADD COLUMN IF NOT EXISTS pdl_id text REFERENCES pdl_companies (pdl_id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS companies_pdl_id_idx ON companies (pdl_id) WHERE pdl_id IS NOT NULL;

CREATE OR REPLACE VIEW v_company_pdl AS
SELECT c.id AS company_id, c.name, c.linkedin_url, c.website, c.employee_count AS linkedin_employee_count,
       p.pdl_id, p.employee_count AS pdl_employee_count, p.size_bucket, p.country AS pdl_country, p.industry AS pdl_industry,
       p.dataset_version
FROM companies c JOIN pdl_companies p ON p.pdl_id = c.pdl_id;
