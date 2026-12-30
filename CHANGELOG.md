# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- A new pending triage proposal supersedes older pending triage proposals
  for the same file, so exactly one proposal per file stays actionable;
  superseded records are retained with `superseded_by` and cannot be
  approved or rejected. Targets group by their vault-resolved path, so
  in-vault symlink aliases count as the file they point to while records
  keep their original target. `lexicon triage dedupe` (dry run by default,
  `--apply` to write) reconciles duplicates left by older runs and is
  idempotent (NOT-1128).

- Scheduled `lexicon fetch fireflies --account <account>` (no `--since` or
  `--day`) scans from a per-account checkpoint kept under
  `${XDG_STATE_HOME:-~/.local/state}/lexicon/<vault_id>/fireflies/`, with a
  48-hour overlap, instead of the previous UTC midnight. The checkpoint
  advances only after listing and capture of the whole scan succeed, so
  missed timer days, credential outages, and restarts leave no gap. First
  enablement and credential recovery backfill 60 days (`--backfill-days`,
  `FIREFLIES_BACKFILL_DAYS`), or from an older checkpoint if that reaches
  further back. `lexicon fireflies status --account <account>` (and
  `--json`) reports the checkpoint and the last account-specific outcome
  for the Agent Box bridge and watch (NOT-798).
- A Fireflies capture that returns a longer, changed body for an existing
  ID updates the note as the next revision. It uses the Pacific
  meeting-date name, moves a UTC-dated copy and repairs links to it, and
  keeps extra frontmatter. Repeating the same input is a no-op (NOT-798).
- Fireflies fetch flags materially sparse transcripts (sentence timestamps
  covering under 1% of the reported meeting length) instead of capturing
  them silently: stderr warns with the transcript ID and the Pacific start
  time, and the note frontmatter gets `incomplete: true` for delivery
  watchers. A later fetch with more content updates the incomplete note in
  place as the next revision without a duplicate file.

- `lexicon ideas migrate-dates` previews (read-only) and, with `--apply`,
  repairs idea filenames under every `Sources/Ideas/` area that carry
  the UTC capture day or a doubled date prefix: each note gets one
  prefix in the vault timezone from its `captured:`/`created:`
  metadata, vault-wide links are rewritten with aliases and heading or
  block targets intact, and collisions (including chained renames and
  targets of ambiguous links) and ambiguous or uncertain dates are
  reported for review instead of changed. A single UTC-day prefix is
  renamed only after `--confirm-date`. `--apply` writes files under the
  vault lock and leaves commit and push to the normal vault sync
  (NOT-793).
- `lexicon fetch fireflies --account <kite|personal> [--since DATE |
  --day DATE]` fetches on demand on a Mac or the VPS through the same
  window fetch, ID dedupe, and capture as `lexicon fireflies fetch-date`.
  Each account needs only its raw `FIREFLIES_API_KEY_<account>`; the
  default window is the previous UTC day through now (NOT-746).
- `lexicon fireflies migrate` previews (read-only) and, with `--apply`,
  migrates historical Fireflies paths through the engine: it renames
  bare-ID files, flattens slash-created directories, consolidates copies
  per account and ID without losing distinct content or unique
  frontmatter (engine and legacy Mac `fireflies_id`/`date: YYYY/MM/DD`
  schemas), and repairs wikilinks and embeds. Conflicts, including
  ambiguous bare links that would block a move, are reported before
  `--apply` runs; apply writes replacements and links before deleting
  any source and rolls back on a write failure (NOT-746).

### Changed

- Fireflies transcripts are stored as
  `Sources/Transcripts/Fireflies/<account>/YYYY-MM-DD_<Title>_<FirefliesID>.md`
  (Mac convention: words joined by `_`, unsafe characters as `-`,
  byte-bounded, no directories from `/`) and dedupe by
  Fireflies ID within the account, including legacy names, so repeats
  and recaptures never add a second file or `.r<n>` revision. Fireflies
  listings keep distinct IDs in the same 15-minute window instead of
  collapsing by title, and `EMAIL_<account>` is no longer required
  (NOT-746). Fireflies records without an account go to the default
  `personal` account folder instead of the Fireflies root; `fireflies
  migrate --account` accepts only account slugs and direct, non-symlink
  account folders; and consolidation keeps bodies that differ only in
  whitespace (for example a Markdown hard line break).

- Transcribe audio and video into `Sources/Transcripts/Manual/` with
  `lexicon audio transcribe FILE --title TITLE --area AREA
  [--language CODE]`: the vault is resolved and inputs validated before
  any remote work, `audio-transcribe FILE --id-only` runs first, repeats
  return the existing note with no second upload, and new audio is
  requested as JSON, validated (record shape plus identity match), and
  captured with transcript kind and manual origin. Capture gains opt-in
  `dedupe="stable_id"` at the serialized write boundary so renamed
  media, changed metadata, and concurrent writes store one note; the
  default content-hash revision semantics are unchanged (NOT-742).
- Install the transcription processor with repeatable
  `lexicon setup --with audio` (uv Git subdirectory spec at the NOT-741
  pin; `--dry-run` writes nothing), and check ffmpeg, the processor,
  and the key with the new `lexicon doctor` audio checks, which run
  only `audio-transcribe --check-key` without exposing credentials or
  calling the provider and never fail core doctor (NOT-742).
- Keep `lexicon hidock run` working with legacy
  (`scripts/pipeline.py`), restructured
  (`src/hinotes_organizer/pipeline.py`), and installed console-script
  organizer entries; `export` and `capture-dir` are unchanged (NOT-742).

### Fixed

- Meeting, idea, and clipping captures without `--date` use the capture
  day in the vault timezone instead of the UTC day, and a title that
  starts with a date no longer repeats it in the filename (NOT-793).

## [0.6.0] - 2026-12-30

Triage applies every decision and keeps an audit trail without refusals.

### Changed

- Triage decisions (`approve`, `reject`, `retire`, `withdraw`, `supersede`)
  apply for every actor. Authority, evidence, and version gates are removed;
  `--owner-quote`, `--source`, and `--note` are optional audit metadata. Only
  an unknown record ID is a decision error. Approvals rebase onto current
  content and preserve intervening edits, and every decision commit can be
  undone with `git revert` (NOT-1750).
- Stance notes route to the decision lint schema (#73).

### Added

- `lexicon triage history` lists each applied decision: time, actor, action,
  record ID, supplied quote, source, note, and the vault commit (NOT-1750).
- `evidence_source_repair` triage operations cite existing uncited
  Evidence bullets in place: each repair names the exact bullet line and
  one source link resolving to a declared operation source, submission
  shows the one-line diff as a pending proposal, and owner approval
  appends only the missing `Source:` suffix (claim, date, order, and
  bullet count preserved). Ambiguous, already-cited, or stale matches
  are rejected without writing, and repairs never auto-apply (NOT-1744).
  The reviewed canonical (symlink-free) Evidence path inside
  `Evidence/<area>/` is bound to the pending record and rechecked at
  approval, so a symlink resolving outside that area — or swapped in
  after submission, even to identical bytes — writes nothing.

## [0.5.2] - 2026-12-29

Lint accepts dated event sections in area history.md, so installed Lexicon recognizes area history

- c59bdbc Lint dated area history events separately from synthesis summaries (#71)

## [0.5.1] - 2026-12-26

Add `lexicon lock` so tools outside the engine (agent-box's morning brief) can run a command under the vault write lock instead of copying its lock file path

- e63df69 Add `lexicon lock`: run a command under the vault write lock (#69)
- 26cadd3 NOT-1190: Audit lexicon CI time and coverage (#67)

## [0.5.0] - 2026-12-17

Agents retire their own fresh, unreviewed notes without an owner approval, and lexicon triage withdraw cleans up stale pending records (NOT-1169)

- 167a7c4 NOT-1169: Auto-apply note_retire when an agent retires its own fresh, unreviewed capture (#65)

## [0.4.4] - 2026-12-17

Retire Markdown notes anywhere in the vault with one owner approval per batch (NOT-1153)

- 567169f NOT-1153: Retire Markdown notes anywhere in the vault with one owner approval per batch (#63)

## [0.4.3] - 2026-12-17

Approving an idea's retirement now deletes the idea note and rewrites incoming wikilinks (NOT-1148)

- acae006 NOT-1148: Delete the idea note and rewrite incoming wikilinks when its owner approves retirement (#61)
- 1c065d7 Bind explicit triage supersession to a verified applied replacement (#60)

## [0.4.2] - 2026-12-16

One plain owner approval now covers every proposal ID in a saved ask (NOT-1127), and newer triage proposals supersede older pending duplicates for the same file (NOT-1128)

- 16b51d7 Allow one verified owner reply to approve distinct Lexicon proposals in a saved ask (#57)
- af67bce NOT-1128: Supersede older pending Lexicon triage proposals for the same file and clear existing duplicates (#58)
- 2bed540 NOT-1121: Accept a mid-turn owner message (Claude queued_command) as a verified triage --source (#56)

## [0.4.1] - 2026-12-11

Approve Lexicon triage by verifying the owner quote against the owner's chat message (--source: Claude transcript or Huddo), no root keyring needed (NOT-851)

- 41819cd NOT-851: Verify Lexicon triage approval against the owner’s chat message (#54)

## [0.4.0] - 2026-12-11

Owner approves Lexicon triage by replying with a quote (--owner-quote, NOT-842) and the scheduled Fireflies fetch advances past zero-sentence transcripts (NOT-828)

- caa041f Owner approves Lexicon triage by replying to the leader; no CLI typing (#52)
- c5023be lexicon: Advance scheduled Fireflies fetch past zero-sentence transcripts (#51)

## [0.3.5] - 2026-12-10

Flag sparse Fireflies transcripts and add per-account Fireflies checkpoint, backfill, and in-place revisions

- f2ff252 NOT-798: Fireflies fetch: per-account checkpoint, backfill, and in-place revisions (#49)
- 4c9ab34 NOT-796: Flag sparse Fireflies transcripts with incomplete: true (#48)

## [0.3.4] - 2026-12-09

Fix idea filenames using UTC dates and duplicate date prefixes

- 389dc56 NOT-793: Fix Lexicon idea filenames with UTC and duplicate date prefixes (#46)

## [0.3.3] - 2026-12-05

Preserve Fireflies titles, retry throttling, and archive older meetings

- 9c1e744 NOT-774: Archive meetings and repair slash-split paths (#44)
- 55840d6 NOT-760: Preserve Fireflies titles and retry GraphQL throttling (#43)

## [0.3.2] - 2026-12-03

Use the vault timezone for Fireflies transcript dates and day fetches, and re-date existing transcripts idempotently

- b05b730 2026-12-03-transcript-naming: use the vault timezone for Fireflies transcripts (#41)

## [0.3.1] - 2026-12-03

Canonical Fireflies transcript capture, on-demand fetch, and vault migration

- 940c4a4 NOT-746: Lexicon: canonicalize Fireflies transcript names, fetch and migrate (#39)
- 185327f 2026-12-03-gha-budget: CI baseline for lexicon (#38)

## [0.3.0] - 2026-12-02

Add audio transcription, optional audio setup, and ffmpeg, processor, and key checks

- 3b3fdef NOT-742: Lexicon: transcribe audio and video into the Manual vault (#36)

## [0.2.0] - 2026-12-02

Make setup uv-first, install triage deny rules, add meeting, idea, and clipping capture, and ship workflow guides and MCP client registration.

### Added

- Capture meetings, ideas, and clippings through `lexicon capture
  --kind meeting|idea|clipping` and `lexicon_capture`: plain-text input
  by file or stdin/inline text with required `--title` and a `--area`
  registered in `Metadata/area_registry.md` (created by `lexicon init`),
  optional `--origin`, clipping `--source`/`--url`, and `--date`
  override. Notes fill the matching packaged template into
  `Sources/Meetings/<area>/`, `Sources/Ideas/<area>/`, and
  `Sources/Clippings/`, deduplicate by content hash under the vault
  write lock, and commit/sync like other captures. See
  `docs/CAPTURE.md` for the exact CLI and MCP inputs (#32).
- Packaged workflow guides (`process_meeting`, `triage_area`,
  `weekly_review`) served by the engine through `lexicon guide`,
  the `lexicon_guide` MCP tool, and MCP prompts (`prompts/list` /
  `prompts/get`); included in the wheel and never copied into the
  vault. The guides synthesize the Fireflies/HiDock/manual meeting
  flow, per-area triage via submit/pending, and the weekly review
  over `Synthesis/Direction/` plus `Synthesis/Objectives.md`, with
  owner-only approval boundaries.
- Register the local MCP server from setup with
  `lexicon setup --agent claude|codex|cursor` (repeatable): Claude
  Code user scope via `claude mcp add`, Codex
  `[mcp_servers.lexicon]` in `~/.codex/config.toml`, and Cursor
  `~/.cursor/mcp.json`, each bound to the selected vault via
  `--root` argv. Existing servers/configuration are preserved,
  backups precede changes, repeats are no-ops, and nothing is
  written into the vault. Without `--agent`, setup registers
  nothing (#34).

### Changed

- Lead `docs/SETUP.md` with `uv tool install lexicon-kb` and
  `lexicon setup`, with `install.sh` available as a fallback (#31).
- Install owner-only triage deny rules for Claude Code and Codex with
  `lexicon setup --fix-deny` or repair them with `lexicon doctor --fix`
  (#33).

## [0.1.0] - 2026-12-01

First packaged release of the Lexicon engine: the `lexicon-kb` distribution on
PyPI (console script `lexicon`, import package `lexicon`), with single-sourced
version `0.1.0`, `lexicon --version`, and a tag-triggered release pipeline.

### Added

- Capture agent chats into write-once `Sources/Chats/` notes: Claude Code
  transcripts, Codex rollouts, and Cursor exports or CLI streams, plus
  transcript records filed under `Sources/Transcripts/` by origin
  (`Fireflies/<account>`, `HiDock`, `Manual`), all deduplicated by origin,
  stable ID, and content hash.
- Search with curated-first ranking over per-tier QMD BM25 collections
  (`lexicon search`, `lexicon index`), with the QMD configuration and index
  kept per machine outside the vault.
- Triage queue and plan submission with per-change-type approval policy
  (`lexicon triage queue|submit`), owner-only approval (`pending`, `approve`,
  `reject`), monthly recaps, and idea lifecycle support.
- Sync through private Git (`lexicon sync`: commit, pull with rebase, push),
  serialized engine writes, and systemd/launchd timer installers that record
  the install-time PATH.
- MCP server (`lexicon mcp`): a thin stdio layer over engine operations with
  search, read, capture, lint, sync, index, and triage tools; approval stays
  on the owner-only CLI.
- Vault lint (`lexicon lint`) with provenance and link checks, append-only
  evidence-log handling, and warnings for engine artefacts inside a vault.
- Packaged note templates (`lexicon template`, seven kinds) served by the
  engine and never copied into the vault.
- Fireflies and HiDock ingestion plugins ship inside `lexicon-kb` as
  `lexicon fireflies fetch-date|fetch` and
  `lexicon hidock export|capture-dir|run` (stdlib only; the Fireflies
  client now uses `urllib.request` instead of `requests`), with
  `lexicon setup --with fireflies|hidock` preparing the credential
  template and organizer report. Plugin docs moved from `plugins/` to
  `docs/plugins/`.

### Changed

- Rewrote the user docs around the one-liner as the primary install path:
  `docs/SETUP.md` leads with `install.sh` → `lexicon setup`, upgrading is
  re-running the one-liner, health is `lexicon doctor`, and the old manual
  steps survive only as an appendix; `docs/UPDATING.md` and `README.md`
  updated to match.
