# Lexicon HiDock plugin (optional)

Converts hinotes_organizer Markdown output into transcript capture records
and feeds them to the engine. The base engine installs and runs without
this plugin. Stdlib only.

## Two-host flow

`export` runs on the device-connected host; `capture-dir` runs on any
host, including a headless VPS:

```bash
python3 plugins/hidock/lexicon_hidock.py export --organizer-output DIR --out DIR
# move the record directory to the vault host, then:
python3 plugins/hidock/lexicon_hidock.py capture-dir DIR [--root PATH]
```

`--organizer-output` is the organizer's Markdown directory, outside the
vault. Each recording becomes one record
`{kind: "transcript", origin: "hidock", stable_id, timestamp?, title,
body}`, with `stable_id` set to the recording signature from the
organizer frontmatter, else a hash of the file name.

## One-host flow

On a machine with both the device and the vault:

```bash
python3 plugins/hidock/lexicon_hidock.py run [--limit N] [--root PATH]
```

This runs the organizer into a temp output directory, then exports and
captures. It needs `HIDOCK_ORGANIZER_ROOT` (and optionally
`HIDOCK_CONFIG`) in the environment. `--root PATH` is the vault root for
capture; otherwise the engine resolves `LEXICON_ROOT` or walks up.

## Notes

Notes land under `Sources/Transcripts/hidock/`; rerunning dedupes
through the engine. Pending transcripts are listed by the triage queue,
not by a plugin command.
