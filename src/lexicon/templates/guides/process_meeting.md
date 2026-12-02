# Process meetings

Turn transcripts into meeting notes and evidence. Batch or single.
Covers the Fireflies, HiDock, and manual paths end to end:
fetch transcripts, capture meeting notes with
`lexicon capture --kind meeting`, then distill evidence through
`lexicon triage submit` (`new_evidence`) and surface
`lexicon triage pending` for the owner.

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
  (`FIREFLIES_API_KEY_<account>`, `EMAIL_<account>`,
  `AREA_<account>`). Environment wins when both are set.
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

Optionally also fetch `date-1` when catching up after a gap. Each
transcript is captured through the engine like
`lexicon capture --kind transcript --origin fireflies` and lands under
`Sources/Transcripts/Fireflies/<account>/`; rerunning dedupes.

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
transcript (the engine equivalent of the manual stub):

```bash
lexicon capture --kind transcript --origin manual --input pasted.md \
  --title "Catch up" --area acme
```

Or skip the transcript and capture meeting notes directly with
`--kind meeting` (see step 3). Every `--input` also accepts `-` for
stdin.

### 2. Select what to summarize

Fireflies — by frontmatter date, not filename. Treat the requested
date as a local date and search a three-day window (`date-1`, `date`,
`date+1`) in frontmatter, because Fireflies stores timestamps in UTC:

```bash
rg "^date:\\s*YYYY/MM/DD" "Sources/Transcripts/Fireflies/<account>/" --glob "*.md" --files-with-matches
```

Repeat for `date-1` and `date+1`, then read each match and confirm the
area before summarizing. Do not decide from the fetch log name or the
filename date prefix.

HiDock — every transcript under `Sources/Transcripts/HiDock/` with no
meeting note referencing it yet (no wikilink to the transcript and no
matching `hidock_signature:` frontmatter on a meeting note). Confirm
with `lexicon triage queue`, which lists source revisions awaiting
triage.

Manual — the transcript just captured, or the notes the user pasted.

If a meeting note for (area, date, title) already exists, only
re-summarize when the user explicitly asks to refresh.

### 3. Create the meeting note

Capture one note per transcript with the meeting kind. The area must
be registered in `Metadata/area_registry.md`:

```bash
lexicon capture --kind meeting --input notes.md --title "Q3 sync" --area acme
lexicon capture --kind meeting --input - --title "Q3 sync" --area acme < notes.md
```

Input sections merge into the packaged meeting template (`lexicon
template meeting`): Context, Atmosphere, Summary (factual), Decisions,
Action Items, Unresolved Points, Signals (neutral), Transcript Link, AI
Evaluation (for the user), Distilled. Headings match
case-insensitively at any level; unstructured text lands in Summary
(factual); unrecognized sections after the first recognized one are
appended after Distilled verbatim so no input is lost. Sections with
no input render as `- (None)`; Distilled keeps
`(Triage distills this later)`.

Area rules:

- Fireflies/Manual — the transcript `area` is the default; override
  only when clearly mismatched.
- HiDock — transcripts carry no area; infer from content plus
  `Metadata/area_registry.md`. Ask when unclear.

HiDock notes set `source: HiDock` and
`hidock_signature: <signature>` from the transcript frontmatter and
link the transcript under Transcript Link. Infer `Speaker N` people
from dialogue; when uncertain, leave `Speaker N:` and note it in
Context only — never edit the transcript file.

The filename is `YYYY-MM-DD-<slug>.md` (`/` `\` `:` in the title
become `-`; the verbatim title stays in frontmatter). Repeating
unchanged content returns the existing path; changed content under the
same title branches to a suffixed file and never overwrites.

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
submit a plan with `new_evidence` operations (one stable `id` per
operation, `sources` with queue revisions, `target` under
`Evidence/<area>/`, `append` with dated bullets):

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
- Missing `.env`/credential — relay the fetch error and point at
  `${XDG_CONFIG_HOME:-~/.config}/lexicon/plugins/fireflies.env`.
- Missing `area` in frontmatter — ask which registered area to use.
- HIDOCK_ORGANIZER_ROOT missing, USB locked, or 0 new with files on
  the device — relay stderr, close HiNotes/Chrome and replug, or run
  the organizer `pipeline.py list` directly with full USB access.
- Wrong transcript language — check the organizer
  `language_detection_options` plus threshold; re-transcribe from
  cached audio when available.

## MCP equivalents

`lexicon_capture` (kinds `transcript` and `meeting`),
`lexicon_triage_queue`, `lexicon_triage_submit`,
`lexicon_triage_pending`, `lexicon_lint`, `lexicon_read`.
This guide itself is `lexicon_guide` / prompt `process_meeting`.
