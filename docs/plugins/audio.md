# Lexicon audio transcription plugin (optional)

See [Architecture](../../ARCHITECTURE.md) for module boundaries and interfaces.

Transcribes a phone video or exported audio recording into
`Sources/Transcripts/Manual/` through the `audio-transcribe` processor.
Works on a Mac or a headless box with one command:

```bash
lexicon audio transcribe call.mp4 --title "Call with Acme" --area acme
```

The base engine installs and runs without this plugin. The plugin ships
inside `lexicon-kb` as the `lexicon audio` subcommand, stdlib only; the
processor itself is installed separately by
`lexicon setup --with audio`.

## Install

On macOS:

```bash
brew install ffmpeg uv
lexicon setup --with audio
```

On a headless Linux box:

```bash
sudo apt-get install -y ffmpeg
curl -LsSf https://astral.sh/uv/install.sh | sh
lexicon setup --with audio
```

`lexicon setup --with audio` installs the pinned `audio-transcribe`
processor with uv (a Git subdirectory spec at the NOT-741 merge commit)
when it is missing, and leaves an installed processor untouched, so
re-running is safe. Add `--dry-run` to preview without writing or
invoking uv. It never touches the vault.

## API key

The processor reads its key from the environment:

```bash
export ASSEMBLYAI_API_KEY=...
```

Lexicon never reads or stores the key itself; it only shells out to the
processor, which uploads the media and returns the transcript. Confirm
the key without calling the provider:

```bash
lexicon doctor
```

The `audio_key` check runs `audio-transcribe --check-key` only, and the
report never quotes processor output, so no credential material can
leak. `audio_ffmpeg` reports the ffmpeg/ffprobe media pair (an
incomplete pair warns) and `audio_processor` probes the binary with the
offline `--help` flag; all three skip or warn, so a machine without them
still reports a healthy core install.

## Usage

```bash
lexicon audio transcribe call.mp4 --title "Call with Acme" --area acme
lexicon audio transcribe interview.m4a --title "Hallway chat" --area acme --language en
```

- `FILE` is any audio or video file the processor accepts (phone MP4s
  and exported recordings alike). It must exist; inputs are validated
  before any remote work.
- `--title` and `--area` are required and stored on the note. `--area`
  is a freeform hint, like other transcript areas.
- `--language` is an optional hint such as `en` or `en-US`.
- The vault for capture comes from the global `--root` (for example
  `lexicon --root "$HOME/vault" audio transcribe ...`), otherwise the
  engine resolves `LEXICON_ROOT` or walks up from the working directory.

Repeating a transcription — the same bytes under another name, or with
changed title, area, or language — returns the existing note without a
second upload. Concurrent transcribes of the same audio still store one
note. Notes land under `Sources/Transcripts/Manual/` with normal
capture sync and indexing.

## How it works

`lexicon audio transcribe` runs `audio-transcribe FILE --id-only`
first (a local stable ID, no upload). Only new audio makes the
transcription request (`audio-transcribe FILE --format json`), whose
JSON response is validated — record shape plus an identity match
against the `--id-only` result — then mapped to a transcript record
(`kind: "transcript"`, `origin: "manual"`) with the processor's
timestamp and speaker/timestamped Markdown body (the processor's own
YAML frontmatter is stripped; capture renders Lexicon's). Capture
uses opt-in stable-ID-only dedupe, so repeats never grow revisions.
Invalid executables, media, or responses write no note.

## HiDock

HiDock device flows are unchanged: `lexicon hidock run` works with
older organizer checkouts (`scripts/pipeline.py`), restructured
checkouts (`src/hinotes_organizer/pipeline.py`), and installed
organizer console scripts (`hinotes-organize`), trying them in that
order. See [HiDock](hidock.md) for the device and two-host flows.
