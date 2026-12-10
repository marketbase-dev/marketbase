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
if wrong:
    print("presubmit_layer3 placeholder filter WRONG on:", wrong)
    sys.exit(1)
print(f"presubmit_layer3 placeholder filter: {len(DROP) + len(KEEP)} cases passed")
