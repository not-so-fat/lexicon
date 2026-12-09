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

Fetch window (`--since` and `--day` are mutually exclusive):

- default — the previous UTC day from 00:00 through now;
- `--day DATE` — midnight through the end of that day in the vault timezone, including daylight saving transitions;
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

- `YYYY-MM-DD` is the meeting start date in Pacific time (America/Los_Angeles). A Fireflies record requires a
  meeting `timestamp`. Capture rejects account paths redirected by symlinks.
- `<Title>` keeps the Fireflies title's spaces and punctuation. Each `/`
  becomes `-`, so `Kite / Acme sync` gives
  `2026-11-26_Kite - Acme sync_<ID>.md`. If the filesystem cannot store
  the literal name, capture reports a filename error and migration reports a conflict.
- The original title stays in the `title:` frontmatter.
- `<account>` is `--account`, else the record's `account` field, else
  the default `personal`; nothing is written directly under
  `Sources/Transcripts/Fireflies/`.

Capture dedupes by Fireflies ID within the account folder, under the
vault write lock: if any note already holds the ID — frontmatter
`stable_id`, or a bare `<id>.md`, `<id>.r<n>.md`, legacy
`YYYY-MM-DD_<title>_<id>.md`, or slash-nested name — capture returns that
path and writes nothing, even when the title or body changed. Distinct IDs
on the same day with the same title get separate files.
The one exception is a note marked `incomplete: true` (see
[Sparse transcripts](#sparse-transcripts)): a later capture with different
content rewrites that note in place at its existing path with the next
`revision`, so no duplicate file appears.

## Sparse transcripts

Fireflies sometimes returns a long meeting with almost no sentences (for
example a 123-minute meeting holding one 5.5-second sentence) and no usable
processing status. Fetch captures such a transcript but flags it instead
of storing it silently.

Rule: coverage = seconds covered by the union of sentence
`start_time`–`end_time` intervals ÷ (reported `duration` minutes × 60).
Fireflies reports `duration` in minutes and sentence times in seconds; the
detail `duration` is used, falling back to the listing row. A transcript
that passed the 5-minute listing filter is **sparse** when coverage is
below **1%** (under 3 s of a 5-minute call, under 73.8 s of a 123-minute
one). Ordinary speech covers well over half of a recording, so 1% trips
only when transcription stopped or never finished. When the duration or
every sentence timestamp is missing, coverage cannot be judged and the
transcript is not flagged.

For a sparse transcript:

- stderr prints one line per Fireflies ID, with the meeting start in
  Pacific time:

  ```text
  warning: Fireflies transcript 01M9CM6X5ZRCB64H0VNVXWDT6X looks incomplete: 1 sentence(s) cover 5.5s of 123 min (0.07% < 1%); meeting 'Nathan - Chi - Yijing' started 2026-12-08 21:25 PST; ...
  ```

- the `--emit-only` record carries `"incomplete": true`;
- the capture output adds an `incomplete: true` line;
- the note frontmatter carries the unquoted YAML boolean
  `incomplete: true`. The file name is unchanged.

Every later fetch of the ID repeats the warning while the note stays
incomplete. When a later fetch returns different content, the note is
rewritten in place (`updated <path>`, `revision: <n+1>`); `incomplete` is
removed once the new content is no longer sparse. Complete notes are never
rewritten.

**Delivery contract for consumers (Agent Box delivery watch):** a Fireflies
note whose frontmatter has `incomplete: true` is not delivered, even though
its `stable_id` matches. Treat delivery as complete only when the note for
the ID exists and has no `incomplete` key. Lexicon's own frontmatter parser
reads the value as the string `"true"`; YAML parsers read the boolean
`true`. Accept either.

Set the vault timezone with a top-level IANA timezone name in `.lexicon.toml`:

```toml
timezone = "America/Los_Angeles"
```

Vaults without the setting use UTC. This setting controls the `--day` fetch window. Fireflies capture stores the Pacific date in
`created` and preserves the complete meeting start timestamp in `started_at`.
Upgrade Lexicon on all clients before adding the setting to a synced vault.

GraphQL `too_many_requests` responses are retried after 5, 10, 20, and 40
seconds. If Fireflies keeps throttling, the command exits with
`fireflies_rate_limited` so the scheduler can surface the failed run.

## Migrating historical names

Older vaults hold bare-ID files, `.r<n>` revision copies, Mac-era copies,
and directories created by `/` in titles. The engine migration repairs
them. Preview is the default and writes nothing:

```bash
lexicon fireflies migrate
lexicon fireflies migrate --account personal
lexicon fireflies migrate --lookup-dates
```

`--account` must be an account slug (`[a-z0-9][a-z0-9._-]*`, as used by
capture); values such as `../Manual` are rejected with `invalid_account`
before anything is read.

The migration corrects legacy title spellings from frontmatter and dates from the
stored meeting start. For older notes with date-only metadata, pass `--lookup-dates` with the
Fireflies API key for each selected account. The preview reports how many source
files would be re-dated and how many lack an available meeting start. Files with
no start time retain their existing date during the name migration.

Only direct, non-symlink subdirectories of
`Sources/Transcripts/Fireflies/` are migrated, so HiDock, Manual and other
transcript folders are never touched.

Apply through the engine (one write session: commit, sync, index):

```bash
lexicon fireflies migrate --lookup-dates --apply
```

What it does, per account folder:

- renames bare-ID files (`<id>.md`, `<id>.r<n>.md`) to the canonical name
  from their frontmatter `date`/`created` and `title` (engine
  `YYYY-MM-DD` and legacy Mac `date: YYYY/MM/DD` both work; the ID comes
  from `stable_id` or the legacy `fireflies_id`);
- flattens slash-created nested paths to the canonical name;
- consolidates every copy of one Fireflies ID into one file: the newest
  revision is kept, duplicate bodies are dropped, and each distinct
  body is appended under `## Merged copy: <old path>` so no content is
  lost (bodies count as duplicates only when their text is identical
  after CRLF/CR → LF and ignoring surrounding blank lines; any other
  difference, including trailing spaces that form a Markdown hard line
  break, keeps both); frontmatter fields only another copy carries (`participants`,
  `meeting_link`, `source`, `fireflies_id`, …) are added to the kept
  note, and a differing value for a field the kept note already has is
  preserved verbatim under `## Merged metadata: <old path>`; per-copy
  bookkeeping (`revision`, `captured`, `content_sha256`, `previous`) is
  not carried over, and a `previous:` link to a merged copy is removed;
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
cannot be repaired safely, so the group whose file it may mean is
reported as a conflict (`ambiguous link(s) [[name]] in <note> may mean
this note`) and is not moved; make the link a full path, then rerun.

`--apply` writes every consolidated note and every repaired link first
and deletes old sources only after all of those writes succeed. If any
write fails, the files touched so far are restored and nothing is
committed. Repeating the preview after an apply prints
`Nothing to migrate.`

Sample preview on a synthetic vault:

```text
Fireflies name migration (preview; no changes written)
accounts: kite
  rename   Sources/Transcripts/Fireflies/kite/01JBARE.md -> Sources/Transcripts/Fireflies/kite/2026-03-10_Weekly_Sync_01JBARE.md
  merge    Sources/Transcripts/Fireflies/kite/01JDUP.r2.md -> Sources/Transcripts/Fireflies/kite/2026-03-11_Design_Review_01JDUP.md (distinct content kept from: Sources/Transcripts/Fireflies/kite/2026-03-11_Design_Review_01JDUP.md)
  flatten  Sources/Transcripts/Fireflies/kite/Partner/Kite_Acme_sync_01JNEST.md -> Sources/Transcripts/Fireflies/kite/2026-03-12_Kite-Acme_sync_01JNEST.md
  links    Synthesis/ref.md (2 link(s))
summary: renamed=1 flattened=1 merged_groups=1 duplicates_removed=1 distinct_merged=1 link_files=1 links=2 conflicts=0 ambiguous_links=0
Rerun with --apply to write these changes through the engine.
```

Here `Partner/Kite_Acme_sync_01JNEST.md` is a legacy Mac note (title
`Kite/Acme sync`, `date: 2026/03/12`, `fireflies_id: 01JNEST`) whose
nested leaf has no date prefix; the date and title come from its
frontmatter.

`--apply` prints the same plan headed `(applied through the engine)` and a
final `sync: <status> commit=<sha>` line; `--json` returns the same plan
(without file contents) plus the `sync` result.


### Meeting and transcript retention

Vault-writing `lexicon fetch fireflies` and `lexicon fireflies fetch-date`
age existing notes after a successful fetch, even with no new records.
The agent-box timer can keep its existing command. Capture uses the same
cutoff for backfills, and dedupe includes archived notes.

The cutoff is the current Pacific date minus two calendar months, clamped
to the last day of the resulting month. Notes on the cutoff date stay at
the top level. Older notes go to `archive/<YYYY>/` in their existing
meeting account or transcript folder. Meeting analysis and raw transcripts
are kept as separate notes. Date-only legacy notes use their stored date.
HiDock recordings in the shared folder use `Sources/Transcripts/HiDock/archive/<YYYY>/`.

Run `lexicon --root <vault> fireflies migrate` to preview aging, canonical
Fireflies transcript names, slash-folder repair, and link rewrites together.
Review the result before repeating the command with `--apply`. A move that
only adds archive directories preserves basename wikilinks. The migration
repairs path-qualified links and prunes directories emptied by slash repair.
The scheduled fetch performs aging alone.
