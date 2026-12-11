-- 120_connection_tracking_targets.sql
--
-- connection_tracking rows get a writer: the list of people a connection-tracking
-- app watches for a client, copied here so readers query one database for it.
--
-- 087 kept two constraints from 073 that only fit social listening:
--
--   targets_policy_fk          (target_group, policy_version) -> voice_policy
--   targets_rule_names_version selected_by = 'rule' must name a policy_version
--
-- voice_policy holds social-listening rules (title keywords, posting recency,
-- audience share). It does not choose who is watched for new connections, and
-- MarketBase holds no connection policy: the system that keeps that list records
-- why each person is on it. So a connection_tracking row names no voice_policy
-- version and is never 'rule'-selected:
--
--   targets_connection_tracking_no_voice_policy
--       purpose = 'social_listening' OR (policy_version IS NULL AND selected_by <> 'rule')
--
-- The foreign key stays as it is. With policy_version NULL it checks nothing, and
-- on social_listening rows it keeps checking what it always did. When MarketBase
-- holds a connection policy, a later migration replaces this CHECK with a
-- reference to it.
--
-- selected_by gains 'mirrored': the row copies another system's list, and that
-- system records how each entry was chosen. 'manual' would claim a person added it
-- here, and 'client_roster' that the client's own list named it; neither is known
-- of a copied row. A mirrored row's added_reason names the system and the row it
-- was copied from.

ALTER TABLE targets DROP CONSTRAINT IF EXISTS targets_selected_by_check;
ALTER TABLE targets ADD CONSTRAINT targets_selected_by_check
    CHECK (selected_by IN ('rule', 'manual', 'client_roster', 'mirrored'));

ALTER TABLE targets DROP CONSTRAINT IF EXISTS targets_connection_tracking_no_voice_policy;
ALTER TABLE targets ADD CONSTRAINT targets_connection_tracking_no_voice_policy
    CHECK (purpose = 'social_listening' OR (policy_version IS NULL AND selected_by <> 'rule'));

COMMENT ON COLUMN targets.selected_by IS
    'rule (voice_policy picked it; policy_version says which; social_listening only) | '
    'manual (a person added it) | client_roster (the client''s own list named it) | '
    'mirrored (copied from another system''s list, which records why; added_reason names the source row).';
