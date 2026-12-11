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

TERMS = ["Harbor", "Summit Labs", "Lin"]        # "Lin": a short name, inside "linkedin" and "client" but not a word there
DIFF = """+++ b/tools/x.py
+    owner = "Dana Acme"
+    print("Dana Acme", "harbor")
+++ b/docs/y.md
+Run it with --client "Northwind".
+See casey-northwind at summit-labs.
+Owner: Dana Contoso (SummitLabs)
+++ b/docs/v.md
+python3 import_linkedin_archive.py --client "Globex"
+Globex (Lin)
+LinInitech
+++ b/docs/w.md
+Fabrikam Initech
+++ b/docs/z.md
+Run it with --client "Northwind" for Summit Labs.
+Globex Harbors
"""
ADDED = added_lines_by_file(DIFF)
F = lambda file, hint, why="placeholder company": {"file": file, "line_hint": hint, "why": why}  # noqa: E731
CASES = [
    (F("docs/y.md", '--client "Northwind"'), TERMS, False),                      # same text in z.md names one
    (F("docs/y.md", "Run it with"), TERMS, False),                               # no placeholder in the quote
    (F("docs/w.md", "Fabrikam Initech"), TERMS, True),                           # clean source line: dropped
    (F("docs/v.md", 'python3 import_linkedin_archive.py --client "Globex"'), TERMS, True),  # short name inside words
    (F("docs/v.md", "Globex"), ["Lin"], False),                                  # short name as its own word
    (F("docs/v.md", "Initech"), TERMS, False),                                   # glued after a short name, below
    (F("tools/x.py", "Dana Acme"), TERMS, False),                                # one source line names Harbor
    (F("docs/y.md", '--client "Northwind"', "next to Summit Labs"), TERMS, False),  # the reason names one
    (F("docs/y.md", "Harbor Acme"), TERMS, False),                               # the quote names one
    (F("docs/y.md", "Contoso"), TERMS, False),                                   # quote not in the diff
    (F("docs/y.md", '--client "Northwind"'), [], False),                         # no watch list: never drop
    (F("docs/y.md", "Casey Northwind"), TERMS, False),                            # slug form, below
    (F("docs/y.md", "Dana Contoso"), TERMS, False),                               # glued form, below
    (F("tools/x.py", '--client "Northwind"'), TERMS, False),                     # wrong file named; real line names one
    (F("docs/y.md", "Globex"), TERMS, False),                                    # plural of a term, below
]
wrong += [f"{c[0]['file']}: {c[0]['line_hint']} / {c[0]['why']} -> expected {c[2]}"
          for c in CASES if is_placeholder_finding(c[0], ADDED, c[1]) != c[2]]
if wrong:
    print("presubmit_layer3 placeholder filter WRONG on:", wrong)
    sys.exit(1)
print(f"presubmit_layer3 placeholder filter: {len(DROP) + len(KEEP) + len(CASES)} cases passed")
