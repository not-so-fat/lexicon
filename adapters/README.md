# Adapters (optional)

See [Architecture](../ARCHITECTURE.md) for module boundaries and interfaces.

Short harness-side pointers into the engine. Each adapter says when to call which `lexicon` command or MCP tool.

Adapters are optional. Any authorized agent can drive the same operations through the CLI or the MCP server without installing anything from this directory.

## Layout

- `cursor/` — Cursor project rules: search, capture, triage.
- `claude-code/` — matching Claude Code skills: search, capture, triage.

## Install

Copy or symlink the files you want into a vault or harness home.

Cursor rules live in the opened folder, so point them at a vault:

```bash
cp adapters/cursor/*.mdc "$HOME/vault/.cursor/rules/"
```

Claude Code skills install per user or per project:

```bash
cp -r adapters/claude-code/* "$HOME/.claude/skills/"
cp -r adapters/claude-code/* "$HOME/vault/.claude/skills/"
```

Note templates for hand-written notes ship inside the engine and are served on demand:

```bash
lexicon template --list
```

Print one with `lexicon template <kind>` and adjust the fields; nothing is copied into your vault. The engine only requires YAML frontmatter with a date on source notes — see `docs/MEMORY_MODEL.md` for what lint enforces.
