# Lexicon

**Knowledge base with AI agents, especially for dynamic knowledge**

We come across a lot of knowledge through different activities.

- Work with AI agents
- Our own notes
- Messages
- Meetings and chats
- URLs we or our friends are interested in

Our AI agents should help us organize this knowledge, and they should get much stronger with it.
Especially when we want to clone ourselves as agents, this knowledge is critical input for them to work.

The key insight comes from [Zettelkasten](https://zettelkasten.de/overview/), a knowledge management methodology.

## Principles

- Dump any data (missing data is more costly).
- Split source data (the dump) and curated data (for long-term search).
- Search curated data first. Go back to the source when we need more detail or missed something.
- Manage knowledge as statements. A statement is one claim or observation we can understand and check on its own.
- Organize statements into different areas. An area is a named domain of knowledge, such as a project or a recurring subject.

See [Architecture](ARCHITECTURE.md) for the scope of Lexicon and [Memory model](docs/MEMORY_MODEL.md) for the vault layout.

## Solution Idea

1. Data is dumped into the `Sources/` directory.
   - Meeting transcripts
   - Notes by humans and agents
   - Clips from websites
   - Agent chats
2. Facts are accumulated in append-only `Evidence/`.
   - Project decisions
   - People
3. Periodically, the owner reviews important decisions and adds, modifies, or deletes entries in `Synthesis/`.
   - Directions
   - Objectives

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/not-so-fat/lexicon/main/install.sh | sh -s -- --vault <your-private-vault-git-url> --path "$HOME/vault"
```

See [Setup](docs/SETUP.md) for requirements, new vaults, and upgrades.

## First use

From inside your vault, list the available note templates and search for a topic:

```bash
lexicon template --list
lexicon search "project decisions"
```

See [Capture](docs/CAPTURE.md) to add material and [Setup](docs/SETUP.md) to review proposed changes.

## More details

See [the redesign spec](docs/DESIGN.md) for the engine, search, and triage. [Setup](docs/SETUP.md) covers installing the engine and running your first triage pass; [Updating](docs/UPDATING.md) covers engine upgrades; [Memory model](docs/MEMORY_MODEL.md) covers the tiers and lint rules; [Objectives](docs/OBJECTIVES.md) covers the review ritual. [Publishing](docs/PUBLISHING.md) covers cutting a release, and the [Changelog](CHANGELOG.md) lists what changed. [Adapters](adapters/README.md) are optional harness-side pointers into the engine.

[MIT license](LICENSE).
