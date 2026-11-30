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

Memory = Knowledge (facts about the world) + Operational insights (how to work, records, state, rules). Across agents, share knowledge in Lexicon and how-to-work in Agent Deck playbooks. Everything else stays per-agent. Lexicon is the local Markdown knowledge base. Agent state, operating rules, and work tracking live outside it.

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

## Key structure

| Tier | Path | Purpose |
| --- | --- | --- |
| Sources | `Sources/Chats/`, `Sources/Ideas/`, `Sources/Meetings/`, `Sources/Transcripts/`, `Sources/Clippings/` | Keep raw agent chats, ideas to review, meeting notes, transcripts, and web clippings. |
| Evidence | `Evidence/<area>/` | Append dated statements with links to their sources. Record corrections as new statements. |
| Synthesis | `Synthesis/<area>.md` and supporting notes | Maintain the current understanding by area, with links to evidence. The owner reviews important changes. |

Direction and Objectives move out of the knowledge tiers. Goals and plans express intent and belong in the owner's workflow. Reusable ways of working belong in playbooks. The examples above belong in Synthesis when they describe what we have decided or learned about directions and objectives. Keep the decisions and outcomes themselves as dated Evidence.

## More details

See [the redesign spec](docs/DESIGN.md) for the engine, search, and triage. [Setup](docs/SETUP.md) and [Updating](docs/UPDATING.md) describe the previous runtime and are **to be revised**.

[MIT license](LICENSE).
