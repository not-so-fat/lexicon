# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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
  `docs/CAPTURE.md` for the exact CLI and MCP inputs.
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
  nothing.

## [0.2.0] - 2026-12-02

Make setup uv-first, install triage deny rules, add meeting, idea, and clipping capture, and ship workflow guides and MCP client registration.

- 9be134d NOT-732: Lexicon: package workflow guides and register MCP clients from setup (#34)
- e5f100c NOT-731: Lexicon: install owner-only triage deny rules from setup and doctor (#33)
- f9f390c NOT-730: Lexicon: capture meetings, ideas, and clippings through CLI and MCP (#32)
- fbd472c NOT-729: Lexicon: lead SETUP.md with uv installation (#31)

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
