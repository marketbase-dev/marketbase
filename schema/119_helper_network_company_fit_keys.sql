-- 119_helper_network_company_fit_keys.sql — register what the helper-network company-fit processor writes (2026-12-11).
--
-- private-skills tools/helper_network/record_assertions.py records, per company in a friend's network report, the
-- company gate, the company fit verdict and the fit score as automatic decisions (processor
-- helper_network_company_fit 1.0). It now writes through lib.assertions.decide, which refuses a
-- key that is not in tag_definitions, so the three keys are registered here. Definition only, like 116 and 118.
--
-- Rollback: nothing reads these rows except decide()'s registration check; a later migration that deletes the three
-- rows undoes it (only while no assertion uses the keys).

INSERT INTO tag_definitions (namespace, key, entity_type, layer, kind, description) VALUES
  ('helper_network', 'company_gate', 'company', 'attribute', 'decision',
   'Passed the basic ideal-customer gate in a friend''s network report: more than 10 and at most 10,000 employees, a '
   'website, HQ not in India, not B2C, not self-serve, not a placeholder employer. Value pass. Written by processor '
   'helper_network_company_fit; reason names the processor version and the company.'),
  ('helper_network', 'company_fit', 'company', 'attribute', 'decision',
   'Company fit pre-check: good_fit when the primary competitors have at least 200 sales people combined and the '
   'company has at least 3 biz dev people or at least 10 sales people of its own; else not_good_fit. Written by '
   'processor helper_network_company_fit.'),
  ('helper_network', 'fit_score', 'company', 'attribute', 'decision',
   'Company fit score 0-100: 60 x min(1, competitors'' combined sales / 200) + 40 if the own-team test is met, else '
   '40 x min(1, own biz dev / 3). Claude''s default weights. Written by processor helper_network_company_fit.')
ON CONFLICT DO NOTHING;
