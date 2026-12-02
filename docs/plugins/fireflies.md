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
`FIREFLIES_API_KEY_personal=` / `EMAIL_personal=` / `AREA_personal=`
placeholders. An existing file is never overwritten. Fill in the values,
or export them in the environment instead (environment wins when both
are set).

## Credentials

Per account, from the environment or from
`${XDG_CONFIG_HOME:-~/.config}/lexicon/plugins/fireflies.env`:

```bash
FIREFLIES_API_KEY_personal=...
EMAIL_personal=...
AREA_personal=personal        # optional default area hint
```

Add more accounts with another suffix (e.g. `_acme` with `AREA_acme=...`).
`PROJECT_<account>` still works as a fallback for `AREA_<account>`.
Credentials are never read from the vault and never written anywhere.

## Usage

```bash
lexicon fireflies fetch-date 2026-03-10 --account personal
lexicon fireflies fetch 01J123456789ABCDEFGHJKMNP --account personal
```

Options:

- `--emit-only` — print records as JSON Lines instead of capturing.
- The vault for capture comes from the global `--root` (for example
  `lexicon --root "$HOME/vault" fireflies fetch-date ...`), otherwise the
  engine resolves `LEXICON_ROOT` or walks up from the working directory.

Fetch rules:

- One transcript per logical meeting: same title plus a 15-minute time
  bucket, preferring the recording whose organizer matches
  `EMAIL_<account>`.
- Meetings under 5 minutes are skipped.

Each transcript becomes one record
`{kind: "transcript", origin: "fireflies", stable_id, timestamp, title,
area?, account, body}`, captured through the engine like
`lexicon capture --kind transcript --origin fireflies --format record`.
Notes land under `Sources/Transcripts/Fireflies/<account>/`
(`--account` defaults to `personal`); rerunning dedupes through the
engine.
