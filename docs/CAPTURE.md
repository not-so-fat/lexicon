# Capture reference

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
| `--date` | no | all three | `YYYY-MM-DD` (default: today UTC) |
| `--id` | no | all three | filename stem override (default: `YYYY-MM-DD-<slug>`) |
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
a revision (see
[Fireflies](plugins/fireflies.md#file-names)).
