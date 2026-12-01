# Lexicon Fireflies plugin (optional)

Fetches Fireflies transcripts and feeds them to the engine as transcript
capture records. The base engine installs and runs without this plugin.

## Install

```bash
pip install -r plugins/fireflies/requirements.txt
```

`requests` is a plugin-only dependency; core `pyproject.toml` does not list it.

## Credentials

Per account, from the environment or from
`${XDG_CONFIG_HOME:-~/.config}/lexicon/plugins/fireflies.env`
(environment wins when both are set):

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
python3 plugins/fireflies/lexicon_fireflies.py fetch-date YYYY-MM-DD --account personal
python3 plugins/fireflies/lexicon_fireflies.py fetch <transcript-id> --account personal
```

Options:

- `--emit-only` — print records as JSON Lines instead of capturing.
- `--root PATH` — vault root for capture (otherwise the engine resolves
  `LEXICON_ROOT` or walks up from the working directory).

Fetch rules:

- One transcript per logical meeting: same title plus a 15-minute time
  bucket, preferring the recording whose organizer matches
  `EMAIL_<account>`.
- Meetings under 5 minutes are skipped.

Each transcript becomes one record
`{kind: "transcript", origin: "fireflies", stable_id, timestamp, title,
area?, account, body}`, piped to
`lexicon capture --kind transcript --origin fireflies --format record
--input -`. Notes land under `Sources/Transcripts/Fireflies/<account>/`
(`--account` defaults to `personal`); rerunning dedupes through the
engine.
