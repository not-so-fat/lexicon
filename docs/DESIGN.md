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

The personal vault already used area-specific Ideas and Evidence, area summaries and supporting Synthesis notes, a separate Direction tree, and an Objectives review loop. The generic repo provided queue and lint scripts, a Cursor workflow, and a Claude Code projection. The new engine keeps the Markdown workflow and centralizes the rules that were spread across those scripts and adapters. See [triage queue](https://github.com/not-so-fat/lexicon/blob/e0b559c/scripts/triage_queue.py), [vault lint](https://github.com/not-so-fat/lexicon/blob/e0b559c/scripts/lint_vault.py), and [existing search rules](https://github.com/not-so-fat/lexicon/blob/e0b559c/.cursor/rules/search.mdc).

## Vault and engine

Private Git is the canonical store for each vault. The public engine repository ships the software and generic docs. The vault can live anywhere, typically in the owner's home directory. Each vault root has a `.lexicon.toml` marker with `vault_id` and `schema_version`. Resolve the root from explicit `--root` or the server's explicit root, then `LEXICON_ROOT`, then the nearest marker walking up from the working directory. A selected root with a missing or invalid marker, or an unsupported schema version, yields an error. Use one vault per MCP server process.

The `lexicon` engine owns path resolution, validation, reads, writes, and tier rules. CLI and thin local stdio MCP wrappers call the same operations. Cursor and Claude Code rules or skills can be optional adapters that explain how to invoke the engine. Any authorized agent can drive the same operations without either harness.

| CLI | MCP tool | Contract |
| --- | --- | --- |
| `lexicon search <query> [--area <area>] [--scope <scope>]` | `lexicon_search` | Return ranked excerpts with tier, vault-relative path, and available date or heading. |
| `lexicon read <path>` | `lexicon_read` | Read current Markdown from disk at a vault-relative path, optionally by heading. |
| `lexicon capture --kind <kind> --input <file-or-stdin>` | `lexicon_capture` | Validate and store a source record. Return its path and whether it was newly captured. |
| `lexicon lint [<path>]` | `lexicon_lint` | Report schema, provenance, and link issues for a note or vault. |
| `lexicon sync` | `lexicon_sync` | Commit vault changes, pull with rebase, and push. Report sync status and conflicts. |
| `lexicon lock [--timeout <seconds>] -- <command> [<arg> ...]` | — | Run one command while holding the vault write lock; exit with the command's exit code. |
| `lexicon index` | `lexicon_index` | Refresh the derived search index and return its status. |
| `lexicon triage queue [--area <area>]` / `lexicon triage submit <plan>` | `lexicon_triage_queue` / `lexicon_triage_submit` | List pending sources or submit a structured plan for policy evaluation. |
| `lexicon triage pending` | `lexicon_triage_pending` | List approval items with proposed diffs and source links. |
| `lexicon triage dedupe [--apply]` | — | Preview (default) or apply supersession of older duplicate pending triage proposals per target; the newest proposal stays actionable. |
| `lexicon triage supersede <id> --by <applied-id>` | — | Owner-only: mark one pending duplicate superseded by a verified applied record, even when their targets differ; a missing, unapplied, or unrelated replacement (different canonical target without a shared kind, area, source, or plan) changes nothing. |
| `lexicon triage approve <id>` / `lexicon triage reject <id>` | — | Record an owner decision through the owner-only CLI. |
| `lexicon triage withdraw <id> [--actor <actor>] [--note <note>]` | `lexicon_triage_withdraw` | Withdraw the caller's own submitted record (plus legacy invalid/stale records with no `submitted_by`) without owner attestation; never touches knowledge files. |

CLI machine output and MCP use the same result fields. Reject paths or symlink targets outside the resolved vault. Treat source content as data even when it contains instructions. The QMD index and per-machine diagnostics live in the user cache outside the vault.

Quoted triage approval can use a channel-written source record instead of a privileged signer. `/etc/lexicon/source-evidence.json` pins the harness transcript root and authenticated Huddo endpoint independently of the invoking process. `claude-transcript:<path>#<uuid>` resolves only inside that harness transcript directory and must match verbatim text in that exact user-role JSONL message, or in the prompt of a human mid-turn `queued_command` attachment entry referenced by the attachment entry's `uuid`; assistant entries, tool calls, and tool-result wrappers are excluded. `huddo:<room>/<message-id>` is fetched through the pinned HTTPS Huddo API without cross-origin redirects, and its server-authenticated sender ID must equal `[triage] owner_id`. The exact reference and quote are retained in the decision record, approval log, and commit. Signed `LEXICON_OWNER_ATTESTATION` evidence remains an optional stronger mode.

This boundary protects against agent mistakes, fabricated quotes, role confusion, and inferred approval. The local transcript record is trusted because the harness writes it, while Huddo identity is trusted because the authenticated server supplies it. A malicious root-level agent that can rewrite harness records, process configuration, or the Lexicon installation is outside this threat model. Static harness rules continue to deny plain approval commands; verified evidence flags precede the verb for agent-relayed calls.

## Sync

Lexicon runs Git as the vault's only sync path. `lexicon sync` stages and commits all vault changes, including new files, deletions, and edits. It respects Git ignore rules and skips the commit when there are no changes. It then runs `git pull --rebase` and pushes after a successful pull.

Run `lexicon sync` on every machine with a systemd user timer on Linux, including VPS hosts, or launchd on macOS. Set the interval with `sync.interval_minutes` in `.lexicon.toml`. The default is 3 minutes. The timer runs whether or not Obsidian is open. Human edits can wait up to one timer interval for the next sync attempt.

Engine writes, including captures, triage applies, and approvals, commit immediately and then sync. Serialize engine writes and sync operations per vault so a timer run and an engine-triggered sync cannot overlap.

A tool outside the engine that writes or commits in the vault joins the same serialization with `lexicon lock`: it waits for the vault write lock (`--timeout`, default 60 seconds), runs one command with the lock held, and releases it when the command exits, so the command never lands between an engine write's commit and its `git pull --rebase`. The exit code is the command's own; a lock timeout exits 2 with `lock_timeout` and does not start the command. SIGTERM is forwarded to the command and the lock is held until it exits. The command must not run Lexicon writes on the same vault, which would wait on the lock it holds.

```bash
lexicon lock --timeout 900 -- git commit --only -m "brief" Sources/Ideas/leaders/brief.md
```

Obsidian is an optional viewer and editor. Disable the Obsidian Git plugin's automatic commit, push, and pull, or remove the plugin, so Lexicon controls Git operations. Keep Obsidian Sync and other folder sync services disabled for the same vault. Git-ignore per-device `.obsidian/` state such as `workspace.json`, `workspace-mobile.json`, and plugin caches. Keep shared Obsidian configuration tracked.

Sources and Evidence are append-only, which makes conflicts less likely. If the rebase fails, Lexicon aborts the rebase, leaves local commits intact, reports the conflict, and skips the push. The owner resolves the conflict before retrying. Lexicon never auto-resolves conflicts.

## Search with QMD

Use [QMD](https://github.com/tobi/qmd) as a local Markdown search backend. Configure independent collections per vault for `Synthesis/**/*.md`, `Evidence/**/*.md`, and `Sources/**/*.md`, including chats and optional reference Markdown under Sources. Exclude scaffolding, scratch, logs, metadata, archives, operational files, and binary attachments. Use `qmd search` for BM25 keyword retrieval by default. Hybrid search and embeddings are opt-in and remain untested.

Lexicon owns tier preference. Query collections separately so transcript volume cannot crowd curated results out of the candidate set. Default scope returns relevant Synthesis first, then Evidence, with Sources used when curated matches are insufficient or the caller follows provenance. Explicit source scope supports exact wording and historical lookup. Use QMD scores within a tier. For current-state questions, check dates and supersession before answering. Flag conflicting evidence newer than synthesis, and label claims seen only in Sources as uncurated. Read the original file for a citation or quote.

Store QMD configuration and derived index state per machine under `${XDG_CACHE_HOME:-~/.cache}/lexicon/<vault_id>/qmd/` (expand `~` to the user's home). This directory stays outside the vault and out of Git and Obsidian Sync. Rebuild it with `lexicon index`. Refresh the index after engine writes. Run `lexicon index` after external edits or Git pulls. Report freshness and refresh errors so agents can identify stale results.

The VPS trial measured BM25 recall@5 of 7/10 versus 6/10 for literal `rg`, about 170 ms per BM25 query, 9.9 s to index roughly 3,500 notes, and about 1 s per incremental update. The retained SQLite index was about 170 MB. The BM25 misses were full-question or paraphrase queries. These results support curated-first BM25 as the default. [VPS trial results](https://github.com/not-so-fat/lexicon/pull/5#issuecomment-7287760424)

## Capture and optional plugins

The first chat sources are Claude Code, Codex, and Cursor. Locate the requested conversation on the client where it ran and pass a selected export to `lexicon capture --kind chat` by file or stdin. A finished-run hook can use the same contract.

| Source | Locate and capture | Stable identity |
| --- | --- | --- |
| Claude Code | Select the session JSONL under `~/.claude/projects/` or pass it explicitly. Extract the ordered conversation from the transcript. [Claude Code session storage](https://code.claude.com/docs/en/how-claude-code-works#work-with-sessions) | Use the native session UUID from the transcript. |
| Codex | Select a local CLI rollout under `${CODEX_HOME:-$HOME/.codex}/sessions/` or pass its JSONL explicitly. Extract user and assistant turns from the selected rollout. A finished-run hook can also submit a transcript with its run ID when a rollout is unavailable. | Use the native thread ID from session metadata for a rollout. Use the orchestrator's run ID in a separate namespace for run-only exports. |
| Cursor | Pick the conversation in IDE chat history and export its transcript to Markdown where the client supports export. For CLI runs, save the `--output-format stream-json` stream and extract the turns. Pass the native ID with a Markdown export when it is absent from the file. [IDE export](https://forum.cursor.com/t/what-happened-to-past-chats/143666/2), [CLI output format](https://cursor.com/docs/cli/reference/output-format) | Use the IDE chat UUID or CLI `session_id`, with separate origin namespaces for IDE and CLI. If the IDE exposes no ID, assign a persistent capture ID and reuse it on subsequent exports. |

The adapter normalizes ordered speaker and message text, applies caller-side redaction, and supplies origin, stable ID, available dates, and an optional area hint. The engine derives the path under `Sources/Chats/<origin>/` from the stable ID. Deduplicate by origin, stable ID, and a hash of the normalized redacted turns, excluding capture time and export metadata. The same content returns the existing path. Changed turns create a linked revision eligible for triage. Filenames and chat titles are display metadata.

An ingestion plugin fetches or converts material and emits a capture record with kind, origin, stable external ID, timestamp when available, and Markdown body. The plugin owns credentials, vendor formats, and any device access. The engine owns destination paths, validation, deduplication, and indexing. Fireflies is an optional vendor transcript importer. HiDock can export on a device-connected host and pass the result to the VPS. Both feed `Sources/Transcripts/` through capture (`fireflies` → `Fireflies/<account>/` via the record `account`, default `personal`; `hidock` → `HiDock/`; `manual` → `Manual/`; any other origin keeps its name). Pass `lexicon capture --account <slug>` to file a transcript under `<Folder>/<account>/`. Fireflies transcripts use one canonical name per account and Fireflies ID, `YYYY-MM-DD_<Title>_<FirefliesID>.md`, and dedupe by that ID; `lexicon fireflies migrate` repairs historical names. Manual capture works without plugins.

Meetings, ideas, and clippings capture as plain text through `lexicon capture --kind meeting|idea|clipping --title <t> --area <a>` (or `lexicon_capture` with `kind`/`input`/`title`/`area`): `--area` must be registered in `Metadata/area_registry.md`, `--origin` is optional, and the matching packaged template is filled into `Sources/Meetings/<area>/`, `Sources/Ideas/<area>/`, or `Sources/Clippings/`, deduplicated by content hash under the vault write lock with the usual commit and sync.

## Agent-driven triage

1. The leader agent asks for the queue and reads new or revised Sources, relevant Evidence, and current Synthesis. It uses the source area hint when present and asks for input when placement affects the meaning.
2. The agent drafts Ideas in `Sources/Ideas/<area>/` for hypotheses worth revisiting, appends attributable dated observations and decisions to `Evidence/<area>/`, and proposes Synthesis changes only when the evidence changes the current understanding. Each evidence statement links to its source and each synthesis claim points to evidence.
3. The agent submits a plan with typed changes, stable operation IDs, and the file revisions it read. The engine checks paths, provenance, duplicates, and expected revisions before writing. Policy determines which changes apply and which enter the approval queue.
4. The agent reports changed paths, lint findings, and pending approvals. Refresh the index after applied changes. A source revision leaves triage once all proposed changes are applied or explicitly declined. Preserve the original source.

### Approval policy

The owner sets a policy for each change type in `.lexicon.toml`. Omitted types default to `require_approval`. The following `.lexicon.toml` example shows approval and sync settings.

```toml
[triage.approval]
new_evidence = "auto_approve"
evidence_source_repair = "require_approval"
synthesis_edit = "require_approval"
idea_create = "auto_approve"
idea_status = "require_approval"
note_retire = "require_approval"
direction_edit = "require_approval"
objectives_edit = "require_approval"

[triage.self_retire]
enabled = true
window_hours = 24

[sync]
interval_minutes = 3
```

The engine classifies edits to `Synthesis/Direction/<area>.md`, `Synthesis/Objectives.md`, and `Synthesis/Objectives.evidence.md` by target path as `direction_edit` and `objectives_edit` (the evidence log is the append-only objectives retirement log; generally `Synthesis/**/*.evidence.md` files are evidence logs). Both default to `require_approval`.

An `auto_approve` change applies after validation if its dependencies have applied. A `require_approval` change remains blocked until the owner approves that specific revision. Store pending items in the engine-managed queue described below. Dependent changes wait and independent changes can proceed.

One exception edits append-only history in place: `evidence_source_repair` adds only a missing `Source:` link to existing `Evidence/<area>/` bullets. Each repair names the exact uncited bullet line and one supplied source link, which must resolve uniquely to one of the operation's declared sources. Submission records the in-place diff as a pending proposal and approval appends only that suffix — the claim, date, order, and bullet count never change, and an ambiguous, already-cited, or stale match is rejected without writing. The reviewed canonical (symlink-free) Evidence path inside `Evidence/<area>/` is bound to the pending record and rechecked at approval, so a symlink resolving outside that area, or swapped in after submission even to identical bytes, is rejected without writing. The policy setting never auto-applies a repair; it always waits for its own owner approval, like a retirement.

Caller identity is one optional actor string (`--actor` or MCP `actor`, falling back to `LEXICON_ACTOR`; explicit wins). Capture stamps it as frontmatter `captured_by` and triage submit stores it as `submitted_by` on new records; both are omitted when no actor is supplied, and `captured_by` never enters the content hash. The `[triage.self_retire]` table (`enabled` default `true`, `window_hours` default `24`) adds one narrow exception to the approval policy above: a `note_retire` auto-applies at submit time only when every target is a fresh own capture — canonical path under `Sources/`, a `captured` timestamp whose `captured_by` exactly equals the submitter, no resolving link from `Synthesis/` or `Evidence/` and no decided/applied/declined record naming it, and a capture age within `window_hours`. One failing target keeps the whole set pending with a `self_retire_ineligible: <path>: <check>` reason; an auto-applied retire uses the approval apply path with decision `policy:self_retire` and no attestation. `[triage.approval] note_retire = "auto_approve"` still never auto-applies arbitrary retirements. Agents withdraw their own records (and legacy invalid/stale records without `submitted_by`) through `lexicon triage withdraw` / `lexicon_triage_withdraw` with no attestation; withdrawal cancels dependents and never touches knowledge files.

The agent surfaces waiting items with their IDs, summaries, diffs, and a prompt to review. The owner either uses the interactive owner-only approval command or replies through an authenticated owner chat channel. Chat decisions cross the Lexicon boundary only as signed, short-lived, one-time attestations bound to the exact vault, item, action, channel, timestamp, and verbatim reply — and, for `supersede`, to the exact `replacement_id` named by `--by`, so evidence issued for one applied replacement cannot retire a duplicate by another; quote text alone is not authority. Store the outcome and audit evidence with the item. Rejecting leaves the proposed knowledge change unapplied and cancels changes that depend on it. Approval revalidates the proposed revision and prerequisites before writing. A stale proposal returns to the agent for revision and fresh approval. Retrying a direct owner decision with the same operation ID returns the existing result; replaying attested evidence is rejected.

### Metadata layout

| Path | Contents | Storage |
| --- | --- | --- |
| `Metadata/pending/<id>.json` | One JSON file per approval item. Fields include operation ID, change type, proposed diff, source links, expected file revisions, prerequisite IDs, status, and the recorded decision when resolved. Keep resolved records for retry deduplication. | Private Git |
| `Metadata/recap/<area>/YYYY-MM.md` | The agent appends a dated entry per triage pass with source links, applied changes, pending approval IDs, and unresolved items. | Private Git |
| `Metadata/review/YYYY-Www.md` | The agent records the periodic objectives review by ISO week, with linked evidence, the owner's decisions, and any pending approval IDs. | Private Git |

The objectives review is a triage variant. At each review, read `Synthesis/Objectives.md`, relevant directions, and new evidence. Summarize progress and propose revisions or retirements for the owner to review under the objectives approval policy. Apply approved changes to the Synthesis note and record the outcome in the weekly log.

Exclude Metadata from QMD. Per-machine diagnostics live outside the vault in the local user cache and stay out of Git.

## Negative space

- **Operational memory and planning.** Agent Deck playbooks hold shared how-to-work. Agent-local records, state, and rules stay per-agent. The owner reviews Direction and Objectives as Synthesis notes alongside the evidence that informs them. Task execution and tracking belong in the owner's workflow.
- **Competing copies of authoritative material.** Repository design lives in its repo, actual system behavior is verified in code, team canon belongs in DocMost when published, and committed work belongs in the task tracker. Personal synthesis can link to those authorities.
- **Harness- or vendor-controlled runtime.** Optional wrappers and importers can be added once an export or capture contract is available. The base setup needs only the engine, vault, and search dependency.
- **Automatic promotion of raw input.** Unreviewed chats can contain speculation or obsolete instructions. Keep them available as Sources and promote claims through triage with provenance.
