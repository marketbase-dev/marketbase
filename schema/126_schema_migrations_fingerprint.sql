-- 126_schema_migrations_fingerprint.sql
-- The ledger of applied migrations learns what each file SAID when it ran.
--
-- schema_migrations kept only a file name, so a draft that was applied by hand looked exactly like
-- the reviewed file of the same name, and the dry run called the database "up to date".
--
--   schema_migrations.fingerprint   sha256 (hex) of the file as the tool ran it, line endings
--                                   normalised to LF. Filled by the migration tool from now on.
--                                   NULL on every row written before this migration: nobody saw
--                                   what ran then, so no value is invented for it.
--
-- The tool (tools/lib/migration_guard.py) refuses a file that differs from main's list
-- (schema/checksums.txt on main, read over HTTPS), and its dry run lists any row whose fingerprint
-- differs from the reviewed file.
--
-- Additive and idempotent: one nullable column, no row changes, no data written.
--
-- Rollback: nothing depends on the column except the dry-run report, which reads a missing column
-- as "not recorded". Leave it in place. If it must go, a later migration may drop it with
-- IF EXISTS after the tool no longer writes it. Existing rows are never touched.

DO $$
BEGIN
    IF to_regclass('schema_migrations') IS NOT NULL THEN
        ALTER TABLE schema_migrations ADD COLUMN IF NOT EXISTS fingerprint text;
        COMMENT ON COLUMN schema_migrations.fingerprint IS
          'sha256 hex of the migration file as applied (LF line endings). NULL = applied before 126, content unknown.';
    END IF;
END $$;
