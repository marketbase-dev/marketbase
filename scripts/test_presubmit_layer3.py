#!/usr/bin/env python3
"""Offline cases for presubmit_layer3.only_placeholders: a finding naming only placeholders is dropped,
and any other name next to one (any case, any length) still blocks. The "other" names here are invented.
No API call, no database."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from presubmit_layer3 import only_placeholders  # noqa: E402

DROP = ["Dana Acme", "Casey Northwind", "casey-northwind", 'python3 import_linkedin_archive.py --client "Northwind"']
KEEP = ["Zentrova Acme",                        # a name in front of a placeholder
        "Brightloop Acme partnership",
        "Acme and zentrova",                    # lowercase
        '--client "zentrova" # Northwind',
        "acme vs quillmark security",
        "Acme vs QX",                           # two letters
        "Morty-Northwind",                      # a first name that is not a fixture's
        "Acme Halvorsen", "Pine Harbor Acme", "Tom Ulrich at Acme",
        "Jane Smith at Northwind", "Jane Doe at Acme",
        "zentrova tips", "John Smith", "",
        "Acme שלום", "Dana Acme Ромашка", "Acme 東京", "Acme Éé"]   # non-Latin letters are words too

wrong = [h for h in DROP if not only_placeholders(h)] + [h for h in KEEP if only_placeholders(h)]

# The whole drop decision, against an INVENTED watch list ("Harbor", "Summit Labs"): a quote of placeholders is
# dropped only when its reason and the added lines it came from name nothing on the list.
from presubmit_layer3 import added_lines_by_file, is_placeholder_finding  # noqa: E402

TERMS = ["Harbor", "Summit Labs"]
DIFF = """+++ b/tools/x.py
+    owner = "Dana Acme"
+    print("Dana Acme", "harbor")
+++ b/docs/y.md
+Run it with --client "Northwind".
"""
ADDED = added_lines_by_file(DIFF)
F = lambda file, hint, why="placeholder company": {"file": file, "line_hint": hint, "why": why}  # noqa: E731
CASES = [
    (F("docs/y.md", '--client "Northwind"'), TERMS, True),                       # clean line: dropped
    (F("tools/x.py", "Dana Acme"), TERMS, False),                                # one source line names Harbor
    (F("docs/y.md", '--client "Northwind"', "next to Summit Labs"), TERMS, False),  # the reason names one
    (F("docs/y.md", "Harbor Acme"), TERMS, False),                               # the quote names one
    (F("docs/y.md", "Contoso"), TERMS, False),                                   # quote not in the diff
    (F("docs/y.md", '--client "Northwind"'), [], False),                         # no watch list: never drop
]
wrong += [f"{c[0]['file']}: {c[0]['line_hint']} / {c[0]['why']} -> expected {c[2]}"
          for c in CASES if is_placeholder_finding(c[0], ADDED, c[1]) != c[2]]
if wrong:
    print("presubmit_layer3 placeholder filter WRONG on:", wrong)
    sys.exit(1)
print(f"presubmit_layer3 placeholder filter: {len(DROP) + len(KEEP) + len(CASES)} cases passed")
