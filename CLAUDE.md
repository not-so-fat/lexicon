# Lexicon engine — contributor guidance

This repository ships the engine only: the `lexicon` CLI/MCP package (including the optional Fireflies and HiDock ingestion subcommands), generic docs, and optional adapters. No vault content lives here.

## Layout

- `src/lexicon/` — the engine: CLI, MCP server, capture, search, triage, sync, lint.
- `src/lexicon/plugins/` — optional ingestion plugins (Fireflies, HiDock) served as `lexicon` subcommands.
- `tests/` — engine tests. Every test builds a temporary vault, never a real one.
- `docs/` — engine docs. `DESIGN.md` is the spec; `SETUP.md`, `UPDATING.md`, `MEMORY_MODEL.md`, and `OBJECTIVES.md` describe the merged engine; `docs/plugins/` documents the ingestion subcommands.
- `adapters/` — optional thin harness pointers (Cursor rules, Claude Code skills).
- `src/lexicon/templates/notes/` — packaged note templates served by `lexicon template`.
- `src/lexicon/templates/guides/` — packaged workflow guides served by `lexicon guide`, `lexicon_guide`, and MCP prompts.

## Working here

Run the suite before sending a change:

```bash
python3 -m pytest -q
```

Document only commands that exist: `tests/test_docs_commands.py` probes every fenced `lexicon` line in `docs/**/*.md` and the adapters against `<subcommand> --help`.

Never touch a real vault. Rehearse flows in a temp directory with a local bare remote, and keep credentials and personal content out of this repo.
