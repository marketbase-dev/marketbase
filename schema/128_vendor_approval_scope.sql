-- 128_vendor_approval_scope.sql
-- A per-use approval row (endpoint '<endpoint>@<card id>', schema 127 + the owner's per-card route) records WHAT was
-- approved, not only that something was: the credit ceiling and the exact request.
--
-- Until now the ceiling and the search were whatever the first caller passed; the row held neither, so a row approved
-- for "about 57 credits, these titles, these places" would have bound any query and any ceiling its first caller chose.
-- A caller that honours a per-use row now reads:
--
--   max_credits  the most the approved use may spend, in the vendor's own credits. NULL on rows that predate this.
--   scope        the approved request as JSON (for a people search: {"query": {...}, "page_size": N}). NULL likewise.
--
-- The tool refuses a per-use row whose max_credits or scope is NULL (fail closed), so rows written before this
-- migration approve nothing new. Endpoint-wide rows ('*' or a bare endpoint) do not use these columns.
--
-- Additive and idempotent: two nullable columns, no row touched.
-- Rollback: readers treat a missing column as "refused"; a later migration may drop them with IF EXISTS.

ALTER TABLE vendor_approval ADD COLUMN IF NOT EXISTS max_credits numeric;
ALTER TABLE vendor_approval ADD COLUMN IF NOT EXISTS scope jsonb;

COMMENT ON COLUMN vendor_approval.max_credits IS
  'Per-use rows (endpoint <endpoint>@<card id>): the most the approved use may spend, in vendor credits. NULL = approves nothing new.';
COMMENT ON COLUMN vendor_approval.scope IS
  'Per-use rows: the approved request as JSON, e.g. {"query": {...}, "page_size": 200}. NULL = approves nothing new.';
