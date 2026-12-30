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

Only one pending proposal per file stays actionable: a new pending triage proposal supersedes older pending proposals for the same target (records are kept with `superseded_by` set, and a superseded record can still be decided explicitly). If older runs left duplicates, preview and apply the cleanup:

```bash
lexicon triage dedupe
lexicon triage dedupe --apply
```

Triage decisions apply immediately, whoever runs them. Take the owner's
decision with `lexicon triage approve <id>`, `lexicon triage reject <id>`,
or `lexicon triage withdraw <id>`. `--owner-quote`, `--source`,
`--channel`, and `--note` are optional audit metadata: Lexicon records
them exactly as supplied — never verified, never blocking — alongside the
actor, time, action, and resulting vault commit in `lexicon triage
history`. Approval applies the proposal to the target's current content,
preserving intervening edits. After an explicit owner reply, relay their
exact words with `lexicon triage --owner-quote "<verbatim>" --source
'claude-transcript:<path>#<uuid>' approve <id>` (or the corresponding
`huddo:<room>/<message-id>` source); never invent or paraphrase a quote.
Undo any decision with `git revert --no-edit <commit>` from the history
entry. No harness deny rules are installed for these commands.
The objectives review is the same flow with `"kind": "review"` and its log
under `Metadata/review/`.

MCP equivalents: `lexicon_triage_queue`, `lexicon_triage_submit`,
`lexicon_triage_pending`. There are no approve or reject tools.
