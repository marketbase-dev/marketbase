#!/usr/bin/env python3
"""Pure tests for tools/lib/phones.py. No database. Every number is synthetic.

  pip install phonenumbers && python3 tools/test_phones.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.phones import typed_phone, whatsapp_phone  # noqa: E402

CASES = [
    ("917-363-5218", "+19173635218"),        # 10 digits, real US area code
    ("(212) 555-0123", "+12125550123"),
    ("3477570499", "+13477570499"),
    ("19173635218", "+19173635218"),         # 11 digits with the leading 1
    ("+19173635218", "+19173635218"),        # already has a plus: untouched
    ("+44 20 7946 0958", "+442079460958"),
    ("0547531183", "+972547531183"),         # leading 0: Israeli
    ("054-753-1183", "+972547531183"),
    ("00442079460958", "+442079460958"),     # leading 00: the 00 becomes +
    ("0044 20 7946 0958", "+442079460958"),
    ("5555555555", "5555555555"),            # 10 digits but not a real area code: left bare
    ("972547531183", "972547531183"),        # no plus, no rule: left as typed
    ("12345", None),                         # too short
    ("", None),
    (None, None),
]
for given, want in CASES:
    got = typed_phone(given)
    assert got == want, f"typed_phone({given!r}) = {got!r}, wanted {want!r}"
assert whatsapp_phone("972547531183") == "+972547531183"
assert whatsapp_phone("12345") is None
print(f"ok: {len(CASES)} typed cases, 2 whatsapp cases")
