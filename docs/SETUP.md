# Setup

Lexicon turns scattered notes, chats, meetings, and clippings into a searchable knowledge base that you and your agents curate together.

The flow has three stages. First you **collect**: dump everything raw into `Sources/`, including agent chats, meeting notes, and web clippings. Then **AI curation** distills sources into dated `Evidence/` statements and proposes `Synthesis/` updates through triage. Finally **owner curation**: you review and approve the proposed synthesis changes, so the curated record only changes when you say so.

This page takes you from an empty machine to that loop in a few commands. The [memory model](MEMORY_MODEL.md) explains the tiers, and the [objectives](OBJECTIVES.md) page explains the review ritual.

## Requirements

- macOS or Linux.
- git, Node 22, gh, uv.

On macOS:

```bash
brew install git node@22 gh uv
export PATH="$(brew --prefix node@22)/bin:$PATH"
```

On Debian/Ubuntu:

```bash
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt-get install -y git nodejs gh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

`lexicon setup` re-checks the toolchain and prints the fix when one is missing.

## Install

With the Requirements installed:

```bash
uv tool install lexicon-kb
lexicon setup --vault <your-private-vault-git-url> --path "$HOME/vault"
```

`lexicon setup` checks the prerequisites, installs the pinned QMD search backend, clones the vault (or adopts the directory if it already holds one), builds the first search index, installs the periodic sync timer, and checks the Obsidian Git settings. If Obsidian Git auto-sync is on, add `--fix-obsidian-git` to turn it off (with a backup). To deny agents the owner-only triage commands, add `--fix-deny` (or run `lexicon doctor --fix`); both install the same Claude and Codex deny rules with backups.

Without uv, use the fallback one-liner instead. It installs uv if it is missing, then installs the pinned `lexicon-kb` tool and runs `lexicon setup`:

```bash
curl -fsSL https://raw.githubusercontent.com/not-so-fat/lexicon/main/install.sh | sh -s -- --vault <your-private-vault-git-url> --path "$HOME/vault"
```

Then confirm the machine is healthy:

```bash
lexicon doctor
```

`lexicon doctor` reports one line per check and exits 1 when any check fails; it only prints `fix:` hints, while `lexicon setup` applies the fixes. Resolve the vault root by running commands from inside the vault. Outside the vault, pass `--root`, or set `LEXICON_ROOT`. The engine also walks up from the working directory to the nearest `.lexicon.toml` marker. If none of those find a vault, the engine falls back to `default_root` in `${XDG_CONFIG_HOME:-~/.config}/lexicon/config.toml` recorded by `lexicon setup`.

The timer runs `lexicon sync` every few minutes (see `sync.interval_minutes` in `.lexicon.toml`, default 3) through a systemd user timer on Linux or launchd on macOS, whether or not any editor is open. It records a PATH at install time: the directories containing `lexicon`, `qmd` and `node` (when found) followed by `~/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin`, deduplicated. After installing or moving `qmd` or `node`, re-run `lexicon sync install-timer` to refresh the recorded PATH. Preview the timer files without writing them with `lexicon sync install-timer --dry-run`.

Check the vault identity and approval policy at any time:

```bash
lexicon info
```

## New vault

Starting fresh instead of cloning? Create the vault layout, point it at a new private remote, and push once:

```bash
lexicon init "$HOME/vault"
cd "$HOME/vault"
git init -b main .
git remote add origin <your-private-vault-git-url>
lexicon sync
git push -u origin main
```

Note templates are served on demand by `lexicon template` and are never copied into the vault. The first `lexicon sync` commits locally and reports `no_upstream`; after the manual push, later syncs commit, pull with rebase, and push on their own. Engine writes such as captures and approvals commit and sync immediately, so a manual `lexicon sync` mostly matters after you edit files by hand.

Then run `lexicon setup --path "$HOME/vault"` (or the fallback one-liner above) to finish the machine setup: prerequisites, QMD backend, index, and timer.

## Upgrade

```bash
uv tool upgrade lexicon-kb && lexicon setup --path "$HOME/vault"
```

Without uv, re-run the fallback one-liner; it is a no-op when the pinned release is already installed:

```bash
curl -fsSL https://raw.githubusercontent.com/not-so-fat/lexicon/main/install.sh | sh -s -- --vault <your-private-vault-git-url> --path "$HOME/vault"
```

Then check health:

```bash
lexicon doctor
```

See [Updating](UPDATING.md) for the full upgrade notes, including the pre-rename `lexicon` tool migration.

## Register the MCP server

`lexicon mcp` serves one vault to MCP clients over stdio. Run one server process per vault, with the vault selected by `--root`. Agents get search, read, capture, lint, sync, index, triage, and guide tools plus the workflow prompts; the approval boundary stays on the owner-only CLI (interactive or signed owner-chat evidence), so there are no approve or reject MCP tools.

Register from setup (repeatable, idempotent, backs up before changing):

```bash
lexicon setup --agent claude --path "$HOME/vault"
lexicon setup --agent codex --agent cursor --path "$HOME/vault"
```

Setup registers the user scope for Claude Code (`claude mcp add` with `--scope user`), `[mcp_servers.lexicon]` in `~/.codex/config.toml` for Codex, and the `lexicon` entry in `~/.cursor/mcp.json` for Cursor — each bound to the selected vault via `--root` argv. Existing servers and configuration are preserved, repeats are no-ops, and nothing is written into the vault. Without `--agent`, setup registers nothing. Like the Claude CLI, setup honors `CLAUDE_CONFIG_DIR`: when set, the Claude user config lives at `$CLAUDE_CONFIG_DIR/.claude.json` instead of `~/.claude.json`. An existing-but-different Claude entry is updated via `claude mcp remove` followed by `claude mcp add`.

Manual equivalents (setup runs these shapes for you):

```bash
claude mcp add lexicon --scope user -- lexicon --root "$HOME/vault" mcp
```

```toml
[mcp_servers.lexicon]
command = "lexicon"
args = ["--root", "/path/to/vault", "mcp"]
```

```json
{
  "mcpServers": {
    "lexicon": {
      "command": "lexicon",
      "args": ["--root", "/path/to/vault", "mcp"]
    }
  }
}
```

Any authorized agent can drive the same operations through the CLI without any of these harnesses.

## Workflow guides

Packaged workflows for agents ship inside the engine and are never copied into the vault. List them with `lexicon guide --list`; print one with `lexicon guide process_meeting` (also `triage_area` and `weekly_review`). The same texts are the MCP prompts and the `lexicon_guide` tool, so CLI and MCP agents follow the same steps: Fireflies/HiDock/manual meeting processing, per-area triage through submit and pending, and the weekly review over `Synthesis/Direction/` plus `Synthesis/Objectives.md`. Owner approval stays at the CLI boundary: agents never decide it, and can only relay a signed reply from an authenticated owner channel.

```bash
lexicon guide --list
lexicon template --list
```

## Capture a chat

Capture stores an agent conversation as a write-once note under `Sources/Chats/<origin>/`, deduplicated by origin, stable ID, and content hash. Recapturing unchanged content returns the existing path; changed turns create a linked revision for triage.

From Claude Code, pass the session transcript:

```bash
lexicon capture --kind chat --origin claude-code --input "$HOME/.claude/projects/<project>/<session>.jsonl"
```

From Codex, pass the rollout file:

```bash
lexicon capture --kind chat --origin codex --input "${CODEX_HOME:-$HOME/.codex}/sessions/<rollout>.jsonl"
```

From Cursor, export the chat to Markdown where the client supports it and pass the native chat ID when the file does not carry one:

```bash
lexicon capture --kind chat --origin cursor-ide --input chat-export.md --id <chat-uuid>
```

For Cursor CLI runs, save the `--output-format stream-json` stream to a file first, then capture it with `--origin cursor-cli`. Every `--input` also accepts `-` to read the export from stdin, and `--format` overrides the per-origin default when needed.

## Search and read

Search the vault with curated-first ranking:

```bash
lexicon search "pilot decision"
lexicon search "pilot decision" --area acme
lexicon search "exact wording" --scope sources
```

The default scope returns relevant Synthesis first, then Evidence, and uses Sources when curated matches are insufficient. Use `--scope sources` for exact wording and historical lookup, and `--scope synthesis`, `--scope evidence`, or `--scope all` to pin a tier. Read the original file for a citation or quote:

```bash
lexicon read Synthesis/Objectives.md
lexicon read Synthesis/Objectives.md --heading "Active"
```

Rebuild the derived index after external edits or Git pulls, and check its freshness without rebuilding:

```bash
lexicon index
lexicon index --status
```

The QMD configuration and index live per machine under `${XDG_CACHE_HOME:-~/.cache}/lexicon/<vault_id>/qmd/`, outside the vault and out of Git.

## Run a triage pass

Triage turns new sources into evidence and proposed synthesis edits. List what awaits triage, with machine-readable revisions for the plan:

```bash
lexicon triage queue
lexicon --json triage queue
```

Read the queued sources plus the relevant Evidence and Synthesis notes, then submit a plan. A plan names its sources with revisions and lists typed operations with stable IDs. The engine validates paths, provenance, duplicates, and expected revisions before writing anything:

```json
{
  "plan_id": "plan-1",
  "area": "acme",
  "kind": "triage",
  "sources": [
    {
      "path": "Sources/Chats/claude-code/<session>.md",
      "revision": "<revision from the queue>"
    }
  ],
  "operations": [
    {
      "id": "op-ev-1",
      "type": "new_evidence",
      "summary": "note the pilot decision",
      "sources": ["Sources/Chats/claude-code/<session>.md"],
      "target": "Evidence/acme/log.md",
      "expected_revision": null,
      "append": [
        "- 2026-11-20 — decided to pilot the widget — Source: [[<session>]]"
      ]
    },
    {
      "id": "op-syn-1",
      "type": "synthesis_edit",
      "summary": "rewrite the acme synthesis",
      "sources": ["Sources/Chats/claude-code/<session>.md"],
      "target": "Synthesis/acme.md",
      "expected_revision": null,
      "content": "---\narea: acme\nsynthesized: 2026-11-30\n---\n# Acme\n\nDecided to pilot the widget, backed by [[log]].\n"
    }
  ],
  "unresolved": []
}
```

```bash
lexicon triage submit plan.json
```

The submit report tells you which operations applied and which entered the approval queue. Policy decides per change type, from `[triage.approval]` in `.lexicon.toml`:

| Change type | What it does | Fresh-vault policy |
| --- | --- | --- |
| `new_evidence` | Append dated statements to `Evidence/<area>/` | `auto_approve` |
| `evidence_source_repair` | Add only the missing `Source:` link to existing uncited bullets in `Evidence/<area>/` | `require_approval` |
| `synthesis_edit` | Rewrite a `Synthesis/` note | `require_approval` |
| `idea_create` | Add a hypothesis under `Sources/Ideas/<area>/` | `auto_approve` |
| `idea_status` | Change an idea's status | `require_approval` |
| `note_retire` | Delete Markdown notes anywhere in the vault (own-capture exception below) | `require_approval` |
| `direction_edit` | Edit `Synthesis/Direction/<area>.md` | `require_approval` |
| `objectives_edit` | Edit `Synthesis/Objectives.md` | `require_approval` |

Omitted change types default to `require_approval`. Review waiting items with their diffs, then approve or reject each one as the owner:

To cite an existing Evidence bullet that has no source yet, submit an `evidence_source_repair` operation instead of appending a corrected copy (which would leave the uncited original in place). Each entry in `repairs` names the exact uncited bullet line and one supplied source link; the link must resolve uniquely to one of the operation's `sources`. Submission records a pending proposal whose diff adds only ` — Source: <link>` to that line, in place; approval applies exactly that diff, preserving the claim, date, order, and bullet count. A match that is absent, duplicated, already cited, or stale at approval writes nothing, and a repair never auto-applies whatever the policy says. The target is bound at submission to its canonical (symlink-free) path inside `Evidence/<area>/` and rechecked at approval: a path resolving outside that area, or swapped for a symlink after submission even to a file with identical bytes, is rejected without writing.

```json
{
  "id": "op-repair-1",
  "type": "evidence_source_repair",
  "summary": "cite the pilot decision bullet",
  "sources": ["Sources/Chats/claude-code/<session>.md"],
  "target": "Evidence/acme/log.md",
  "expected_revision": "<revision from the queue>",
  "repairs": [
    {
      "match": "- 2026-11-20 — decided to pilot the widget",
      "source_link": "[[<session>]]"
    }
  ]
}
```

```bash
lexicon triage pending
lexicon triage approve op-syn-1
lexicon triage reject op-syn-1 --note "superseded by the new pilot scope"
```

To retire obsolete notes anywhere in the vault, submit a `note_retire` operation. One operation covers one note or a whole batch under a single pending ID, and one owner approval (one reply and one attestation) deletes exactly that reviewed set and rewrites incoming wikilinks to plain titles. The pending item lists every target path and the count. Revisions are bound per note (`expected_revision` for a single note, aligned `expected_revisions` for a batch) and rechecked at approval; one stale or protected member blocks the whole set. `Sources/Transcripts/`, `Sources/Meetings/`, any `leader-goals.md`, `Templates/`, and `Metadata/` can never be retired. The `[triage.approval]` policy never auto-applies a retirement, whatever it says; the only exception is the own-capture rule under `[triage.self_retire]` described after the example.

Agents identify themselves with `--actor` (CLI) or `actor` (MCP), falling back to the `LEXICON_ACTOR` environment variable; explicit values win. `lexicon capture --actor <actor>` stamps `captured_by` on new notes and `lexicon triage submit --actor <actor>` stores `submitted_by` on new records; both are omitted when no actor is supplied. Under `[triage.self_retire]`, a retire auto-applies at submit time only when every target passes all four checks: (a) its canonical path is under `Sources/`; (b) it has a `captured` timestamp and its `captured_by` exactly equals the submitter; (c) no `Synthesis/` or `Evidence/` file resolving-links to it and no decided, applied, or declined record already names it; and (d) it was captured within `window_hours` of submit time. One failing target keeps the whole set pending, and the record and submit result name the first failure as `self_retire_ineligible: <path>: <check>`. The recap marks an auto-applied retire `(own capture, auto)`. Configure the rule in `.lexicon.toml` (defaults shown; a marker without the table gets these defaults):

```toml
[triage.self_retire]
enabled = true
window_hours = 24
```

An agent withdraws its own record — no owner attestation, no knowledge file changes — with `lexicon triage withdraw <id> [--actor <actor>] [--note <note>]`, or the `lexicon_triage_withdraw` MCP tool. Withdrawal covers the caller's `pending`, `waiting`, `invalid`, or `stale` records and legacy `invalid`/`stale` records with no `submitted_by`; it cancels waiting/pending dependents transitively. Anything else exits 1 with `not_withdrawable`:

```json
{
  "plan_id": "plan-retire-1",
  "area": "acme",
  "kind": "triage",
  "sources": [{"path": "Synthesis/acme.md", "revision": "sha256:<current>"}],
  "operations": [
    {
      "id": "op-retire-one",
      "type": "note_retire",
      "summary": "retire the obsolete archive note",
      "sources": ["Synthesis/acme.md"],
      "target": "Archive/old-note.md",
      "expected_revision": "sha256:<current>"
    },
    {
      "id": "op-retire-batch",
      "type": "note_retire",
      "summary": "retire distilled chat captures",
      "sources": ["Synthesis/acme.md"],
      "targets": ["Sources/Chats/openai/capture-1.md", "Sources/Chats/openai/capture-2.md"],
      "expected_revisions": ["sha256:<current>", "sha256:<current>"]
    }
  ],
  "unresolved": []
}
```

Only one pending proposal per file stays actionable. When a new validated triage proposal enters the queue for a target, every older pending triage proposal for the same target is marked `superseded` by the new record (kept on disk with its successor ID, and listed under the submit's `superseded` results). Targets group by their vault-resolved path, so a proposal recorded against an in-vault symlink alias counts as targeting the real file; each record keeps its original target string. Superseded IDs cannot be approved or rejected. Waiting, decided, and review proposals are never superseded. To reconcile duplicates left by older runs, preview the cleanup and then apply it; a repeat run proposes zero changes:

```bash
lexicon triage dedupe
lexicon triage dedupe --apply
```

A duplicate whose target differs from the applied replacement's target is invisible to that per-file rule. When the owner has already authorized the replacement, retire the duplicate explicitly against the applied record; the replacement must be related to the duplicate — same canonical target, or same kind and area built from a shared source or plan — and a missing, unapplied, or unrelated replacement changes nothing. Repeating the same supersession is a no-op:

```bash
lexicon triage supersede <duplicate-id> --by <applied-id> --note "<reason>"
```

Approval revalidates the proposed revision before writing; a stale proposal returns to the agent for revision and fresh approval. In your harness permissions, deny agents' unattested `lexicon triage approve|reject|supersede` calls (`lexicon setup --fix-deny` or `lexicon doctor --fix` installs those rules). An approval quote can be verified directly against the channel-written record:

```bash
lexicon triage approve <id> --owner-quote "<verbatim>" \
  --source 'claude-transcript:<path>#<message-uuid>'
lexicon triage approve <id> --owner-quote "<verbatim>" \
  --source 'huddo:<room>/<message-id>'
```

Install the channel trust configuration at `/etc/lexicon/source-evidence.json` as a root-owned regular file that is not writable by group or others:

```json
{
  "version": 1,
  "claude_transcript_root": "/harness/claude/projects",
  "huddo_api_url": "https://huddo.example/api",
  "huddo_api_token": "<authenticated API token>"
}
```

Only configure the source types this host uses. Claude transcript paths resolve inside the configured absolute harness transcript root. Lexicon selects the exact JSONL entry by its `uuid` and accepts only actual user-role text, plus one mid-turn form: when the owner writes while the leader is mid-turn, Claude Code stores the message as an `attachment` entry holding a human `queued_command` prompt, and Lexicon accepts that entry by the attachment entry's `uuid`. Assistant content, tool calls, and tool results do not count. Huddo verification fetches `GET <huddo_api_url>/rooms/<room>/messages/<message-id>` with the configured bearer token. The pinned URL must use HTTPS without embedded credentials, a query, or a fragment, and redirects to another origin are rejected. Process environment variables, including `HOME`, `CLAUDE_CONFIG_DIR`, `LEXICON_CLAUDE_TRANSCRIPT_ROOT`, `LEXICON_HUDDO_API_URL`, and `LEXICON_HUDDO_API_TOKEN`, cannot redirect either trust source. The response contract is `{"id": ..., "room": ..., "sender_id": ..., "text": ...}`. Configure the server-authenticated owner ID in the vault marker:

```toml
[triage]
owner_id = "<Huddo owner ID>"
```

For harness callers, place evidence flags before the denied verb: `lexicon triage --owner-quote "<verbatim>" --source '<reference>' approve <id>`. Plain commands remain denied. Lexicon records the exact source reference and quote in the pending record, approval log, and Git commit message.

The existing signed bridge is still available as a stronger optional mode. An authenticated `leader-chat` or `huddo` bridge passes a short-lived, one-time statement in `LEXICON_OWNER_ATTESTATION`; Lexicon verifies it against `/etc/lexicon/owner-attestation-keys.json` before accepting `--owner-quote` and `--channel`. Harness callers use `lexicon triage --owner-quote "<verbatim>" --channel <channel> approve <id>` (or `reject`). For `supersede`, the signed payload must additionally carry `replacement_id` equal to the `--by` argument; evidence issued for a different replacement, or carrying no replacement binding, is rejected and changes nothing. A quote without valid evidence is rejected. The agent records each pass in `Metadata/recap/<area>/YYYY-MM.md` with source links, applied changes, pending IDs, and the complete approval audit when present.

The keyring is JSON with `version: 1` and a `keys` list. Each key has a unique `key_id`, its channel (`leader-chat` or `huddo`), the verified `approver` identity, and an OpenSSH `public_key`. Install `/etc/lexicon` and the keyring as administrator-owned paths outside agent write permissions; the keyring must not be group/world writable. Neither `HOME` nor `PATH` can redirect the trust store or signature verifier. The bridge signs the canonical JSON payload using the SSH signature namespace `lexicon-owner-attestation-v1`; private signing keys never enter the agent environment. Consumed evidence IDs are stored with the decision so replay is rejected. The approval log and Git commit message retain the verified approver, channel, owner timestamp, and verbatim quote.

Lint a note or the whole vault after a pass:

```bash
lexicon lint Synthesis/acme.md
lexicon lint
```

## Obsidian (optional viewer)

Obsidian works as an optional viewer and editor for the vault. Lexicon owns Git operations, so turn off the Obsidian Git plugin's automatic commit, push, and pull — `lexicon setup --fix-obsidian-git` does that for you with a backup — or remove the plugin. Keep Obsidian Sync and other folder sync services off for the vault. Vault `.gitignore` entries from `lexicon init` already ignore per-device `.obsidian/` state such as `workspace.json` while shared Obsidian configuration stays tracked.

## Optional plugins

The base setup needs only the engine, the vault, and QMD. Three optional ingestion plugins feed transcripts through the same capture contract. All ship inside `lexicon-kb`, so enabling one only prepares its credentials (or, for audio, installs its processor):

```bash
lexicon setup --with fireflies
lexicon setup --with hidock
lexicon setup --with audio
```

Credentials live in `~/.config/lexicon/plugins/*.env`, never in the vault (the environment wins when both are set):

- [Fireflies](plugins/fireflies.md), a vendor transcript importer:

```bash
lexicon fireflies fetch-date 2026-03-10 --account personal
lexicon fetch fireflies --account kite --since 2026-03-01
```

- [HiDock](plugins/hidock.md), which exports on a device-connected host and captures anywhere, including a headless VPS:

```bash
lexicon hidock run
```

- [Audio transcription](plugins/audio.md), which turns a phone video or recording into a Manual transcript on a Mac or a headless box:

```bash
lexicon audio transcribe call.mp4 --title "Call with Acme" --area acme
```

See the plugin pages for accounts, options, and the two-host HiDock flow.

## Search backend

The default search mode is BM25 keyword retrieval over per-tier QMD collections, with curated-first ranking owned by the engine. Hybrid search and embeddings are opt-in and remain untested; set `[search] mode = "hybrid"` in `.lexicon.toml` only if you accept that.

## Appendix: manual install

If you cannot pipe the installer to `sh`, do by hand what the fallback one-liner automates. Install the [Requirements](#requirements) above, installing uv from a package manager where piping to `sh` is blocked:

```bash
brew install uv   # macOS
pipx install uv   # Linux with pipx (or `pip install --user uv`)
```

Then install the pinned QMD search backend:

```bash
npm install -g @tobilu/qmd@2.9.0
```

Then install the engine as an isolated tool. The `lexicon-kb` package is published on PyPI from 0.1.0; before that release lands, use the git form below (the one-liner works pre-release through the install.sh git fallback):

```bash
uv tool install lexicon-kb
```

or:

```bash
uv tool install "lexicon-kb @ git+https://github.com/not-so-fat/lexicon.git"
```

Verify the install:

```bash
lexicon --help
```

Clone your vault, or create one as in [New vault](#new-vault), then build the first search index and install the periodic sync timer:

```bash
lexicon index
lexicon sync install-timer
```

Preview the timer files without writing them with `lexicon sync install-timer --dry-run`. After installing or moving `qmd` or `node`, re-run `lexicon sync install-timer` to refresh the recorded PATH. Check the vault identity and approval policy with `lexicon info`, and confirm the machine is healthy with `lexicon doctor`.
