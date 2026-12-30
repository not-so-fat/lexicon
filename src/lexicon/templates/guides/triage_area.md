# Triage an area

Interactive session for one area: recap → discuss → rewrite synthesis
→ clean Ideas. Meetings and Evidence are read-only context; triage
proposes synthesis and idea changes through
`lexicon triage submit` and the owner approves them via
`lexicon triage pending` / approve / reject.

## What triage is / is not

| Yes | No |
|-----|-----|
| Conversation: what happened, how you are doing, open problems | Processing or editing meeting notes (use `process_meeting`) |
| Rewrite `Synthesis/<area>.md` wholesale, stamp `synthesized:` | Distilling meetings from scratch (use `process_meeting`) |
| Open/update/close `Synthesis/<area>/decisions/<slug>.md` files | Editing `Synthesis/Direction/<area>.md`, `Synthesis/Objectives.md`, or `Synthesis/Objectives.evidence.md` (use `weekly_review`) |
| Stage `## Direction candidates` for review | Appending evidence, or compacting/deleting it — evidence is permanent |
| Promote / Retire / Keep Ideas and Clippings | Setting `triaged` on meetings |

Ideas disposition: Keep only if you will keep editing the idea file.
Otherwise Promote (capture in synthesis, then retire the idea) or
Retire. Lens drafts stay in Ideas until a review session promotes them.

This engine has only `Metadata/area_registry.md`. There are no
topic/tag/entity registries: use canonical spellings best-effort and
say so when a name is uncertain.

## Inputs

- **area** — required.
- **period** — optional. Default: since the `synthesized:` stamp or
  the last ~2 weeks — never all-time.

## Steps

### 1. Queue

```bash
lexicon triage queue --area <area>
lexicon --json triage queue --area <area>
```

Read: the previous triage recap, synthesis staleness, new evidence
since the stamp (including `Pending decision:` bullets), open
decisions plus overdue `decide-by`, recent meetings (context only),
the Ideas queue, and the usage summary. Use `--json` for the source
and file revisions the plan must cite.

### 2. Recap (conversation)

Narrate from recent meetings plus evidence since the stamp plus the
previous synthesis. Discuss open problems. Run the decision-state
conflict check: flag work that contradicts an open decision's
acceptance test with no dated Veto/Direction/Scope update on file.
Wait for user input before any writes.

### 3. Rewrite synthesis (propose → approve → write)

Rewrite `Synthesis/<area>.md` wholesale through a triage plan
(`synthesis_edit`, which defaults to `require_approval`):

- `# Current synthesis` — capped narrative, cited to
  `[[evidence]]` or `[[sources]]`.
- `## People` — short current reads for who matters now.
- `## Open decisions` — index only (state lives in
  `Synthesis/<area>/decisions/<slug>.md`); promote pending bullets,
  and open a decision file for each consequential one with a
  `decide-by:` date and a dated `## Acceptance test`.
- `## Open hypotheses` — dated, still-testing lines with sources.
- `## Direction candidates` — the only channel into Direction and
  Objectives: one line per candidate principle/standard/objective/lens
  with date and `Evidence: [[…]]`. Review promotes or rejects them.

Stamp `synthesized: YYYY-MM-DD` in frontmatter. A stale flag or an
overdue `decide-by` must not survive the session unaddressed — act or
explicitly defer with the user.

Start a first synthesis from `lexicon template synthesis` and a first
decision from `lexicon template decision`. The note fits the synthesis
cap ([lint] `synthesis_cap`, default 120 lines) and uses only the
allowed `## ` sections.

Never rewrite the synthesis without user approval of the proposed
content. Submit, then surface the pending item:

```bash
lexicon triage submit plan.json
lexicon triage pending --area <area>
```

### 4. Ideas queue

Propose Promote / Keep / Skip / Retire per idea (cluster when
possible). The user approves first. In this engine, idea changes go
through the plan: `idea_create` (defaults to `auto_approve`) for new
hypotheses worth revisiting, `idea_status` (defaults to
`require_approval`) for status changes, and `decline` to close a
source with a reason and no knowledge change. Skip gets no marker;
Retire closes the idea. To retire obsolete notes anywhere in the
vault (not just ideas), propose `note_retire` with a `target` and
`expected_revision`, or a batch `targets` list with aligned
`expected_revisions`, under one pending ID for owner approval.

### 5. Log

`lexicon triage submit` writes the pass log atomically to
`Metadata/recap/<area>/YYYY-MM.md` and returns its `log_path`. The
log is engine-owned: the agent never writes it directly, and owner
decisions append their own lines. Report the returned `log_path` and
its contents: recap, synthesis changes, decisions touched, ideas
processed and remaining, candidates staged, pending approval IDs,
unresolved items, and carry-forward.

### 6. Lint gate

```bash
lexicon lint Synthesis/<area>.md <decision files touched>
lexicon lint
```

Fix errors before finishing.

### 7. Report

Synthesis rewritten (what changed), decision files touched, ideas
processed / remaining, candidates staged for the next review, pending
IDs awaiting the owner, and the suggested next kick.

## Owner approval boundary

- `new_evidence` and `idea_create` default to `auto_approve`;
  `synthesis_edit`, `idea_status`, `direction_edit`, and
  `objectives_edit` default to `require_approval` (omitted types also
  default to `require_approval`). To cite an existing uncited Evidence
  bullet, submit `evidence_source_repair` (exact `match` line plus one
  `source_link` resolving to a declared source); it always waits for
  owner approval and adds only the missing `Source:` suffix in place.
  Its target must resolve (symlink-free) inside `Evidence/<area>/`,
  bound at submission and rechecked at approval.
  Approval revalidates the proposed
  revision before writing; a stale proposal returns to the agent for
  revision and fresh approval.
- Agents never decide approval. Surface waiting items with IDs, summaries,
  and diffs and wait for the owner. Before relaying a chat reply, record the
  ask on each pending record — `lexicon triage ask <id>... --recommend
  approve|reject` — with Lexicon's clock, your recommendation, and your
  actor; `lexicon triage queue` and `lexicon triage pending` show it. A
  direct owner CLI decision remains
  interactive through `lexicon triage approve` or `lexicon triage reject`.
  When the owner replies in chat, the agent may relay the exact quote with a
  channel-written record: `lexicon triage --owner-quote "<verbatim owner
  words>" --source 'claude-transcript:<path>#<uuid>' approve <id>` or the
  equivalent `huddo:<room>/<message-id>` source. Lexicon accepts only user-role
  transcript text plus a human mid-turn queued message (referenced by its
  attachment entry `uuid`), and requires the authenticated Huddo sender to
  match the configured owner. Lexicon refuses a source-verified
  `approve`/`reject` when the record has no recorded ask
  (`owner_ask_missing`) or when the verified message is not later than
  the ask (`owner_reply_before_ask`); a new revision of a proposal
  clears its ask and needs a fresh one. The signed one-time evidence
  supplied via a `--channel` attestation remains an optional stronger
  mode.
  Lexicon rejects plain
  quote text, assistant/tool content, non-owner Huddo senders, wrong/replayed
  evidence, or evidence bound to another item or action. There are no approve
  or reject MCP tools.
- In harness permissions, deny agents
  `lexicon triage approve|reject` (`lexicon setup --fix-deny` or
  `lexicon doctor --fix` installs those rules).

## Do not

- Edit meeting files, append evidence, or delete evidence.
- Rewrite the synthesis without user approval of the proposed content.
- Edit `Synthesis/Direction/**`, `Synthesis/Objectives.md`, or
  `Synthesis/Objectives.evidence.md` — stage candidates instead.
- Process hundreds of ideas in one session without clustering.

## Error handling

- Unknown area — list `Sources/Meetings/*/` and `Sources/Ideas/*/`;
  ask. Capture areas must additionally be registered in
  `Metadata/area_registry.md`.
- Empty Ideas queue — OK; triage can be recap plus synthesis only.
- No synthesis file yet — first triage for the area: create
  `Synthesis/<area>.md` from `lexicon template synthesis` and say so.

## MCP equivalents

`lexicon_triage_queue`, `lexicon_triage_submit`,
`lexicon_triage_pending`, `lexicon_read`, `lexicon_search`,
`lexicon_lint`. This guide itself is `lexicon_guide` / prompt
`triage_area`.
