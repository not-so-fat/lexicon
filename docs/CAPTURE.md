# Capture reference

`lexicon capture` and the `lexicon_capture` MCP tool store source notes
without writing vault files directly. Chats and transcripts keep their
export contracts; meetings, ideas, and clippings take plain text or
Markdown and fill the matching packaged template
(`lexicon template meeting|idea|clipping`).

## Meetings, ideas, clippings

CLI:

```bash
lexicon capture --kind meeting --input notes.md --title "Q3 sync" --area acme
lexicon capture --kind idea --input - --title "Pilot hunch" --area acme < idea.md
lexicon capture --kind clipping --input page.md --title "Cool tool" --area acme \
  --source "Example" --url "https://example.com/x"
```

MCP `lexicon_capture` params: `kind`, `input` (inline text), `title`,
`area`, plus `source`/`url` for clippings. `origin` is optional for
these three kinds (`--origin` on the CLI); `--date YYYY-MM-DD`
overrides the note date (default: today UTC), and `--id` overrides the
filename stem.

Area registry: `--area` must match an entry in
`Metadata/area_registry.md` exactly (one slug per bullet; `lexicon init`
creates the file). Unknown or unsafe areas fail with `unknown_area` or
`invalid_params` before anything is written.

Placement and files:

- Meetings: `Sources/Meetings/<area>/YYYY-MM-DD-<slug>.md` with the
  template's sections (`# Context`, `# Summary (factual)`, `# Decisions`,
  `# Action Items`, …) under the title and notes.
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
revisions still link via `.r<n>.md` with `previous:`.
