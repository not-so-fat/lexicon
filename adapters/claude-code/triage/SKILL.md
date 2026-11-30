---
name: lexicon-triage
description: Process new vault sources or run the objectives review via triage
---

# Lexicon triage

Use when asked to triage, process new sources, or run the objectives review.
Run commands from the vault root. Never approve or reject as the agent.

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

Approval is owner-only on the CLI (`lexicon triage approve <id>` and
`lexicon triage reject <id>`); deny both to agents in harness permissions.
The objectives review is the same flow with `"kind": "review"` and its log
under `Metadata/review/`.

MCP equivalents: `lexicon_triage_queue`, `lexicon_triage_submit`,
`lexicon_triage_pending`. There are no approve or reject tools.
