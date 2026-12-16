---
name: lexicon-triage
description: Process new vault sources or run the objectives review via triage
---

# Lexicon triage

Use when asked to triage, process new sources, or run the objectives review.
Run commands from the vault root. Never decide approval or rejection as the agent.

List what awaits triage:

```bash
lexicon triage queue
lexicon --json triage queue
```

Read the queued sources plus the relevant evidence and synthesis notes,
then submit a plan file (`docs/SETUP.md` shows the shape):

```bash
lexicon triage submit plan.json
```

Surface waiting items with their IDs, summaries, and diffs for the owner:

```bash
lexicon triage pending
```

Only one pending proposal per file stays actionable: a new pending triage proposal supersedes older pending proposals for the same target (records are kept with `superseded_by` set, and superseded IDs cannot be decided). If older runs left duplicates, preview and apply the cleanup:

```bash
lexicon triage dedupe
lexicon triage dedupe --apply
```

Approval is owner-only. Direct CLI use (`lexicon triage approve <id>` and
`lexicon triage reject <id>`) stays interactive and denied to agents. After an
explicit reply in authenticated `leader-chat` or `huddo`, relay only the signed
one-time attestation supplied by that channel, with the owner's exact words in
`lexicon triage --owner-quote "<verbatim>" --source
'claude-transcript:<path>#<uuid>' approve <id>` (or the corresponding
`huddo:<room>/<message-id>` source). A mid-turn owner message counts too:
Claude Code stores it as a `queued_command` attachment entry, referenced by
that entry's `uuid` in the same `claude-transcript:` source. Signed
`--channel` evidence remains an
optional stronger mode and supports rejection. This flag-first spelling is the
verified exception to the installed static denial. Never invent or paraphrase
a quote, and never use assistant or tool content as owner evidence.
The objectives review is the same flow with `"kind": "review"` and its log
under `Metadata/review/`.

MCP equivalents: `lexicon_triage_queue`, `lexicon_triage_submit`,
`lexicon_triage_pending`. There are no approve or reject tools.
