-- 121_helper_network_company_fit_keys.sql — register what the helper-network company-fit processor writes (2026-12-11).
--
-- An external processor (helper_network_company_fit) records, per company in a network-introductions report, whether
-- the company passed a basic gate, a company fit verdict and a fit score, as automatic decisions. It writes through
-- lib.assertions.decide, which refuses a key that is not in tag_definitions, so the three keys are registered here.
-- Definition only, like 116 and 118; the rules themselves live with the processor, not here.
--
-- Rollback: nothing reads these rows except decide()'s registration check. To retire them, a later migration sets
-- retired_message (and deprecated_by when a replacement exists); rows are never deleted.

INSERT INTO tag_definitions (namespace, key, entity_type, layer, kind, description) VALUES
  ('helper_network', 'company_gate', 'company', 'attribute', 'decision',
   'Passed the basic ideal-customer gate in a network-introductions report. Value pass. Written by processor '
   'helper_network_company_fit; reason names the processor version and the company.'),
  ('helper_network', 'company_fit', 'company', 'attribute', 'decision',
   'Company fit verdict in a network-introductions report: good_fit or not_good_fit. Written by processor '
   'helper_network_company_fit; the rule is the processor''s, at the version named in the reason.'),
  ('helper_network', 'fit_score', 'company', 'attribute', 'decision',
   'Company fit score 0-100 in a network-introductions report. Written by processor helper_network_company_fit; '
   'the formula is the processor''s, at the version named in the reason.')
ON CONFLICT DO NOTHING;
