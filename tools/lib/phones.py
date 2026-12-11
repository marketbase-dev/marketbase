"""Phone numbers as people type them, made into one stored form.

Two functions, because two kinds of number arrive:

  typed_phone(v)     a number a person typed in a form or saved in an address book. Rules, first match wins:
                       1. starts with "+"                      keep it: "+" and the digits
                       2. starts with "00"                     "00" becomes "+"
                       3. exactly 10 digits, a real US/Canada area code (checked with libphonenumber)   "+1" and the digits
                       4. 11 digits, a leading 1, and a real US/Canada number                            "+" and the digits
                       5. starts with "0" and the next digit is not "0"   most likely Israeli: the "0" becomes "+972"
                       6. anything else                        the digits alone, with no "+" added
                     Fewer than 7 or more than 15 digits is not a phone number: None.
  whatsapp_phone(v)  a WhatsApp member id. WhatsApp always gives the full international number without the "+",
                     so a "+" goes in front and nothing else is guessed.

Needs the `phonenumbers` package (pip install phonenumbers) only to tell a real US area code from a 10-digit number
that is not one.
"""
from __future__ import annotations

import re

import phonenumbers


def _real(plus_digits: str) -> bool:
    try:
        return phonenumbers.is_valid_number(phonenumbers.parse(plus_digits, None))
    except phonenumbers.NumberParseException:
        return False


def typed_phone(v) -> str | None:
    s = str(v or "").strip()
    d = re.sub(r"\D", "", s)
    if not 7 <= len(d) <= 15:
        return None
    if s.startswith("+"):
        return "+" + d
    if d.startswith("00"):
        return "+" + d[2:] if 7 <= len(d) - 2 <= 15 else None
    if len(d) == 10 and _real("+1" + d):
        return "+1" + d
    if len(d) == 11 and d[0] == "1" and _real("+" + d):
        return "+" + d
    if d[0] == "0" and d[1] != "0":
        return "+972" + d[1:]
    return d


def whatsapp_phone(v) -> str | None:
    d = re.sub(r"\D", "", str(v or ""))
    return f"+{d}" if 7 <= len(d) <= 15 else None
