#!/usr/bin/env python3
"""The context file: registry-driven location, hash staleness, no database, no network.

Run: python3 tools/test_context.py

All names and paths are synthetic. A fake connection stands in for the database.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import context, instances  # noqa: E402

FAILED = []


def check(label, ok):
    print(("ok   " if ok else "FAIL ") + label)
    if not ok:
        FAILED.append(label)


class FakeCursor:
    def __init__(self): self.q = ""
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def execute(self, q): self.q = q
    def fetchall(self):
        if "information_schema.tables" in self.q: return [("leads",)]
        if "information_schema.columns" in self.q: return [("leads", "id", "uuid", "NO", None)]
        return []


class FakeConn:
    def cursor(self): return FakeCursor()


def main():
    tmp = Path(tempfile.mkdtemp())
    out_dir = tmp / "out"
    out_dir.mkdir()
    cfg = tmp / "instances.json"
    cfg.write_text(json.dumps({"default_instance": "acme", "instances": {
        "acme": {"context_file": str(out_dir / "ctx_acme.md"), "client": "Acme"},
        "plain": {"description": "no file configured"},
        "gone": {"context_file": str(tmp / "no_such_folder" / "ctx.md")},
    }}))
    os.environ["MARKETBASE_CONFIG"] = str(cfg)
    os.environ["MARKETBASE_CONTEXT_AUTO"] = "0"

    t = context.target("acme")
    check("location comes from the registry entry", t.path == out_dir / "ctx_acme.md")
    check("connect name comes from the entry's client key", t.client == "Acme")
    check("an instance is also found by its connect name", context.target("Acme").name == "acme")
    check("no context_file: not_configured", context.status(context.target("plain")) == "not_configured")
    check("unregistered instance: not_configured", context.status(context.target("nope")) == "not_configured")
    check("file's folder missing: no_folder", context.status(context.target("gone")) == "no_folder")
    check("no file yet: missing", context.status(t) == "missing")

    # render, then staleness follows the hash
    t.path.write_text(context.render("acme", "db.example", context.fetch_schema_reference(FakeConn())))
    check("rendered file is current", context.status(t) == "current")
    body = t.path.read_text()
    check("schema reference is in the file", "#### `leads`" in body)
    check("skill catalog lists the plugin's skills", "`marketbase-schema`" in body or "| Skill |" in body)
    check("hash footer present", context.existing_hash(t.path) == context.inputs_hash())
    check("wording names no Impact 11 path", "/opt/" not in body and "/Users/" not in body and ".claude/" not in body)

    t.path.write_text(body.replace(context.inputs_hash(), "0" * 40))
    check("changed inputs: stale", context.status(t) == "stale")

    # a different plugin version is a different hash (the SessionStart hook relies on this)
    h = context.inputs_hash()
    real = context.plugin_version
    context.plugin_version = lambda: "99.0.0"
    check("plugin version is part of the hash", context.inputs_hash() != h)
    context.plugin_version = real

    # MARKETBASE_HOME relocates the inputs
    home = tmp / "home"
    (home / "docs").mkdir(parents=True); (home / "schema").mkdir(); (home / "skills" / "x").mkdir(parents=True)
    (home / "docs" / "CONVENTIONS.md").write_text("conv")
    (home / "skills" / "x" / "SKILL.md").write_text("---\nname: x\ndescription: does x\n---\n")
    os.environ["MARKETBASE_HOME"] = str(home)
    check("MARKETBASE_HOME relocates the inputs", context.inputs_hash() != h)
    check("skill catalog reads the plugin's skills folder", "`x` | does x" in context.render_skill_catalog())
    del os.environ["MARKETBASE_HOME"]

    # CLI: --check writes nothing and exits 1 on stale
    import context as cli
    before = t.path.read_text()
    check("--all --check exits 1 when a file is stale", cli.main(["--all", "--check"]) == 1)
    check("--check leaves the file alone", t.path.read_text() == before)
    t.path.write_text(body)
    check("a configured file whose folder is missing fails the check", cli.main(["--all", "--check"]) == 1)
    cfg.write_text(json.dumps({"instances": {"acme": {"context_file": str(t.path), "client": "Acme"},
                                             "plain": {}}}))
    check("--all --check exits 0 when every configured file is current", cli.main(["--all", "--check"]) == 0)
    check("--all and --instance are exclusive", _raises_systemexit(lambda: cli.main(["--all", "--instance", "acme"])))

    if FAILED:
        print(f"\n{len(FAILED)} failed")
        return 1
    print("\nall passed")
    return 0


def _raises_systemexit(fn):
    try:
        fn()
    except SystemExit:
        return True
    return False


if __name__ == "__main__":
    sys.exit(main())
