# Lexicon Fireflies plugin (optional)

Fetches Fireflies transcripts and feeds them to the engine as transcript
capture records. The base engine installs and runs without this plugin;
no separate install step is needed — the plugin ships inside `lexicon-kb`
as the `lexicon fireflies` subcommand, stdlib only.

## Setup

Prepare the credential template once:

```bash
lexicon setup --with fireflies
```

This creates `${XDG_CONFIG_HOME:-~/.config}/lexicon/plugins/` (0700) and,
if missing, a commented `fireflies.env` template (0600) with
`FIREFLIES_API_KEY_personal=` / `AREA_personal=` placeholders. An
existing file is never overwritten. Fill in the values, or export them
in the environment instead (environment wins when both are set).

## Credentials

One raw Fireflies API key per account, from the environment or from
`${XDG_CONFIG_HOME:-~/.config}/lexicon/plugins/fireflies.env`:

```bash
FIREFLIES_API_KEY_kite=...        # raw key; sent as "Authorization: Bearer <key>"
FIREFLIES_API_KEY_personal=...
AREA_personal=personal            # optional default area hint
```

On the VPS, inject `FIREFLIES_API_KEY_kite` or `FIREFLIES_API_KEY_personal`
into the job environment; the same key serves `--day`, `--since`, and
the default window. Paste the key itself — a leading `Bearer ` is
tolerated and dropped. No organizer email is needed: `EMAIL_<account>`
is neither required nor read. Add more accounts with another suffix
(e.g. `_acme` with `AREA_acme=...`). `PROJECT_<account>` still works as a
fallback for `AREA_<account>`. Credentials are never read from the vault
and never written anywhere.

## Usage

On-demand fetch (Mac or VPS):

```bash
lexicon fetch fireflies --account kite
lexicon fetch fireflies --account personal --day 2026-03-10
lexicon fetch fireflies --account kite --since 2026-03-01
```

Fetch window (UTC, `--since` and `--day` are mutually exclusive):

- default — the previous UTC day from 00:00 through now;
- `--day DATE` — that UTC day, 00:00 to 23:59:59.999;
- `--since DATE` — DATE 00:00 through now.

The scheduled per-date fetch and single-transcript fetch stay available:

```bash
lexicon fireflies fetch-date 2026-03-10 --account personal
lexicon fireflies fetch 01J123456789ABCDEFGHJKMNP --account personal
```

`lexicon fetch fireflies` and `lexicon fireflies fetch-date` run the same
code path (list the window, dedupe, fetch details, capture), so the same
meeting always lands at the same file whichever entry point ran first.

Options:

- `--emit-only` — print records as JSON Lines instead of capturing.
- The vault for capture comes from the global `--root` (for example
  `lexicon --root "$HOME/vault" fetch fireflies --account kite`), otherwise
  the engine resolves `LEXICON_ROOT` or walks up from the working
  directory.

Fetch rules:

- Listings dedupe by Fireflies ID only. Distinct IDs always survive, even
  with the same title inside the same 15-minute window.
- Meetings under 5 minutes are skipped.

Each transcript becomes one record
`{kind: "transcript", origin: "fireflies", stable_id, timestamp, title,
area?, account, body}`, captured through the engine like
`lexicon capture --kind transcript --origin fireflies --format record`.

## File names

Every Fireflies capture is stored at exactly one path per account and
Fireflies ID:

```text
Sources/Transcripts/Fireflies/<account>/YYYY-MM-DD_<Title>_<FirefliesID>.md
```

- `YYYY-MM-DD` is the meeting date (UTC, from the record `timestamp`).
- `<Title>` is the meeting title with `/`, `\`, `:`, `*`, `?`, `"`, `<`,
  `>`, `|`, the Obsidian link delimiters `#`, `[`, `]`, `^`, and control
  characters replaced by `-`; whitespace collapses to one space and runs of
  `-` to one. Slashes never create directories. The filename is capped at
  200 UTF-8 bytes by shortening only the title, never the date or ID.
- The original title stays in the `title:` frontmatter.

Capture dedupes by Fireflies ID within the account folder, under the
vault write lock: if any note already holds the ID — frontmatter
`stable_id`, or a bare `<id>.md`, `<id>.r<n>.md`, legacy
`YYYY-MM-DD_<title>_<id>.md`, or slash-nested name — capture returns that
path and writes nothing, even when the title or body changed. Distinct IDs
on the same day with the same title get separate files.

## Migrating historical names

Older vaults hold bare-ID files, `.r<n>` revision copies, Mac-era copies,
and directories created by `/` in titles. The engine migration repairs
them. Preview is the default and writes nothing:

```bash
lexicon fireflies migrate
lexicon fireflies migrate --account personal
```

Apply through the engine (one write session: commit, sync, index):

```bash
lexicon fireflies migrate --apply
```

What it does, per account folder:

- renames bare-ID files (`<id>.md`, `<id>.r<n>.md`) to the canonical name
  from their frontmatter `created`/`date` and `title`;
- flattens slash-created nested paths to the canonical name;
- consolidates every copy of one Fireflies ID into one file: the newest
  revision is kept, byte-identical bodies are dropped, and each distinct
  body is appended under `## Merged copy: <old path>` so no content is
  lost; a `previous:` link to a merged copy is removed;
- rewrites wikilinks and embeds to moved files (by bare name, partial or
  full vault path, with or without `.md`), keeping `#heading`,
  `#^block`, `|alias`, table-escaped `\|`, and the `!` embed marker.

A healthy top-level `YYYY-MM-DD_<title>_<id>.md` that is the only copy of
its ID is left as it is, so stable references are not churned. Top-level
notes with no Fireflies ID are ignored.

Conflicts are reported before anything is written: no derivable date or
title, a nested note without an ID, a frontmatter ID that disagrees with
the filename, or a target path held by another note. `--apply` refuses
while conflicts exist (`migration_conflicts`); fix them, or pass
`--apply --skip-conflicts` to migrate everything else and leave them in
place. A bare `[[name]]` link that more than one vault note could answer
is reported as ambiguous and left unchanged. Repeating the preview after
an apply prints `Nothing to migrate.`

Sample preview on a synthetic vault:

```text
Fireflies name migration (preview; no changes written)
accounts: kite
  rename   Sources/Transcripts/Fireflies/kite/01JBARE.md -> Sources/Transcripts/Fireflies/kite/2026-03-10_Weekly Sync_01JBARE.md
  merge    Sources/Transcripts/Fireflies/kite/01JDUP.md, Sources/Transcripts/Fireflies/kite/01JDUP.r2.md -> Sources/Transcripts/Fireflies/kite/2026-03-11_Design Review_01JDUP.md (distinct content kept from: Sources/Transcripts/Fireflies/kite/01JDUP.md)
  flatten  Sources/Transcripts/Fireflies/kite/2026-03-12_Kite/Acme sync_01JNEST.md -> Sources/Transcripts/Fireflies/kite/2026-03-12_Kite-Acme sync_01JNEST.md
  links    Synthesis/ref.md (2 link(s))
summary: renamed=1 flattened=1 merged_groups=1 duplicates_removed=1 distinct_merged=1 link_files=1 links=2 conflicts=0 ambiguous_links=0
Rerun with --apply to write these changes through the engine.
```

`--apply` prints the same plan headed `(applied through the engine)` and a
final `sync: <status> commit=<sha>` line; `--json` returns the same plan
(without file contents) plus the `sync` result.
