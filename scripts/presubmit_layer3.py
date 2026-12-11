#!/usr/bin/env python3
"""Layer 3 of the pre-submit scan: a model pass over the diff.

WHY A THIRD LAYER. Layer 2 matches literal strings from a private denylist, and
that is a floor with a hard ceiling. Three kinds of leak walk straight past it,
all three observed rather than imagined:

  1. A company whose name IS an ordinary English word. Matching is
     letter-boundary, so a short acronym is safe inside a longer word -- but a
     term that stands alone as English hits normal prose every time. On the
     2026-10-10 refresh, suffix-stripping "<Word> Security" off three real
     company names produced three ordinary English words, and a fourth name
     collides with a SQL type, so all four blocked legitimate text here on the
     first run. ~38 real company names are therefore absent from Layer 2 on
     purpose, including several direct competitors of clients.
  2. A company nobody has added to the list yet -- a prospect from this week, a
     competitor discovered mid-session.
  3. A description that identifies a client without naming it. "the only
     <industry> client we work with" names nobody and
     identifies one company exactly.

Layer 2 cannot see any of those, because none of them is a literal. This layer
asks a model the question a reviewer would ask: does this text identify a real
company, client or person we work with?

FAIL-SAFE DIRECTION, and why it differs from Layer 2. Layer 2 fails CLOSED when
it cannot load its list -- it is the only thing standing between a client name
and a permanent public history, so "I could not check" must never read like "I
checked and it was clean". Layer 3 is different: when it cannot run, Layer 2
still ran, so an unreachable API degrades to a loud warning rather than a block.
A FINDING, though, blocks. The distinction is deliberate: unavailable is not the
same as clean, but neither is it the same as dirty.

Reads the diff from stdin. Exits 0 for clean or unavailable, 1 for a finding.

  ./scripts/presubmit.sh            # runs this automatically when a key exists
  SKIP_LAYER3=1 ./scripts/presubmit.sh
  LAYER3_BLOCK_ON_ERROR=1 ...       # make an unreachable API fail too

The watch list of names Layer 2 cannot carry lives in Infisical, secret
SANITIZE_LAYER3_WATCHLIST in the same project as SANITIZE_DENYLIST.
"""
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

MODEL = os.environ.get("LAYER3_MODEL", "claude-haiku-4-5-20251001")
MAX_DIFF_BYTES = int(os.environ.get("LAYER3_MAX_DIFF_BYTES", "180000"))
API = "https://api.anthropic.com/v1/messages"

PROMPT = """You are the last gate before a code change lands in a PUBLIC git \
repository owned by a GTM consultancy. Public means permanent: once pushed, a \
name cannot be unpublished.

Your job is to find text that would reveal WHO THE CONSULTANCY WORKS WITH -- \
its clients, their competitors, its prospects, or named individuals at any of \
them. That association is the confidential thing, not the companies' existence.

BLOCK on any of these:
- a real company named in a way that ties it to this consultancy's work: a \
client, a client's competitor, a prospect, a tracked account, an example drawn \
from real client data
- a real person's name tied to a company or to the consultancy's work
- a description specific enough to identify one real company without naming it \
("the client whose own tooling rejects most of our leads")
- a real company name used as an EXAMPLE in a comment, docstring or test \
fixture, even an innocuous-looking one -- this is the most common leak by far
- an identifier carrying a real name: a file path, workspace id, database name, \
Slack channel, email address, LinkedIn slug

Do NOT block on:
- vendors and APIs the code calls: LinkedIn, Clay, Anthropic, OpenAI, Supabase, \
Neon, Postgres, GitHub, Infisical, RapidAPI, Apollo, HubSpot, Salesforce, n8n, \
Cloudflare, AWS. Naming an integration is not naming a client.
- the consultancy's own name (including as a `--client` or instance \
name for its own database) and its product names
- the communities the consultancy itself runs (NYC GTM, TLV GTM, Link GTM): \
they are the owner's own, not clients
- obviously synthetic placeholders: Acme, Foo, Northwind, Contoso, Example Corp, \
<Client>, {client} -- in ANY use: as a company, as a `--client` or instance name \
in a command example, inside an identifier, URL or LinkedIn slug \
(casey-northwind), or as the surname of a test person
- invented test people, above all a first name joined to a placeholder company: \
"Dana Acme", "Casey Northwind", "Jane Doe", "John Smith". A person named after a \
placeholder company is synthetic by construction, never a real individual
- generic industry words, job titles, technology terms
- a company name that is also an ordinary English word used AS that ordinary \
word (e.g. "adaptive" in "adaptive threshold", "push" in "push the branch")

These names are known to be real and sensitive, and they are ABSENT from the \
literal denylist precisely because each is an ordinary word or too short to \
match safely. Judge them in context -- flag the company, ignore the word:
@@WATCHLIST@@

Here is the change under review. Only judge ADDED lines (prefixed +). Lines \
prefixed - are being REMOVED: never block on them, even when they name \
something sensitive (a cleanup that genericizes an example removes the \
real name by design).

@@DIFF@@

Reply with JSON only, no prose:
{"verdict": "clean" | "block",
 "findings": [{"file": "<path>", "line_hint": "<a few words of the offending \
text, at most 8>", "why": "<one short sentence>"}]}

An empty findings list with verdict "clean" is the expected answer for most \
changes. Do not invent findings to seem useful; a false block costs a human \
their time and teaches them to pass --no-verify."""


# A finding is dropped after the model answers only when EVERY word in it is a placeholder company, an invented
# test person's first name, or a fixed code word, and at least one placeholder company is there. The model blocked
# a long-standing --client "Northwind" example and the fixture "Dana Acme" (2026-12-10) even with the prompt saying
# placeholders are synthetic. Any other word, in any case and of any length ("datarails", "ZN", "Yossi"), keeps the
# finding, so a real name next to a placeholder still blocks. Add to these sets only on purpose.
PLACEHOLDER_COMPANIES = frozenset({"acme", "northwind", "contoso", "fabrikam", "globex", "initech", "foo"})
TEST_FIRST_NAMES = frozenset({"dana", "casey"})          # the fixtures' invented people
CODE_WORDS = frozenset({"python", "python3", "py", "client", "import", "linkedin", "archive", "in", "www", "https",
                        "com", "example", "corp", "test", "fixture", "the", "a", "an", "and", "at", "of", "or"})


def only_placeholders(hint: str) -> bool:
    """True when every word of a finding's text is a placeholder, a test first name or a code word, and a
    placeholder company is among them."""
    words = [w.lower() for w in re.findall(r"[^\W_]+", hint or "")]   # Unicode letters: a Hebrew or Cyrillic name is a word too
    if not words or not PLACEHOLDER_COMPANIES & set(words):
        return False
    return all(w in PLACEHOLDER_COMPANIES or w in TEST_FIRST_NAMES or w in CODE_WORDS for w in words)


def _squash(text: str) -> str:
    """Letters and digits only, lowercased: "Summit Labs", "summit-labs" and "SummitLabs" all become one string."""
    return "".join(re.findall(r"[^\W_]+", (text or "").lower()))


def names_watched(text: str, terms: list[str]) -> bool:
    """True when any watch-list name appears in the text in any case, spacing, slug or glued form.
    A name of 5+ letters matches anywhere, even inside a longer word ("Harbors", "HarborAcme"). A shorter one
    must stand as its own word (its parts joined by any separator or none, camelCase split first), because a
    2-4 letter name sits inside ordinary words ("client"). Over-matching only keeps a finding blocked."""
    text = text or ""
    flat = _squash(text)
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text).lower()       # "HarborAcme" -> "harbor acme"
    for t in terms:
        core = _squash(t)
        if not core:
            continue
        if len(core) >= 5:
            if core in flat:
                return True
            continue
        parts = re.findall(r"[^\W_]+", t.lower())
        if re.search(r"(?<![^\W_])" + r"[\W_]*".join(map(re.escape, parts)) + r"(?![^\W_])", spaced):
            return True
    return False


def added_lines_by_file(diff: str) -> dict[str, list[str]]:
    """The diff's added lines, keyed by the file they are added to."""
    out: dict[str, list[str]] = {}
    path = "?"
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[4:].removeprefix("b/").strip()
        elif line.startswith("+"):
            out.setdefault(path, []).append(line[1:])
    return out


def is_placeholder_finding(f: dict, added: dict[str, list[str]], terms: list[str]) -> bool:
    """A finding may be dropped only when all of this holds; otherwise it blocks.
    - its quoted text names only placeholders (only_placeholders);
    - a watch list is available, and no name on it is in the quote or in the model's reason;
    - the quote is found in the diff's added lines (any file), and none of those lines names a watch-list name.
    The model writes the quote, so it can quote "Dana Acme" from a line that also holds a real name:
    the reason and the source lines are what catch that. A real name on the denylist is Layer 2's."""
    hint = f.get("line_hint") or ""
    if not terms or not only_placeholders(hint):
        return False
    if names_watched(hint + " " + (f.get("why") or ""), terms):
        return False
    # Every added line, whatever file the model named: it can name the wrong one, and a clean line with the same
    # text elsewhere must not hide the real source line.
    lines = [l for ls in added.values() for l in ls]
    norm = lambda t: " ".join(re.findall(r"[^\W_]+", t.lower()))   # noqa: E731
    src = [l for l in lines if norm(hint) and norm(hint) in norm(l)]
    return bool(src) and not any(names_watched(l, terms) for l in src)


def _watchlist() -> str:
    """The watch list for the prompt, or a note that none is available."""
    terms = watchlist_terms()
    if terms:
        return ", ".join(terms)
    # Absent is not fatal: the model still judges the diff on its own terms, it
    # just loses the focused hint for the ordinary-word names. Say so, so a run
    # without it is visible rather than silently less careful.
    print("  ! Layer 3: no watch list available (SANITIZE_LAYER3_WATCHLIST) — "
          "judging on context alone. No finding is dropped as a placeholder.")
    return "(no watch list available — judge on context alone)"


_TERMS: list[str] | None = None


def watchlist_terms() -> list[str]:
    """Names Layer 2 cannot carry, resolved the way the denylist is (read once per run).

    SOURCE OF TRUTH: Infisical, secret SANITIZE_LAYER3_WATCHLIST in the same
    dedicated "Repo Sanitization" project that holds SANITIZE_DENYLIST. One
    copy, so it cannot drift between a laptop, a second laptop and CI, and a new
    machine inherits it by logging in rather than by someone remembering to copy
    a dotfile. It lived in a local file for exactly one commit, which was one
    commit too many: a list that exists only on the machine that wrote it is a
    list the next machine silently does not have.

    Its own project for the same reason the denylist has one: Infisical grants
    access per PROJECT, so a CI identity able to read this list inside a shared
    project could read every vendor key and database URL in it too.

    Resolution order matches presubmit.sh: $SANITIZE_LAYER3_WATCHLIST (CI passes
    it in) -> $LAYER3_WATCHLIST_FILE -> Infisical.
    """
    global _TERMS
    if _TERMS is not None:
        return _TERMS
    _TERMS = []

    def parse(text: str) -> list[str]:
        return [t.strip() for t in text.splitlines() if t.strip() and not t.strip().startswith("#")]

    inline = os.environ.get("SANITIZE_LAYER3_WATCHLIST", "").strip()
    if inline:
        _TERMS = parse(inline)
        return _TERMS
    path = os.environ.get("LAYER3_WATCHLIST_FILE")
    if path and os.path.exists(path):
        _TERMS = parse(open(path).read())
        if _TERMS:
            return _TERMS
    try:
        r = subprocess.run(
            ["infisical", "secrets", "get", "SANITIZE_LAYER3_WATCHLIST",
             "--projectId", os.environ.get(
                 "SANITIZE_PROJECT_ID", "d2dbbd59-447f-4fc2-98d2-6ab0acded9fe"),
             "--env", os.environ.get("INFISICAL_ENV", "dev"),
             "--plain", "--silent"],
            capture_output=True, text=True, timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            _TERMS = parse(r.stdout)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return _TERMS


def _api_key() -> str | None:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:
        return key
    # Same resolution the rest of the toolchain uses, so a developer who has
    # logged into Infisical needs nothing extra.
    try:
        r = subprocess.run(
            ["infisical", "secrets", "get", "ANTHROPIC_API_KEY",
             "--projectId", os.environ.get(
                 "INFISICAL_TEAM_PROJECT_ID",
                 "5669d398-39d6-41d9-80d0-8c325ac819b7"),
             "--env", os.environ.get("INFISICAL_ENV", "dev"),
             "--plain", "--silent"],
            capture_output=True, text=True, timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return None


def _unavailable(why: str) -> int:
    """Layer 3 could not run. Loud, but not a block -- Layer 2 still ran."""
    print(f"NOTE: Layer 3 (model pass) did not run: {why}")
    print("      Layer 2 ran normally, so literal denylist terms WERE checked.")
    print("      A name that is an ordinary English word, or one nobody has")
    print("      added to the list yet, was NOT checked.")
    if os.environ.get("LAYER3_BLOCK_ON_ERROR") == "1":
        print("      LAYER3_BLOCK_ON_ERROR=1 — failing the scan.")
        return 1
    print()
    return 0


def main() -> int:
    if os.environ.get("SKIP_LAYER3") == "1":
        return _unavailable("SKIP_LAYER3=1")

    diff = sys.stdin.read()
    added = [l for l in diff.splitlines()
             if l.startswith("+") and not l.startswith("+++")]
    if not added:
        return 0
    if len(diff) > MAX_DIFF_BYTES:
        # Truncate rather than skip: the first N bytes of a huge diff is still
        # worth judging, and saying so beats silently checking nothing.
        print(f"NOTE: Layer 3 truncated the diff at {MAX_DIFF_BYTES} bytes "
              f"(was {len(diff)}).")
        diff = diff[:MAX_DIFF_BYTES]

    key = _api_key()
    if not key:
        return _unavailable("no ANTHROPIC_API_KEY (env or Infisical)")

    body = json.dumps({
        "model": MODEL,
        "max_tokens": 1024,
        # Sentinels, not %-formatting or .format(): this prompt contains a
        # literal "90%", JSON braces and a {client} placeholder, and every
        # templating mechanism in the language chokes on one of those.
        "messages": [{"role": "user", "content":
            PROMPT.replace("@@WATCHLIST@@", _watchlist())
                  .replace("@@DIFF@@", diff)}],
    }).encode()
    req = urllib.request.Request(API, data=body, headers={
        "x-api-key": key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            payload = json.load(resp)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
        return _unavailable(f"API call failed ({type(e).__name__})")
    except Exception as e:  # noqa: BLE001 - never let this layer break a commit
        return _unavailable(f"unexpected error ({type(e).__name__})")

    text = "".join(b.get("text", "") for b in payload.get("content", []))
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return _unavailable("model returned no JSON")
    try:
        out = json.loads(m.group(0))
    except json.JSONDecodeError:
        return _unavailable("model returned unparseable JSON")

    added_by_file = added_lines_by_file(diff)
    findings = [f for f in (out.get("findings") or [])
                if not is_placeholder_finding(f, added_by_file, watchlist_terms())]
    if out.get("verdict") != "block" or not findings:
        print(f"Layer 3 (model pass, {MODEL}): clean.")
        return 0

    # Same redaction rule as Layer 2: a CI log may be public, and printing the
    # offending text there would publish the exact string we are blocking.
    redact = os.environ.get("REDACT_HITS") == "1"
    print("BLOCKED: Layer 3 (model pass) flagged a possible client/company leak")
    for f in findings[:12]:
        loc = f.get("file") or "?"
        if redact:
            print(f"    {loc}")
        else:
            print(f"    {loc}: {f.get('line_hint','?')}  — {f.get('why','')}")
    if redact:
        print("    (text and reasons withheld: this log may be public.")
        print("     Reproduce locally with ./scripts/presubmit.sh for detail.)")
    print("    This layer is a judgement, not a literal match — if it is wrong,")
    print("    commit with --no-verify and report it, so the prompt improves.")
    print()
    return 1


if __name__ == "__main__":
    sys.exit(main())
