-- 117_buyer_seller_profile_decisions.sql — the three descriptions a person approves for a company (2026-12-10).
--
--   buyer_profile:approved   who the company sells to, as a person approved it.
--   seller_profile:approved  the kind of seller at the company that outreach is aimed at.
--   sender_persona:likely    the sender personas those sellers would likely accept a connection request from.
--
-- Definitions only, like 111, 114 and 116. Each is a decision on the company: one active row,
-- value = JSON, notes = the reason, and a changed mind supersedes the old row instead of editing it.
-- The buyer profile a processor reads off a company's site stays where it is (the `icp` rows);
-- `buyer_profile:approved` is what a person signed off, and may list those rows as its basis.
-- The seller profile and the sender personas are two records on purpose: the first says who the
-- sellers are, the second is a ranked guess about who they accept, re-ranked as acceptance is measured.

INSERT INTO tag_definitions (namespace, key, entity_type, layer, kind, description) VALUES
  ('buyer_profile', 'approved', 'company', 'attribute', 'decision',
   'The buyer profile a person approved for this company: who it sells to. '
   'value = JSON {functions, seniority, company_size, industries, regions, not_buyers}; '
   'notes = why, and what it replaces; basis = the observations it rests on.'),
  ('seller_profile', 'approved', 'company', 'attribute', 'decision',
   'The kind of seller at this company that outreach is aimed at, as a person approved it. '
   'value = JSON {name, who_they_are, what_they_sell, headcount, never_claim}; '
   'never_claim lists the employers a sender persona must not use. notes = why.'),
  ('sender_persona', 'likely', 'company', 'attribute', 'decision',
   'The sender personas this company''s sellers would likely accept a connection request from, '
   'best guess first. value = JSON list of {rank, kind, example, why, measured_acceptance}; '
   'notes = the direction the decider gave. Re-ranked by a new decision once acceptance is measured.')
ON CONFLICT DO NOTHING;
