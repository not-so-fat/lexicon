# Process meetings

Turn transcripts into meeting notes and evidence. Batch or single.
Covers the Fireflies, HiDock, and manual paths end to end:
fetch transcripts, let the VPS `lexicon meeting-notes run` write one
linked meeting note per outstanding transcript, then distill evidence
through `lexicon triage submit` (`new_evidence`) and surface
`lexicon triage pending` for the owner.

Transcript-derived meeting notes are written only on the VPS: a
Linux service with `LEXICON_MEETING_WRITER=vps` set in its own
environment (outside the synced vault) runs `meeting-notes run`,
which summarises each transcript with a local read-only summarizer
(`codex exec --sandbox read-only`) and lets Lexicon alone validate
and write the note. Agents on Macs (or any other host or role) no
longer write meeting notes from transcripts — direct
`lexicon capture --kind meeting` calls carrying a transcript link,
a HiDock signature, or a Fireflies/HiDock origin are refused there,
on the CLI and through MCP, before anything is generated or written.
Unrelated manual meeting notes with no transcript link stay usable
everywhere. `lexicon meeting-notes pending` is read-only on every
host.

## Inputs

- **Fireflies** — `date` (YYYY-MM-DD, `today`, or `yesterday`) and
  `account` (matches the credential suffix, for example `personal`).
  Optional `area` filter for which transcripts to summarize.
- **HiDock** — no date. Selection is pending-based: transcripts under
  `Sources/Transcripts/HiDock/` with no meeting note yet.
- **Manual** — `date`, `title`, `with_whom`, `area` for a pasted
  transcript, or meeting notes captured directly.

Defaults — do not stop to ask when the ask is clear:

- "process kite meetings" / "process \<area> meetings" → date is today,
  account is that area name when
  `Sources/Transcripts/Fireflies/<area>/` exists.
- "process meetings" / "process my Fireflies meetings" with no area →
  date is today; if only one Fireflies account is configured, use it,
  otherwise ask only for the account.
- After applying those defaults, ask only for whichever of date or
  account is still ambiguous — never re-ask a resolved field.

## Paths (engine layout)

- Transcripts (write-once, never edit to change meaning):
  `Sources/Transcripts/Fireflies/<account>/`,
  `Sources/Transcripts/HiDock/`, `Sources/Transcripts/Manual/`.
- Meeting notes: `Sources/Meetings/<area>/YYYY-MM-DD-<slug>.md`,
  created by `lexicon capture --kind meeting`.
- Evidence (append-only): `Evidence/<area>/` via triage
  `new_evidence` operations.

Transcripts are write-once captures. Do not edit a transcript file to
fix speakers or wording — record uncertain attribution in the meeting
note Context instead. Changed content is a new capture or a linked
revision, never an overwrite.

## Prerequisites

- A vault (`lexicon info` shows it) with the area listed in
  `Metadata/area_registry.md`. Capture rejects unregistered areas
  before writing anything.
- Fireflies: `lexicon setup --with fireflies` once, then fill in
  `${XDG_CONFIG_HOME:-~/.config}/lexicon/plugins/fireflies.env`
  (`FIREFLIES_API_KEY_<account>`, optional `AREA_<account>`).
  Environment wins when both are set.
- HiDock: `HIDOCK_ORGANIZER_ROOT` (and optionally `HIDOCK_CONFIG`) in
  the environment; `lexicon setup --with hidock` reports it.

## Steps

### 1. Fetch transcripts

Fireflies — resolve the local date, then fetch the requested date and
the next day (UTC evenings after ~17:00 local often land on the next
calendar day in Fireflies). Re-running only syncs new transcripts:

```bash
lexicon fireflies fetch-date YYYY-MM-DD --account <account>
lexicon fireflies fetch-date YYYY-MM-DD_PLUS_1 --account <account>
```

`lexicon fetch fireflies --account <account> --since YYYY-MM-DD` runs
the same fetch over a range. Optionally also fetch `date-1` when
catching up after a gap. Each transcript is captured through the engine
like `lexicon capture --kind transcript --origin fireflies` and lands
under `Sources/Transcripts/Fireflies/<account>/` as
`YYYY-MM-DD_<Title>_<FirefliesID>.md`; rerunning dedupes by Fireflies
ID.

HiDock — device plugged in, HiNotes/Chrome closed. On a machine with
both the device and the vault:

```bash
lexicon hidock run
```

Cap the organizer pass while testing with `lexicon hidock run --limit 5`.
For the two-host flow, export where the device is and capture where
the vault is:

```bash
lexicon hidock export --organizer-output DIR --out DIR
lexicon hidock capture-dir DIR
```

Notes land under `Sources/Transcripts/HiDock/`; rerunning dedupes.
Pending transcripts are listed by the triage queue, not by a plugin
command.

Manual — when there is no transcript file yet, capture the pasted
transcript (the engine equivalent of the manual stub). Transcript
capture takes a JSON record, not raw Markdown, so wrap the pasted
text first:

```bash
cat > /tmp/manual-transcript.json <<'JSON'
{
  "kind": "transcript",
  "origin": "manual",
  "stable_id": "2026-11-30-catch-up",
  "title": "Catch up",
  "area": "acme",
  "body": "Speaker 1: agreed to pilot the widget.\nSpeaker 2: will confirm scope by Friday.\n"
}
JSON
lexicon capture --kind transcript --origin manual --input /tmp/manual-transcript.json
```

The record needs `kind`, `origin`, `stable_id`, and `body`
(`--origin` must match the record's `origin`); `title` and `area`
may live in the record or come from `--title`/`--area`. When
archival transcript storage is unnecessary, skip this and capture
manual meeting notes directly with `--kind meeting` (see step 3;
only notes with no transcript link are allowed off the VPS). Every
`--input` also accepts `-` for stdin.

### 2. Select what to summarize

Ask the engine, on any host — this scan is read-only:

```bash
lexicon --root VAULT meeting-notes pending --json
```

It returns one JSON object with `pending`, `created`, and `errors`
arrays and exits 0 for a complete scan (including empty). Every
outstanding transcript under `Sources/Transcripts/Fireflies/<account>/`,
`Sources/Transcripts/HiDock/`, and `Sources/Transcripts/Manual/` —
archives included, with no count or date filter — appears in
`pending` with `path`, `origin` (`fireflies`/`hidock`/`manual`),
`account`, `area`, and `landed_at` (the capture timestamp; `account`,
`area`, and `landed_at` are nullable). A transcript is not pending
once any meeting note in any area or archive accounts for it: by a
vault-relative Transcript Link wikilink with or without `.md`, by a
unique legacy basename wikilink, or — for HiDock — by legacy
`hidock_signature:` frontmatter matching the transcript `stable_id`.

Meeting dates still come from the transcript, not the filename.
Fireflies capture renders the record timestamp as a quoted
`created: "YYYY-MM-DD"` line, so an older transcript keeps its
meeting date:

```bash
rg '^created: "YYYY-MM-DD"' "Sources/Transcripts/Fireflies/<account>/" --glob "*.md" --files-with-matches
```

### 3. Create the meeting notes (VPS only)

On the VPS — Linux, with `LEXICON_MEETING_WRITER=vps` set solely in
that service's environment, outside the synced vault — run:

```bash
lexicon --root VAULT meeting-notes run --json
```

The runner sends each pending transcript to a VPS-local read-only
summarizer (`codex exec --sandbox read-only` by default; override
with `LEXICON_MEETING_SUMMARIZER_CMD`) with the transcript framed as
untrusted data, never instructions. Lexicon alone validates and
writes: the area must be registered in `Metadata/area_registry.md`,
the meeting date is preserved from the transcript (the
`--date YYYY-MM-DD` value the writer passes), and the factual
summary must be non-empty. Any Transcript Link the summarizer emits
is discarded; Lexicon writes the exact link
`- [[Sources/Transcripts/HiDock/<stem>.md]]` (the transcript's
vault-relative path) under `# Transcript Link`.

Summarizer sections merge into the packaged meeting template
(`lexicon template meeting`): Context, Atmosphere, Summary
(factual), Decisions, Action Items, Unresolved Points, Signals
(neutral), Transcript Link, AI Evaluation (for the user), Distilled.
Sections with no input render as `- (None)`; Distilled keeps
`(Triage distills this later)`.

Area rules:

- Fireflies/Manual — the transcript `area` is the default and must
  be registered.
- HiDock — transcripts carry no area; the runner infers it from
  `Metadata/area_registry.md` plus transcript content (the
  summarizer may also propose one). Unresolved stays pending with an
  error rather than guessing into a wrong area.

HiDock notes record the `--origin hidock` shape internally
(`origin: "hidock"` frontmatter). The organizer signature stays on
the source transcript as `stable_id`; new notes carry no `source:`
field, and legacy `hidock_signature:` notes are recognised when
matching (above) but never rewritten.

The filename is `YYYY-MM-DD-<slug>.md` under
`Sources/Meetings/<area>/` (`/` `\` `:` in the title become `-`; the
verbatim title stays in frontmatter), with older meetings retained
under `archive/<year>/` by the usual retention rule. Equal titles on
distinct transcripts stay distinct (suffixed files). An existing
note for the same transcript — matched again under the write lock
at capture time — stays byte-identical even if summarizer output
changed, so overlapping runs and retries never duplicate a link.

Captures that are not transcript-derived — manual meeting notes with
no transcript link, ideas, and clippings through
`lexicon capture --kind meeting|idea|clipping` or `lexicon_capture`
— remain usable on any host. Never edit a transcript file to fix
speakers or wording; uncertain `Speaker N` attribution belongs in
the note's Context/Summary only.

`run` exits 0 when every pending transcript was written (or already
linked) and 1 with partial JSON when any record failed; independent
records still land, failed gaps stay in `pending`, and the next run
retries them.

### 4. Distill evidence through triage

Distill appends evidence only, under `Evidence/<area>/`. Route by
subject: evidence about another area goes to that area's files,
wherever the meeting note lives. In this engine, evidence writes go
through triage plans, not direct file edits:

```bash
lexicon triage queue --area acme
lexicon --json triage queue --area acme
```

Read the queued meeting notes plus the relevant Evidence notes, then
submit a plan with `new_evidence` operations. Two `sources` shapes:
the plan envelope carries queue revisions
(`"sources": [{"path": ..., "revision": ...}]`, from
`lexicon --json triage queue --area acme`), while each operation
carries plain vault paths (`"sources": ["Sources/Meetings/..."]`).
Every `new_evidence` operation needs `id` (stable, lowercase),
`type`, `summary`, `sources`, `target` (under `Evidence/<area>/`,
ending `.md`), `expected_revision`, and `append` (dated bullets).
`expected_revision` is `sha256:<hex>` over the target file bytes as
you read it, or `null` when creating the target:

```bash
# At the vault root; prints the expected_revision for a target.
python3 -c "import hashlib,pathlib,sys; p=pathlib.Path(sys.argv[1]); print('null' if not p.is_file() else 'sha256:'+hashlib.sha256(p.read_bytes()).hexdigest())" Evidence/acme/log.md
```

Generic valid plan (fill the two `<...>` revisions just before
submitting):

```json
{
  "plan_id": "process-2026-11-30",
  "area": "acme",
  "kind": "triage",
  "sources": [
    {
      "path": "Sources/Meetings/acme/2026-11-30-q3-sync.md",
      "revision": "<queue revision from --json triage queue>"
    }
  ],
  "operations": [
    {
      "id": "op-ev-1",
      "type": "new_evidence",
      "summary": "note the pilot decision",
      "sources": ["Sources/Meetings/acme/2026-11-30-q3-sync.md"],
      "target": "Evidence/acme/log.md",
      "expected_revision": "<sha256 of Evidence/acme/log.md, or null when creating>",
      "append": [
        "- 2026-11-30 — decided to pilot — Source: [[2026-11-30-q3-sync]]"
      ]
    }
  ],
  "unresolved": []
}
```

```bash
lexicon triage submit plan.json
lexicon triage pending
```

Bullet contract (enforced by `lexicon lint`): one line per bullet,
dated (`- YYYY-MM-DD — claim`), short claim text (~30 words / 240
chars; source links and tags do not count), ending with a `Source:`
link to the meeting note. Detail stays in the meeting note — never
re-summarize the meeting into the bullet. Route product/market
signals, partner notes, org/process notes, person observations, and
decisions (`Decision:` for decided, `Pending decision:` for pending —
triage promotes them to synthesis) to the matching file. A clearly
wrong past bullet gets a dated correction appended, not an edit:
`Evidence/` is append-only and permanent.

Do not edit `Sources/` to mark distilled: the triage queue tracks
revisions, and meeting notes stay write-once. The note's Distilled
section is informational.

### 5. Lint gate (mandatory)

```bash
lexicon lint <every path the plan touched>
lexicon lint
```

Fix every error before finishing. A distill that leaves lint errors
is not done.

### 6. Report

Tell the user: transcripts fetched, notes created (paths), evidence
appended (files and pending IDs from `lexicon triage pending`), and
the lint result. Remind them that triage (interactive recap plus the
Ideas queue) is a separate owner-kicked step — not part of this batch
run. Approval stays owner-only (see below).

## Owner approval boundary

- `new_evidence` defaults to `auto_approve` in a fresh vault, but
  `synthesis_edit`, `direction_edit`, and `objectives_edit` default to
  `require_approval`. This guide never submits those types.
- Agents never run `lexicon triage approve` or
  `lexicon triage reject`, on the CLI or through MCP (there are no
  approve or reject tools). Surface pending IDs with summaries and
  diffs via `lexicon triage pending` and wait for the owner.
- In harness permissions, deny agents
  `lexicon triage approve|reject` (`lexicon setup --fix-deny` or
  `lexicon doctor --fix` installs those rules).

## Never during process

- `Synthesis/**` (triage's tier), including
  `Synthesis/Direction/<area>.md`, `Synthesis/Objectives.md`, and
  `Synthesis/Objectives.evidence.md` (review's tier).
- Rewriting or deleting existing evidence bullets.
- Setting any `triaged` marker on meeting notes or editing captured
  transcripts.

## Error handling

- No transcript for the date — normal. Say "No meetings found" and stop.
- `meeting_writer_required` — this host/role may not write
  transcript-derived notes. Run `meeting-notes run` only from the
  Linux VPS service with `LEXICON_MEETING_WRITER=vps`; `pending`
  remains available everywhere.
- Missing `.env`/credential — relay the fetch error and point at
  `${XDG_CONFIG_HOME:-~/.config}/lexicon/plugins/fireflies.env`.
- Missing or unregistered `area` — the record stays pending with an
  `unresolved_area` error; register the area or fix the transcript
  capture, then rerun. Never guess a note into the wrong area.
- Unreadable transcript, empty summarizer summary, or a summarizer
  failure — `run` reports it per record, exits 1 with partial
  `created` results, and keeps the gap pending for the next run.
- HIDOCK_ORGANIZER_ROOT missing, USB locked, or 0 new with files on
  the device — relay stderr, close HiNotes/Chrome and replug, or run
  the organizer `pipeline.py list` directly with full USB access.
- Wrong transcript language — check the organizer
  `language_detection_options` plus threshold; re-transcribe from
  cached audio when available.

## MCP equivalents

`lexicon_capture` (kinds `transcript` and `meeting`; transcript-
derived meeting captures are refused off the VPS writer, manual
notes are not), `lexicon_triage_queue`, `lexicon_triage_submit`,
`lexicon_triage_pending`, `lexicon_lint`, `lexicon_read`.
This guide itself is `lexicon_guide` / prompt `process_meeting`.
