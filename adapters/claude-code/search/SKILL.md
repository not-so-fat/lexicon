---
name: lexicon-search
description: Search and read the Lexicon vault before answering from memory
---

# Lexicon search

Use before answering from vault memory. Run commands from the vault root.

Search curated memory first:

```bash
lexicon search "<query>"
lexicon search "<query>" --area <area>
```

Pin a tier only when asked, or use sources for exact wording and history:

```bash
lexicon search "<query>" --scope sources
lexicon search "<query>" --scope synthesis
```

Read the original note for any citation or quote:

```bash
lexicon read <vault-relative-path>
lexicon read <vault-relative-path> --heading "<heading>"
```

When results look stale, check index freshness (`lexicon index --status`)
or rebuild it (`lexicon index`).

MCP equivalents: `lexicon_search`, `lexicon_read`, `lexicon_index`.
Tier rules live in the engine; this skill only maps intent to commands.
See `docs/MEMORY_MODEL.md` for the tiers.
