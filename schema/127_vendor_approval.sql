-- 127_vendor_approval.sql
-- Which paid or metered data vendors a script may call live, and in what order each job tries them.
--
-- Until now each script chose its own vendor in code, so a paid people search was added as a
-- "backup" that nobody had approved, and the cache layer had no way to refuse it. Two small tables
-- move that decision into the database, where every tool reads it and it changes without a code release:
--
--   vendor_approval  one row per (api, endpoint): may a LIVE call be made? endpoint '*' covers every
--                    endpoint of an api that has no row of its own. A (api, endpoint) pair with no row
--                    at all is refused. A cached read never needs an approval.
--   vendor_order     one row per (job, rank): the vendors a job tries, first to last. A job reads its
--                    own list instead of hard-coding one.
--
-- api_cache.cached_call reads vendor_approval before every live call (tools/marketbase/api_cache.py).
-- Rows are loaded by tools/marketbase/vendor_policy.py (seed); this migration only creates the shape.
--
-- Additive and idempotent: two new tables, no existing row touched.
--
-- Rollback: nothing else references these tables. Callers that cannot read vendor_approval refuse the
-- live call (fail closed), so do not drop them while any tool still runs; a later migration may drop
-- them with IF EXISTS after the guard is removed.

CREATE TABLE IF NOT EXISTS vendor_approval (
    api          text        NOT NULL,
    endpoint     text        NOT NULL DEFAULT '*',
    allowed      boolean     NOT NULL,
    rationale    text        NOT NULL,
    approved_by  text        NOT NULL,
    approved_on  date        NOT NULL,
    PRIMARY KEY (api, endpoint)
);

CREATE TABLE IF NOT EXISTS vendor_order (
    job          text        NOT NULL,
    rank         integer     NOT NULL CHECK (rank > 0),
    api          text        NOT NULL,
    endpoint     text        NOT NULL DEFAULT '*',
    note         text,
    PRIMARY KEY (job, rank)
);

COMMENT ON TABLE vendor_approval IS
  'Live-call approvals per (api, endpoint); endpoint * = whole api. No row = refused. Read by api_cache.cached_call.';
COMMENT ON TABLE vendor_order IS
  'Vendor order per job, rank 1 first. Each (api, endpoint) here must also be allowed in vendor_approval to be called.';
