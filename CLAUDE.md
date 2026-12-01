# Lexicon engine — contributor guidance

This repository ships the engine only: the `lexicon` CLI/MCP package, generic docs, optional adapters, and optional ingestion plugins. No vault content lives here.

## Layout

- `src/lexicon/` — the engine: CLI, MCP server, capture, search, triage, sync, lint.
- `tests/` — engine tests. Every test builds a temporary vault, never a real one.
- `docs/` — engine docs. `DESIGN.md` is the spec; `SETUP.md`, `UPDATING.md`, `MEMORY_MODEL.md`, and `OBJECTIVES.md` describe the merged engine.
- `adapters/` — optional thin harness pointers (Cursor rules, Claude Code skills).
- `src/lexicon/templates/notes/` — packaged note templates served by `lexicon template`.
- `plugins/` — optional ingestion plugins (Fireflies, HiDock).

## Working here

Run the suite before sending a change:

```bash
python3 -m pytest -q
```

Document only commands that exist: `tests/test_docs_commands.py` probes every fenced `lexicon` line in the docs, adapters, and plugin READMEs against `<subcommand> --help`.

Never touch a real vault. Rehearse flows in a temp directory with a local bare remote, and keep credentials and personal content out of this repo.
