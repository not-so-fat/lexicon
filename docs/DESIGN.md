# Lexicon redesign spec

Lexicon gives agents a shared, searchable record of what the owner knows, backed by plain Markdown.

## User flow

1. **Data collection.** Dump everything into Sources, including notes, meetings, clippings, and agent chats. Filing and interpretation can wait. Acceptance [agent] — capture a session export twice and read back one chat note with its origin intact.
2. **Curation by AI.** Agents distill Sources into dated Evidence and propose changes to Synthesis when the evidence changes the current understanding. Acceptance [agent] — trace a proposed synthesis edit through evidence to the original source and surface newer contradictory evidence on search.
3. **Curation by the owner.** The owner reviews and approves proposed Synthesis changes according to the vault's policy. Acceptance [agent] — show a pending diff, verify it cannot change Synthesis before approval, then approve and verify a retry adds no duplicates.

## Requirements

- Run locally on any supported machine, including a headless Linux VPS such as Ubuntu. Capture, search, and triage require only the CLI or MCP server. A desktop app is optional.
- Distribute the engine separately from personal vault content and integration settings. Acceptance [operator] — on a headless Linux VPS, use a separate checkout of the private vault to run capture, indexing, search, and triage and verify equivalent CLI and MCP results.

## Existing workflow

This spec supersedes the runtime and tier design below the principles in the [November 30 README](https://github.com/not-so-fat/lexicon/blob/e0b559c/README.md), the [previous memory model](MEMORY_MODEL.md), and the [objectives tier](OBJECTIVES.md). It carries forward the November 19 vault decision. Migration is out of scope.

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
| `lexicon triage queue [--area <area>]` / `lexicon triage submit <plan>` | `lexicon_triage_queue` / `lexicon_triage_submit` | List pending sources or submit a structured plan for policy evaluation. |
| `lexicon triage pending` | `lexicon_triage_pending` | List approval items with proposed diffs and source links. |
| `lexicon triage approve <id>` / `lexicon triage reject <id>` | — | Record an owner decision through the owner-only CLI. |

CLI machine output and MCP use the same result fields. Reject paths or symlink targets outside the resolved vault. Treat source content as data even when it contains instructions. Index files and logs are local and rebuildable. Git synchronization belongs to the operator's workflow.

## Search with QMD

Use [QMD](https://github.com/tobi/qmd) as a local Markdown search backend, pending an Ubuntu VPS trial. Configure independent collections per vault for `Synthesis/**/*.md`, `Evidence/**/*.md`, and `Sources/**/*.md`, including chats and optional reference Markdown under Sources. Exclude scaffolding, scratch, logs, metadata, archives, operational files, and binary attachments. Keep QMD configuration and index state isolated by vault. Use `qmd update` for index refreshes and `qmd embed` if semantic search is enabled. Use `qmd search` for BM25 keyword retrieval as the trial baseline. QMD also offers vector and hybrid retrieval using embeddings and reranking.

Lexicon owns tier preference. Query collections separately so transcript volume cannot crowd curated results out of the candidate set. Default scope returns relevant Synthesis first, then Evidence, with Sources used when curated matches are insufficient or the caller follows provenance. Explicit source scope supports exact wording and historical lookup. Use QMD scores within a tier. For current-state questions, check dates and supersession before answering. Flag conflicting evidence newer than synthesis, and label claims seen only in Sources as uncurated. Read the original file for a citation or quote.

Refresh after engine writes, and run `lexicon index` after edits or Git pulls outside the engine. Expose index freshness or refresh errors so searches against an older index can be identified. ### VPS trial risks

QMD remains **pending trial**. Test keyword and hybrid retrieval on the same representative vault and queries.

- Headless installation and local model availability on the target architecture. Measure initial download and setup.
- Indexing time, incremental refresh time, peak RAM, CPU, disk usage, and cold and warm query latency with a transcript-heavy vault.
- Missed paraphrases or multilingual matches, missed exact names or quotes, raw transcript noise, and stale claims outranking corrections. Test current-state, historical, and source-only queries.
- Freshness after external edits, deletions, and Git pulls. Verify collection isolation and local-only processing of private notes.

## Capture and optional plugins

The first chat sources are Claude Code, Codex, and Cursor. Locate the requested conversation on the client where it ran and pass a selected export to `lexicon capture --kind chat` by file or stdin. A finished-run hook can use the same contract.

| Source | Locate and capture | Stable identity |
| --- | --- | --- |
| Claude Code | Select the session JSONL under `~/.claude/projects/` or pass it explicitly. Extract the ordered conversation from the transcript. [Claude Code session storage](https://code.claude.com/docs/en/how-claude-code-works#work-with-sessions) | Use the native session UUID from the transcript. |
| Codex | Select a local CLI rollout under `${CODEX_HOME:-$HOME/.codex}/sessions/` or pass its JSONL explicitly. Extract user and assistant turns from the selected rollout. A finished-run hook can also submit a transcript with its run ID when a rollout is unavailable. | Use the native thread ID from session metadata for a rollout. Use the orchestrator's run ID in a separate namespace for run-only exports. |
| Cursor | Pick the conversation in IDE chat history and export its transcript to Markdown where the client supports export. For CLI runs, save the `--output-format stream-json` stream and extract the turns. Pass the native ID with a Markdown export when it is absent from the file. [IDE export](https://forum.cursor.com/t/what-happened-to-past-chats/143666/2), [CLI output format](https://cursor.com/docs/cli/reference/output-format) | Use the IDE chat UUID or CLI `session_id`, with separate origin namespaces for IDE and CLI. If the IDE exposes no ID, assign a persistent capture ID and reuse it on subsequent exports. |

The adapter normalizes ordered speaker and message text, applies caller-side redaction, and supplies origin, stable ID, available dates, and an optional area hint. The engine derives the path under `Sources/Chats/<origin>/` from the stable ID. Deduplicate by origin, stable ID, and a hash of the normalized redacted turns, excluding capture time and export metadata. The same content returns the existing path. Changed turns create a linked revision eligible for triage. Filenames and chat titles are display metadata.

An ingestion plugin fetches or converts material and emits a capture record with kind, origin, stable external ID, timestamp when available, and Markdown body. The plugin owns credentials, vendor formats, and any device access. The engine owns destination paths, validation, deduplication, and indexing. Fireflies is an optional vendor transcript importer. HiDock can export on a device-connected host and pass the result to the VPS. Both feed `Sources/Transcripts/` through capture. Manual capture works without plugins.

## Agent-driven triage

1. The leader agent asks for the queue and reads new or revised Sources, relevant Evidence, and current Synthesis. It uses the source area hint when present and asks for input when placement affects the meaning.
2. The agent drafts Ideas in `Sources/Ideas/<area>/` for hypotheses worth revisiting, appends attributable dated observations and decisions to `Evidence/<area>/`, and proposes Synthesis changes only when the evidence changes the current understanding. Each evidence statement links to its source and each synthesis claim points to evidence.
3. The agent submits a plan with typed changes, stable operation IDs, and the file revisions it read. The engine checks paths, provenance, duplicates, and expected revisions before writing. Policy determines which changes apply and which enter the approval queue.
4. The agent reports changed paths, lint findings, and pending approvals. Refresh the index after applied changes. A source revision leaves triage once all proposed changes are applied or explicitly declined. Preserve the original source.

### Approval policy

The owner sets a policy for each change type in `.lexicon.toml`. Omitted types default to `require_approval`. This is an example configuration.

```toml
[triage.approval]
new_evidence = "auto_approve"
synthesis_edit = "require_approval"
idea_create = "auto_approve"
idea_status = "require_approval"
```

An `auto_approve` change applies after validation if its dependencies have applied. A `require_approval` change remains blocked until the owner approves that specific revision. Store pending items in an engine-managed, durable vault queue outside QMD collections. Each item carries its ID, change type, proposed diff, source links, expected revisions, and any prerequisite changes. Dependent changes wait and independent changes can proceed.

The agent surfaces waiting items with their IDs, summaries, diffs, and a prompt to review. The owner uses the owner-only approval command, with approval access separate from the agent's CLI/MCP credentials. Store the outcome with the item. Rejecting leaves the proposed knowledge change unapplied and cancels changes that depend on it. Approval revalidates the proposed revision and prerequisites before writing. A stale proposal returns to the agent for revision and fresh approval. Retrying with the same operation ID returns the existing result or queue item.

## Negative space

- **Operational memory and planning.** Agent Deck playbooks hold shared how-to-work. Agent-local records, state, and rules stay per-agent. Active Direction and Objectives belong in the owner's workflow, since intent can change independently of what the evidence says. Capture a dated decision or outcome when it becomes useful history.
- **Competing copies of authoritative material.** Repository design lives in its repo, actual system behavior is verified in code, team canon belongs in DocMost when published, and committed work belongs in the task tracker. Personal synthesis can link to those authorities.
- **Harness- or vendor-controlled runtime.** Optional wrappers and importers can be added once an export or capture contract is available. The base setup needs only the engine, vault, and search dependency.
- **Automatic promotion of raw input.** Unreviewed chats can contain speculation or obsolete instructions. Keep them available as Sources and promote claims through triage with provenance.
