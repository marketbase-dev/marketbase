#!/usr/bin/env python3
"""Pure tests for the parsers in tools/infer_referrers.py: names, deal names, intro wording, vcards, group
titles. No database. Every name here is synthetic.

  python3 tools/test_infer_referrers.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import infer_referrers as T  # noqa: E402

FAILS: list[str] = []
TOTAL = 0


def check(name, got, want):
    global TOTAL
    TOTAL += 1
    if got != want:
        FAILS.append(f"{name}: got {got!r}, wanted {want!r}")


def main() -> int:
    # contact names: "<Person> Via <Referrer>", English and Hebrew markers, and none
    check("via", T.split_via("Dana Roe Via Jane Doe"), ("Dana Roe", "Jane Doe"))
    check("via lower, with context", T.split_via("Dana Roe Acme CTO via Jane Doe Acme"), ("Dana Roe Acme CTO", "Jane Doe Acme"))
    check("hebrew through", T.split_via("דנה לוי דרך ג'יין דו"), ("דנה לוי", "ג'יין דו"))
    check("hebrew by means of", T.split_via("דנה לוי באמצעות ג'יין דו"), ("דנה לוי", "ג'יין דו"))
    check("hebrew attached", T.split_via("דנה לוי ב־ ג'יין דו"), ("דנה לוי", "ג'יין דו"))
    check("no marker", T.split_via("Dana Roe"), None)
    check("a word that contains via", T.split_via("Olivia Roe"), None)
    check("a name with a leading via-like word", T.split_via("Viaduct Labs"), None)
    check("nothing after the marker", T.split_via("Dana Via "), None)
    check("norm: case, punctuation, spaces", T.norm_name("  Jane  O'Doe-Roe "), "jane o doe roe")
    check("norm: hebrew kept", T.norm_name("ג'יין דו"), "ג יין דו")
    # deal names
    check("deal dash", T.deal_referrer("Acme - Via Jane Doe"), "Jane Doe")
    check("deal parens trailer", T.deal_referrer("Acme - Via Jane Doe (Acme)"), "Jane Doe")
    check("deal in parens", T.deal_referrer("Acme (via Jane Doe)"), "Jane Doe")
    check("deal then dash", T.deal_referrer("Acme via Jane Doe - Q4"), "Jane Doe")
    check("deal none", T.deal_referrer("Acme - Renewal"), None)
    check("deal word via inside a word", T.deal_referrer("Aviation Co"), None)
    # intro wording
    check("intro strong", T.intro_words("Intro: Jane / Dan"), "strong")
    check("introduce", T.intro_words("I'd like to introduce you to Dan"), "strong")
    check("connecting you", T.intro_words("Connecting you two"), "strong")
    check("hebrew intro", T.intro_words("הכרות: ג'יין ודן"), "strong")
    check("hebrew I know you with", T.intro_words("אני מכיר אותך עם דן"), "strong")
    check("meet is weak", T.intro_words("Can we meet Tuesday"), "weak")
    check("no wording", T.intro_words("Invoice attached"), None)
    check("a word that contains meet", T.intro_words("Meeting notes"), None)
    # vcards, numbers, group titles
    check("vcard numbers", T.vcard_numbers("BEGIN:VCARD\nTEL;type=CELL:+1 555-000-1234\nEND:VCARD"), ["15550001234"])
    check("vcard without a number", T.vcard_numbers("BEGIN:VCARD\nFN:X\nEND:VCARD"), [])
    for title in ("Jane <> Dan", "Jane x Dan", "Jane & Dan", "Jane / Dan", "Intro Jane Dan", "הכרות ג'יין ודן"):
        check(f"pair title {title}", T.title_pairs(title), True)
    for title in ("Product team", "Friday dinner", "Alexander Hamilton"):
        check(f"not a pair title {title}", T.title_pairs(title), False)
    check("profile link", T.PROFILE.findall("see https://www.linkedin.com/in/jane-doe-example?x=1 ok"),
          ["linkedin.com/in/jane-doe-example"])
    check("number in text", T.PHONE_TEXT.findall("call +1 555 000 1234 now") == ["+1 555 000 1234"], True)
    check("short number is not one", T.PHONE_TEXT.findall("room 12345"), [])
    check("note has no text", T.Cand("m", "a", "b", "high", ["chat:1"]).note(), "method=m; confidence=high; evidence=chat:1")
    if FAILS:
        print("FAIL\n  " + "\n  ".join(FAILS))
        return 1
    print(f"ok: {TOTAL} checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
