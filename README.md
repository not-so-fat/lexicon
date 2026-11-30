# Lexicon

Lexicon is a local Markdown knowledge base that helps AI agents organize what we learn and use it as the world changes.

## Principles

We pick up knowledge from working with agents, writing notes, reading messages, attending meetings, and following links. Our agents should help us organize what we learn and get better at working with it. If we want agents that can act as copies of ourselves, this knowledge is critical input.

- **Dump any data.** Missing something is more costly than keeping raw material we may never need.
- **Search curated data first.** Keep the original material for quotes, context, and anything we missed in curation.
- **Work in statements.** A statement is one claim or observation that can be understood, linked, and checked on its own.
- **Organize by area.** An area is a named domain of knowledge, such as a project or a recurring subject, that groups related statements.

The approach draws on [Zettelkasten](https://zettelkasten.de/overview/), especially atomic notes and links that connect them.

Memory = Knowledge (facts about the world) + Operational insights (how to work, records, state, rules). Across agents, share knowledge in Lexicon and how-to-work in Agent Deck playbooks. Everything else stays per-agent. Lexicon's scope is the knowledge base. Agent state, operating rules, and work tracking live outside it.

## Key structure

| Tier | Path | Purpose |
| --- | --- | --- |
| Sources | `Sources/Chats/`, `Sources/Ideas/`, `Sources/Meetings/`, `Sources/Transcripts/`, `Sources/Clippings/` | Keep raw agent chats, ideas to review, meeting notes, transcripts, and web clippings. |
| Evidence | `Evidence/<area>/` | Append dated statements with links to their sources. Record corrections as new statements. |
| Synthesis | `Synthesis/<area>.md` and supporting notes | Maintain the current understanding by area, with links to evidence. The owner reviews important changes. |

Direction and Objectives move out of the knowledge tiers. Goals and plans express intent and belong in the owner's workflow. Reusable ways of working belong in playbooks. Decisions and outcomes worth remembering stay as dated Evidence, with their current implications in Synthesis.

## More details

See [the redesign spec](docs/DESIGN.md) for the engine, search, and triage. [Setup](docs/SETUP.md) and [Updating](docs/UPDATING.md) describe the previous runtime and are **to be revised**.

[MIT license](LICENSE).
