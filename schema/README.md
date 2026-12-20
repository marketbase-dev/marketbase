# MarketBase schema migrations

Each `.sql` file is a migration. They run in filename order and are tracked in
a `schema_migrations` table inside each instance.

## Authoring rules

Migrations are additive and must tolerate being re-run on a database that
already has them applied. The tracking table normally prevents a re-run, but
restores and manual reapplication happen.

| Statement | Required form |
|---|---|
| `CREATE TABLE` | `CREATE TABLE IF NOT EXISTS ...` |
| `CREATE INDEX` | `CREATE INDEX IF NOT EXISTS ...` |
| `CREATE VIEW` | `CREATE OR REPLACE VIEW ...` |
| `ALTER TABLE ... ADD COLUMN` | `ADD COLUMN IF NOT EXISTS ...` |
| `CREATE TYPE` | Wrap in `DO $$ BEGIN ... EXCEPTION WHEN duplicate_object THEN NULL; END $$;` |
| `ALTER TYPE ... ADD VALUE` | `ADD VALUE IF NOT EXISTS` inside a DO block |

Never DROP, RENAME, or change the type of an existing column. Never remove an
enum value. Never rename a table.

If you genuinely need one of those: add the new shape side by side, ship code
that writes to both, backfill, then remove the old shape in a later migration
using `IF EXISTS`.

## Naming

Three-digit zero-padded prefix, snake_case description, `.sql` suffix:

```
008_lead_tags.sql
009_saved_reports.sql
```

The prefix sets run order, so always take the next free number. Never insert a
migration between existing ones, because instances that already applied the
later one would skip the inserted one forever.

## Never for instance-specific data

Migrations are for schema that every instance benefits from equally. Flagging a
particular company as a competitor, backfilling one org's leads, or re-running a
classifier over one cohort are one-shot scripts.

## Only reviewed files are applied

The tool compares each pending file with the file of the same name on main, read from main's `checksums.txt`
over verified HTTPS, and refuses the whole run if any is missing or differs (or if the list cannot be read, so
applying needs network access to GitHub). `checksums.txt` is generated
(`python3 scripts/schema_checksums.py --write`) and CI fails a pull request whose list does not equal its files.
Since 126 each applied row also stores a sha256 `fingerprint` of the file it ran, so
`migrate_all_clients.py --dry-run` shows a database that ran something other than the reviewed file, and any
applied migration that is not on main. The only exemption is a throwaway database on this machine: no
`db_identity` table, an empty ledger, and no other table, view or sequence (CI's fresh database).

### What the guard protects against

It is a guard against **mistakes on the normal path**, plus the tampering cases that reviewers have tried and
that need no special rights. It is not a defence against someone who controls the machine or the repository.

| Case | Result |
| --- | --- |
| A draft, an edited copy, or a file from an unmerged branch is pending | refused before any statement runs |
| Main's list cannot be read, is empty, garbled, cut short, too large, or names a file twice | refused |
| A `checksums.txt` beside the files, git config, `GIT_*` variables, a remote or a replace ref says a file is reviewed | ignored: only main's list counts |
| Proxy variables (`HTTPS_PROXY` and the rest) point at another server | ignored: the list is fetched directly |
| `SSL_CERT_FILE` or `SSL_CERT_DIR` names a home-made certificate for a fake GitHub | ignored: only OpenSSL's built-in store is trusted |
| The address redirects (to plain http, another repository or branch) | refused |
| A file is changed between the check and the run | the checked bytes are the bytes run |
| A database with data but no `db_identity` table and no ledger, or its ledger in another schema | no exemption: checked against main |
| **Not covered:** root on the machine (can add a certificate to the system store or edit the tool), a fake `git` or Python first on `PATH`, an edited git index, or a bad migration that is reviewed and merged to main | review, access control and CI cover these, not this guard |
