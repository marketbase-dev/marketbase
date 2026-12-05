---
description: Build or check the context file of a MarketBase instance
argument-hint: "[--instance <name> | --all] [--check] [--force]"
---

# marketbase:context

The context file is a generated Markdown summary of one instance: the
conventions, the instance's live schema and the skill catalog. Any agent
harness can read it, so it does not have to crawl the repository and the
database to learn how the instance works.

```bash
marketbase context                      # the default instance
marketbase context --instance <name>
marketbase context --all
marketbase context --all --check        # report only; exit 1 if a file is stale or missing
```

(`marketbase` is `bin/marketbase`; `python3 tools/context.py` is the same command.)

Where each file goes is the instance's `context_file` in
`~/.marketbase/instances.json`. An instance without one has no context file and
is reported `not_configured`. Add one to the instance's entry:

```json
"acme": {"description": "Acme Corp", "context_file": "~/acme/marketbase_CONTEXT_acme.md"}
```

The file ends with a hash of its inputs: the conventions, every migration, every
skill and the plugin version. It is current exactly when none of them changed,
and checking it reads files only.

It is rebuilt when:

1. `tools/migrate_all_clients.py`, `tools/init_client.py` or `tools/apply_schema.py` finishes.
2. A session starts after a plugin update (the plugin's SessionStart hook runs `--all --quiet`).
3. Any tool connects to the instance and finds the file stale (once per process;
   `MARKETBASE_CONTEXT_AUTO=0` turns this off).

A scheduled `marketbase context --all --check` on each machine reports any
instance that none of these reached.
