# Capture reference

See [Architecture](../ARCHITECTURE.md) for module boundaries and interfaces.

`lexicon capture` and the `lexicon_capture` MCP tool store source notes
without writing vault files directly. Chats and transcripts keep their
export contracts; meetings, ideas, and clippings take plain text or
Markdown and fill the matching packaged template
(`lexicon template meeting|idea|clipping`).

## Meetings, ideas, clippings

### CLI inputs (exact)

```bash
lexicon capture --kind meeting --input notes.md --title "Q3 sync" --area acme
lexicon capture --kind idea --input - --title "Pilot hunch" --area acme < idea.md
lexicon capture --kind clipping --input page.md --title "Cool tool" --area acme \
  --source "Example" --url "https://example.com/x"
```

| Flag | Required | Kinds | Shape |
| --- | --- | --- | --- |
| `--kind` | yes | `meeting`\|`idea`\|`clipping` | literal |
| `--input` | yes | all three | file path, or `-` for stdin |
| `--title` | yes | all three | one-line string; becomes `# <title>` and `title:` |
| `--area` | yes | all three | registered slug from `Metadata/area_registry.md` |
| `--source` | no | clipping only | one-line string → `source:` frontmatter |
| `--url` | no | clipping only | one-line string → `url:` frontmatter |
| `--origin` | no | all three | slug `[A-Za-z0-9][A-Za-z0-9._-]*`, or omit |
| `--date` | no | all three | `YYYY-MM-DD` (default: today in the vault `timezone`) |
| `--id` | no | all three | filename stem override (default: `YYYY-MM-DD-<slug>`; a date already leading the title is not repeated) |
| `--redact` | no | all three | repeatable extra redaction regex |
| `--format` | no | all three | accepted, ignored for these kinds (`auto` default) |

`--account` is rejected for these kinds. `--source`/`--url` are rejected
for meeting and idea. Empty input (after normalization) fails with
`invalid_record` before anything is written.

### MCP inputs (exact)

Tool: `lexicon_capture`. Required fields: `kind`, `input`.

```json
{
  "kind": "meeting",
  "input": "# Context\nPilot kickoff.\n\n# Decisions\n- Start Monday\n",
  "title": "Q3 sync",
  "area": "acme"
}
```

```json
{
  "kind": "idea",
  "input": "What if the pilot ran in libraries?\n",
  "title": "Pilot hunch",
  "area": "acme"
}
```

```json
{
  "kind": "clipping",
  "input": "Summary or pasted article text.\n",
  "title": "Cool tool",
  "area": "acme",
  "source": "Example",
  "url": "https://example.com/x"
}
```

| Field | Required | Shape |
| --- | --- | --- |
| `kind` | yes | `meeting`\|`idea`\|`clipping` |
| `input` | yes | inline text (plain text or Markdown) |
| `title` | yes | non-empty string |
| `area` | yes | registered slug |
| `source` | no | clipping only, string |
| `url` | no | clipping only, string |
| `origin` | no | slug, or omit |
| `date` | no | `YYYY-MM-DD` string |
| `id` | no | filename stem override |
| `redact` | no | string or list of strings |
| `format` | no | accepted, ignored for these kinds |
| `account` | never | rejected for these kinds |

The MCP result is the same dict as CLI `--json`: `ok`, `path`,
`created`, `revision`, `revision_of`, `origin`, `stable_id`,
`content_sha256`, `sync`, `index`.

### Meeting sections (exact)

The packaged meeting template carries, in order:

`Context`, `Atmosphere`, `Summary (factual)`, `Decisions`,
`Action Items`, `Unresolved Points`, `Signals (neutral)`,
`Transcript Link`, `AI Evaluation (for the user)`, `Distilled`.

Input sections merge into the matching template section:

- Headings at any level (`#` through `######`) start a section.
- Matching is case-insensitive; parenthetical qualifiers, extra
  whitespace, and a trailing colon are ignored. `Summary`,
  `summary (factual)`, and `## Summary:` all match `Summary (factual)`;
  `AI Evaluation` matches `AI Evaluation (for the user)`.
- Each template heading appears exactly once in the note. Duplicate
  input sections with the same heading are concatenated under the one
  heading.
- Unstructured text — the preamble before the first heading, plus any
  unrecognized heading bodies before the first recognized section (a
  stray `# My notes` title drops its heading line and keeps its body) —
  lands in `Summary (factual)`. When both a preamble and a `# Summary`
  section are supplied, the preamble comes first.
- Unrecognized sections after the first recognized one are appended
  after `Distilled` verbatim so no input is lost.
- Sections with no supplied input render as `- (None)`, except
  `Distilled` which keeps `(Triage distills this later)`. The template's
  instructional prompts (Atmosphere guidance, AI Evaluation bullets,
  `Goal:`/`Background:` scaffolding, empty bullets) never ship as
  captured content.

Unstructured meeting input:

```markdown
Discussed the pilot rollout; Monday start looks likely.
```

renders as:

```markdown
# Q3 sync

# Context
- (None)

# Atmosphere
- (None)

# Summary (factual)
Discussed the pilot rollout; Monday start looks likely.

# Decisions
- (None)

...

# Distilled
(Triage distills this later)
```

Structured meeting input:

```markdown
# Context
Pilot kickoff with acme.

## Summary
We agreed to start Monday.

# Decisions
- Start Monday

# Action Items
- Alice ships notes
```

renders as:

```markdown
# Q3 sync

# Context
Pilot kickoff with acme.

# Atmosphere
- (None)

# Summary (factual)
We agreed to start Monday.

# Decisions
- Start Monday

# Action Items
- Alice ships notes

# Unresolved Points
- (None)

...

# Distilled
(Triage distills this later)
```

### Ideas and clippings

Ideas and clippings take the input text verbatim: `# Title` becomes
`# <title>` and the template's `<!-- ... -->` placeholder comment is
replaced by the input. No section parsing applies.

Area registry: `--area` / `area` must match an entry in
`Metadata/area_registry.md` exactly (one slug per bullet; `lexicon init`
creates the file). Unknown or unsafe areas fail with `unknown_area` or
`invalid_params` before anything is written.

Placement and files:

- Meetings: `Sources/Meetings/<area>/YYYY-MM-DD-<slug>.md` with the
  template's sections merged as above.
- Ideas: `Sources/Ideas/<area>/YYYY-MM-DD-<slug>.md`, tagged `idea`.
- Clippings: `Sources/Clippings/YYYY-MM-DD-<slug>.md`, tagged `clipping`,
  with `source:`/`url:` frontmatter when provided.

Meetings carry `date:`; ideas and clippings carry `created:`. All three
carry `kind:`, `title:`, `area:`, `content_sha256:`, and `captured:`.
Repeating unchanged content returns the existing path (`created: false`);
changed content under the same title branches to a suffixed file and
never overwrites. Captures run under the vault write lock and then
commit and sync like every other engine write.

`YYYY-MM-DD` is the `--date` value when given, otherwise the capture
day in the vault `timezone` (`.lexicon.toml`, default `UTC`): with
`timezone = "America/Los_Angeles"`, an idea captured at 6:31 PM on
December 8 is `2026-12-08-<slug>.md` even though the UTC timestamp in
`captured:` already reads December 9. A title that starts with a date
(`2026-12-08 ARMS lab PRD v2`) still yields one prefix
(`2026-12-08-arms-lab-prd-v2.md`), whatever date it names; the full
title stays in `title:` and the heading.

### Repairing idea filename dates

Engines before NOT-793 named ideas from the UTC capture day and repeated
a leading title date (`2026-12-09-2026-12-08-<slug>.md`). Preview the
repair first; the dry run is read-only:

```bash
lexicon --root <vault> ideas migrate-dates
```

It scans every area under `Sources/Ideas/` recursively and lists each
proposed rename with its evidence, every wikilink, embed and relative
Markdown link it would rewrite (aliases, `#heading` and `#^block`
targets kept), collisions, and ambiguous or uncertain dates. For a
doubled prefix the correct date comes from the note's `captured:`
timestamp in the vault timezone when `created:` equals its UTC day (the
old default), and from `created:` otherwise (an explicit `--date`). A
`created:` holding the UTC day is corrected to the new date, and the body
is kept byte for byte. Pass `--timezone <IANA zone>` to override the vault
timezone.

A single prefix equal to the UTC capture day cannot be told apart from an
explicit `--date` of that same day, so such notes are listed as
uncertain and left alone. After checking one, confirm it to include its
rename (repeat the flag per note):

```bash
lexicon --root <vault> ideas migrate-dates --confirm-date Sources/Ideas/<area>/<file>.md
```

A rename whose target already exists is a collision, even when that note
is itself being renamed in the same run (resolve or migrate it first, then
rerun). A rename that an ambiguous link (a bare name several notes share)
may point at is blocked too, so the link never breaks; make the link a
full path first.

After reviewing the preview, apply it. `--apply` re-plans under the vault
write lock and writes the files only; it does not commit, push or touch
the index. The vault's normal sync (its timer, or `lexicon sync`) commits
and pushes the result as an ordinary fast-forward:

```bash
lexicon --root <vault> ideas migrate-dates --apply
```

`--apply` refuses while collisions or ambiguous or uncertain dates are
listed; resolve them, or add `--skip-review` to apply the rest and leave
those notes untouched. A second run reports `Nothing to migrate.`

## Chats and transcripts

Unchanged:

```bash
lexicon capture --kind chat --origin claude-code --input session.jsonl
lexicon capture --kind transcript --origin fireflies --account kite --input rec.json
```

`--origin` stays required here, `--area` stays an unvalidated hint, and
revisions still link via `.r<n>.md` with `previous:`. Fireflies
transcripts are the exception: they are stored once per account and
Fireflies ID as `YYYY-MM-DD_<Title>_<FirefliesID>.md` under
`Sources/Transcripts/Fireflies/<account>/` (a record with neither
`--account` nor an `account` field goes to the default `personal`
account), and a repeat with the same ID returns the existing note without
a revision unless the body grew (see
[Fireflies](plugins/fireflies.md#file-names)). A transcript record may set
the boolean `"incomplete": true`; the note then carries `incomplete: true`
in frontmatter, and a later capture with different content rewrites that
note in place as the next revision (see
[Sparse transcripts](plugins/fireflies.md#sparse-transcripts)). A capture
whose body is longer than the stored one (Fireflies added sentences)
likewise rewrites the note as the next revision
([Grown transcripts](plugins/fireflies.md#grown-transcripts)).
