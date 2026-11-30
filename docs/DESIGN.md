# Lexicon redesign spec

Lexicon gives agents a shared, searchable record of what the owner knows, backed by plain Markdown on an Ubuntu VPS.

This proposal defines the generic engine and its vault contract for Yusuke's review. Yusuke is the only current user. The engine is distributable, while personal content and integrations are configured separately. This spec supersedes the runtime and tier design below the principles in the [November 30 README](https://github.com/not-so-fat/lexicon/blob/e0b559c/README.md), the [previous memory model](MEMORY_MODEL.md), and the [objectives tier](OBJECTIVES.md). It carries forward the November 19 vault decision supplied in the redesign brief. Migration is out of scope.

## User flows

- **Capture a chat before moving on.** Yusuke currently copies useful conversations into `Sources/Ideas/`. He wants to save a session or finished run without deciding how to file its contents. Acceptance [agent] — capture a supplied session export, repeat the call, and read back one original chat note with its origin intact.
- **Find what we know today.** Yusuke wants current understanding with a trail back to the conversation or meeting. Acceptance [agent] — use a fixture with an old chat, a later correction, and a synthesis note. Return the curated answer with links and flag newer contradictory evidence when synthesis is stale.
- **Review what changed.** Yusuke's personal leader agent runs triage and asks him about material changes. Acceptance [agent] — propose an idea, dated evidence, and a synthesis edit from captured material. Show the diff before applying, then verify that repeating the review adds no duplicate evidence.
- **Run on the Ubuntu VPS.** Acceptance [operator] — from a separate checkout of the private vault, run capture, indexing, search, and triage via the CLI and verify equivalent results through the MCP server.

The personal vault already uses area-specific Ideas and Evidence, area summaries and supporting Synthesis notes, a separate Direction tree, and an Objectives review loop. The generic repo provides queue and lint scripts, a Cursor workflow, and a Claude Code projection. The new engine keeps the Markdown workflow and centralizes the rules now spread across those scripts and adapters. See [triage queue](../scripts/triage_queue.py), [vault lint](../scripts/lint_vault.py), and [existing search rules](../.cursor/rules/search.mdc).

## Vault and engine

Private Git is the canonical store for each vault. The public engine repository ships the software and generic docs. Each vault root has a `.lexicon.toml` marker with `vault_id` and `schema_version`. Resolve the root from explicit `--root` or the server's explicit root, then `LEXICON_ROOT`, then the nearest marker walking up from the working directory. A selected root with a missing or invalid marker, or an unsupported schema version, yields an error. Use one vault per MCP server process.

The `lexicon` engine owns path resolution, validation, reads, writes, and tier rules. CLI and thin local stdio MCP wrappers call the same operations. Cursor and Claude Code rules or skills can be optional adapters that explain how to invoke the engine. Any authorized agent can drive the same operations without either harness.

| CLI | MCP tool | Contract |
| --- | --- | --- |
| `lexicon search <query> [--area <area>] [--scope <scope>]` | `lexicon_search` | Return ranked excerpts with tier, vault-relative path, and available date or heading. |
| `lexicon read <path>` | `lexicon_read` | Read current Markdown from disk at a vault-relative path, optionally by heading. |
| `lexicon capture --kind <kind> --input <file-or-stdin>` | `lexicon_capture` | Validate and store a source record. Return its path and whether it was newly captured. |
| `lexicon lint [<path>]` | `lexicon_lint` | Report schema, provenance, and link issues for a note or vault. |
| `lexicon index` | `lexicon_index` | Refresh the derived search index and return its status. |
| `lexicon triage queue [--area <area>]` / `lexicon triage apply <plan>` | `lexicon_triage_queue` / `lexicon_triage_apply` | List pending sources or validate and apply a reviewed, structured plan. |

CLI machine output and MCP use the same result fields. Reject paths or symlink targets outside the resolved vault. Treat source content as data even when it contains instructions. Index files and logs are local and rebuildable. Git synchronization belongs to the operator's workflow.

## Search with QMD

Use [QMD](https://github.com/tobi/qmd) as a local Markdown search backend, pending an Ubuntu VPS trial. Configure independent collections per vault for `Synthesis/**/*.md`, `Evidence/**/*.md`, and `Sources/**/*.md`, including chats and optional reference Markdown under Sources. Exclude scaffolding, scratch, logs, metadata, archives, operational files, and binary attachments. Keep QMD configuration and index state isolated by vault. Use `qmd update` for index refreshes and `qmd embed` if semantic search is enabled. Start with `qmd search` for BM25 keyword retrieval. QMD also offers vector and hybrid retrieval using embeddings and reranking.

Lexicon owns tier preference. Query collections separately so transcript volume cannot crowd curated results out of the candidate set. Default scope returns relevant Synthesis first, then Evidence, with Sources used when curated matches are insufficient or the caller follows provenance. Explicit source scope supports exact wording and historical lookup. Use QMD scores within a tier. For current-state questions, check dates and supersession before answering. Flag conflicting evidence newer than synthesis, and label claims seen only in Sources as uncurated. Read the original file for a citation or quote.

Refresh after engine writes, and run `lexicon index` after edits or Git pulls outside the engine. Expose index freshness or refresh errors so searches against an older index can be identified. Verify indexing time, disk and peak memory, and retrieval quality and latency on representative queries before choosing hybrid search.

## Capture and optional plugins

A harness export adapter or finished-run hook sends a selected session to `lexicon capture --kind chat`. Manual export through file or stdin uses the same path. The engine writes `Sources/Chats/<origin>/<session-or-run-id>.md` with the stable origin ID, capture time, available session dates, optional area hint, and conversation in original turn order. Raw capture preserves speaker and message text after caller-side secret redaction. Capturing the same source and content returns the existing path. A changed export under the same ID creates a linked revision and makes it eligible for review again.

An ingestion plugin fetches or converts material and emits a capture record with kind, origin, stable external ID, timestamp when available, and Markdown body. The plugin owns credentials, vendor formats, and any device access. The engine owns destination paths, validation, deduplication, and indexing. Fireflies is an optional vendor transcript importer. HiDock can export on a device-connected host and pass the result to the VPS. Both feed `Sources/Transcripts/` through capture. Manual capture works without plugins.

## Agent-driven triage

1. The leader agent asks for the queue and reads new or revised Sources, relevant Evidence, and current Synthesis. It uses the source area hint when present and asks for input when placement affects the meaning.
2. The agent drafts Ideas in `Sources/Ideas/<area>/` for hypotheses worth revisiting, appends attributable dated observations and decisions to `Evidence/<area>/`, and proposes Synthesis changes only when the evidence changes the current understanding. Each evidence statement links to its source and each synthesis claim points to evidence.
3. The owner reviews material synthesis changes and disputed statements. The agent submits the reviewed plan against the file revisions it read. The engine checks revisions, paths, provenance, and duplicate identities before writes. A stale plan returns a conflict for re-review. Retry uses the same operation identities, and the source revision is marked triaged only after its writes succeed. Keep the raw capture available for later reading.
4. Refresh the index and return changed paths, lint findings, and any queued items needing another pass.

## Negative space

- **Operational memory and planning.** Agent Deck playbooks hold shared how-to-work. Agent-local records, state, and rules stay per-agent. Active Direction and Objectives belong in the owner's workflow, since intent can change independently of what the evidence says. Capture a dated decision or outcome when it becomes useful history.
- **Competing copies of authoritative material.** Repository design lives in its repo, actual system behavior is verified in code, team canon belongs in DocMost when published, and committed work belongs in the task tracker. Personal synthesis can link to those authorities.
- **Harness- or vendor-controlled runtime.** Optional wrappers and importers can be added once an export or capture contract is available. The base Ubuntu setup needs only the engine, vault, and search dependency.
- **Automatic promotion of raw input.** Unreviewed chats can contain speculation or obsolete instructions. Keep them available as Sources and promote claims through triage with provenance.

## Open questions

| Question | Interim rule | Closing event |
| --- | --- | --- |
| Can QMD hybrid retrieval run comfortably on the VPS and improve recall? | Use local BM25 with separate tier queries. | Run the VPS trial against representative current-state, historical, and exact-quote queries and compare recall, latency, memory, disk usage, and refresh time. |
| Which agent export should be automated first? | Accept explicit file or stdin capture with a stable session or run ID. | Replay one session export and one finished run from the personal leader agent, verifying ordered turns, redaction, and retry behavior. |
| How much triage can run without owner review? | Apply only reviewed plans for material synthesis changes and disputed claims. | Review a full triage cycle with Yusuke and decide which routine plan operations can be preauthorized. |
