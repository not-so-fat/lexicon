# Lexicon HiDock plugin (optional)

See [Architecture](../../ARCHITECTURE.md) for module boundaries and interfaces.

Converts hinotes_organizer Markdown output into transcript capture records
and feeds them to the engine. The base engine installs and runs without
this plugin; no separate install step is needed — the plugin ships inside
`lexicon-kb` as the `lexicon hidock` subcommand, stdlib only.

## Setup

```bash
lexicon setup --with hidock
```

This reports whether `HIDOCK_ORGANIZER_ROOT` (your hinotes_organizer
checkout) is set and prints the `lexicon hidock run` line for the
one-host flow below. It never writes credentials or plugin config anywhere.

## Two-host flow

`export` runs on the device-connected host; `capture-dir` runs on any
host, including a headless VPS:

```bash
lexicon hidock export --organizer-output DIR --out DIR
```

Move the record directory to the vault host, then:

```bash
lexicon hidock capture-dir DIR
```

`--organizer-output` is the organizer's Markdown directory, outside the
vault. Each recording becomes one record
`{kind: "transcript", origin: "hidock", stable_id, timestamp?, title,
body}`, with `stable_id` set to the recording signature from the
organizer frontmatter, else a hash of the file name.

## One-host flow

On a machine with both the device and the vault:

```bash
lexicon hidock run
```

To cap the organizer pass while testing:

```bash
lexicon hidock run --limit 5
```

This runs the organizer into a temp output directory, then exports and
captures. It needs `HIDOCK_ORGANIZER_ROOT` (and optionally
`HIDOCK_CONFIG`) in the environment. The vault for capture comes from
the global `--root` (for example
`lexicon --root "$HOME/vault" hidock run`), otherwise the engine resolves
`LEXICON_ROOT` or walks up from the working directory.

`run` works with older checkouts (`scripts/pipeline.py`), restructured
checkouts (`src/hinotes_organizer/pipeline.py`), and installed organizer
console scripts (`hinotes-organize`), trying them in that order, so
upgrading the organizer never breaks the command. `export` and
`capture-dir` are unchanged. To transcribe a phone video or recording
without a HiDock device, see [Audio transcription](audio.md).

## Notes

Notes land under `Sources/Transcripts/HiDock/`; rerunning dedupes
through the engine. Pending transcripts are listed by the triage queue,
not by a plugin command.
