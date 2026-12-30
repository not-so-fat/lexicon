# Weekly review

Interactive weekly session across all areas:
re-anchor → evidence → status → retire → route → log.
Memory and meeting notes are read-only here. The review proposes
changes to `Synthesis/Direction/<area>.md`,
`Synthesis/Objectives.md`, and `Synthesis/Objectives.evidence.md`
through a triage plan with `"kind": "review"`, and each change
awaits a triage decision (any actor may approve or reject it).

## What review is / is not

| Yes | No |
|-----|-----|
| Read `Synthesis/Objectives.md` and `Synthesis/Direction/<area>.md` | Editing `Sources/`, `Evidence/`, or area `Synthesis/` |
| Propose `moving` / `stalled` / `drifting` per objective | Producing a numeric score of any kind |
| Retire objectives; append to `Synthesis/Objectives.evidence.md` | Opening an objective without `Done when` and `Obstacle` |
| Promote or reject `## Direction candidates` staged by triage in `Synthesis/<area>.md`; promote iterated lens drafts | Producing tier-3 items without provenance (`adopted` date + source) |
| Edit `Synthesis/Direction/<area>.md` when a principle or standard changes | Triaging the Ideas queue (use `triage_area`) |

Hard boundary: review never writes `Sources/`, `Evidence/`, or area
`Synthesis/`. Triage never writes `Synthesis/Objectives.md`,
`Synthesis/Objectives.evidence.md`, or `Synthesis/Direction/**`.

## Objective schema (all six fields required)

Objectives live flat in `Synthesis/Objectives.md` under `## Active`,
with the area as a field rather than a heading:

```markdown
### [WIG] Ship the pilot
- **Area:** acme
- **By:** 2027-01-01
- **Done when:** pilot signed off
- **Obstacle:** review slips
- **Evidence:** Evidence/acme/log.md
- **Opened:** 2026-11-01
```

Rules, enforced by `lexicon lint`:

- At most the objectives cap ([lint] `objectives_cap`, default 5)
  across all areas, not per area. At cap, a new objective requires a
  retirement first.
- Exactly one `[WIG]` while any objective is active.
- The area names an existing `Synthesis/Direction/<area>.md`.
- Every `Evidence:` path exists on disk — a dead path would make the
  evidence step silently empty.

Direction files carry exactly `## Purpose`, `## Principles`, and
`## Standards`, with one-line ID'd dated items
(`- P1 — <one line> — (adopted YYYY-MM-DD — [[source]])`), a
`direction_updated:` stamp, and the direction cap ([lint]
`direction_cap`, default 60 lines). Runnable procedures live in
`Synthesis/Direction/Lenses/` (start one from
`lexicon template lens`); a one-line Standard points at the lens.

Membership test:

> No finish line, can't be failed → **Principle**
> (`Synthesis/Direction/<area>.md`)
> No finish line, but has a quality bar → **Standard**
> (`Synthesis/Direction/<area>.md`)
> Has a date and can be missed → **Objective**
> (`Synthesis/Objectives.md`)
> Has a deliverable → it's a **Project** — it does not live in this vault
> Runnable procedure, no finish line, too big for one line → **Lens**
> (`Synthesis/Direction/Lenses/`), pointed at by a Standard

## Steps

### 1. Queue

There is no separate review-queue script in this engine. Read
`Synthesis/Objectives.md`, the relevant
`Synthesis/Direction/<area>.md` notes, and the new evidence since the
last review:

```bash
lexicon read Synthesis/Objectives.md
lexicon read Synthesis/Direction/acme.md
lexicon search "pilot decision" --area acme
lexicon triage queue
```

Note the cap and WIG state, per-objective horizon and evidence
staleness, the past-horizon list, and areas with no objective.

### 2. Re-anchor

For each objective, restate the outcome and its obstacle before
reading any evidence. Ordering matters: naming the expected failure
first means the evidence gets read against it rather than for
confirmation. On a first session with no `Obstacle` yet, author one
per objective from whatever context exists (a prior rationale field,
notes, a conversation) rather than asking cold — and never mistake a
`Why now` for an obstacle. An obstacle is the specific thing most
likely to make it drift.

### 3. Evidence

For each objective, report what happened since the last review,
reading only the paths in its `Evidence:` field. State what was
found. Do not judge yet.

### 4. Status

Propose one of `moving` / `stalled` / `drifting` per objective. Where
`drifting` is proposed, name which mechanism it resembles:

| Mechanism | Looks like |
|---|---|
| Context exhaustion | the week filled; the original intent faded |
| Pattern-matching override | reactive work won over the stated objective |
| Inherited drift | absorbed someone else's priorities |
| Value conflict | the objective opposes something held more strongly |
| Subgoal displacement | an intermediate goal is being optimized at the parent's expense |

Wait for the user. They accept or edit. The verdict is theirs — an
agent assessing whether a week served its objectives fails in the
same directions as the agent that helped run the week.

### 5. Retire

Objectives that are achieved, past horizon, or turn out not to belong
here at all (see step 6) leave `## Active`, and one dated line per
retirement is appended to `Synthesis/Objectives.evidence.md`:

```markdown
- YYYY-MM-DD — <title> — **Outcome:** achieved | missed | withdrawn | reclassified — <one line> — Area: <area>, opened YYYY-MM-DD
```

Use `reclassified` when the item was never an objective — it belongs
under a Principle, a Standard, a project tracker, or a task list
instead. `withdrawn` stays for the case where it genuinely was an
objective and the decision is simply to stop pursuing it. On a first
session, expect most retirements to be `reclassified`, not `achieved`
or `missed` — the membership test is what does that sorting, and
running it for the first time against an unsorted list is the normal
case, not a sign the prior list was wrong.

At cap, no new objective opens without either a retirement or an
explicit reaffirmation of all current ones. Say this out loud when
the user proposes a new objective at cap.

Before ending the session, stamp `Synthesis/Objectives.md` frontmatter
with today's date: `reviewed:` always (the file was read end-to-end
this session regardless of whether anything changed), and
`objectives_updated:` only if `## Active` actually changed.

### 6. Route (each change needs a triage decision)

Out of Objectives — anything that turned out not to be an objective
goes where it belongs, with the matching `reclassified` line from
step 5. Routing out is a retirement, not a silent deletion:

- No finish line, can't be failed → `## Principles` in
  `Synthesis/Direction/<area>.md`.
- No finish line, has a quality bar → `## Standards` in
  `Synthesis/Direction/<area>.md`.
- Runnable procedure, too big for one line →
  `Synthesis/Direction/Lenses/<name>.md` (promote the iterated draft
  from `Sources/Ideas/`; a one-line Standard points at it; retire the
  superseded drafts).
- Has a deliverable → it's a project; it leaves the vault (Linear,
  repo, task list).

Into tier 3 — read `## Direction candidates` in each
`Synthesis/<area>.md`; promote accepted items as one-line ID'd
entries `(adopted YYYY-MM-DD — [[source]])`, reject the rest (tell
triage via the review log). Direction files stay under their cap —
promoting at cap means retiring another item.

### 7. Direction health

For each file the queue flags for reaffirm (`direction_updated:`
older than 60 days): re-read its Principles/Standards with the user;
each item is reaffirmed, amended, or retired; restamp
`direction_updated:`. Only flagged files — unflagged files cost
nothing this session.

### 8. Submit as a review plan

Edits to `Synthesis/Objectives.md` and
`Synthesis/Objectives.evidence.md` classify as `objectives_edit` and
edits to `Synthesis/Direction/<area>.md` as `direction_edit`; both
default to `require_approval`, so the review proposes and a decision
disposes:

```bash
lexicon triage submit review-2026-49.json
lexicon triage pending
```

The plan carries `"kind": "review"`, `sources` (often `[]`), and
typed operations with stable IDs, `expected_revision` values read
just now, and full replacement `content` for the edited notes. Review
the pending diffs and run `lexicon triage approve` /
`lexicon triage reject` — any actor (owner, leader, or worker) may
take either decision; each applies immediately and is recorded in
`triage history`.

### 9. Log

`lexicon triage submit` writes the review log atomically to
`Metadata/review/YYYY-Www.md` by ISO week and returns its `log_path`.
The log is engine-owned: the agent never writes it directly, and
triage decisions append their own lines. Report the returned
`log_path` and its contents: status per objective, retirements with
outcomes, what was routed out, the WIG for the coming week, linked
evidence, decisions, and any pending approval IDs.

### 10. Verify (scoped lint gate)

```bash
lexicon lint Synthesis/Objectives.md Synthesis/Objectives.evidence.md Synthesis/Direction/acme.md
lexicon lint
```

Fail the session only on an error or warning whose path is
`Synthesis/Objectives.md`, `Synthesis/Objectives.evidence.md`, or
starts with `Synthesis/Direction/`. A vault can carry pre-existing
lint debt elsewhere — fix what the scoped filter flags (a sixth
objective, two WIGs, a missing `Obstacle:`, a disallowed section)
before reporting; leave unrelated debt for whatever owns general
vault hygiene.

### 11. Report

Run `lexicon index` so files this session wrote are visible to vault
search, then report: what changed, what was retired, what remains,
the named WIG, pending IDs awaiting a decision, and the lint result.

## Triage decisions

- `direction_edit` and `objectives_edit` default to
  `require_approval`. Approval applies the proposal to the target's
  current content, preserving intervening edits.
- Triage decisions (`lexicon triage approve`, `reject`, `withdraw`)
  apply immediately for any actor. `--owner-quote`, `--source`, and
  `--note` are recorded exactly as supplied in the audit trail
  (`lexicon triage history` shows time, actor, action, metadata, and
  the resulting vault commit); undo a decision with
  `git revert --no-edit <commit>`. There are no approve or reject MCP
  tools.
- No harness deny rules are installed for triage decisions
  (`lexicon setup --fix-deny` / `lexicon doctor --fix` remove legacy
  rules if an older install left any).

## Do not

- Produce a score, a percentage, or a rating.
- Write to `Sources/`, `Evidence/`, or area `Synthesis/`.
- Open an objective missing `Done when` or `Obstacle`.
- Open a sixth objective. Retire first.
- Treat a `Done when` as a metric — it is a recognition condition.
- End with an unresolved error or warning under
  `Synthesis/Objectives.md`, `Synthesis/Objectives.evidence.md`, or
  `Synthesis/Direction/**`.

## Error handling

- No `Synthesis/Objectives.md` — offer to scaffold it
  (`lexicon init` seeds it for new vaults), then run the session as a
  first authoring pass.
- Cap breached on entry — surface it before anything else; the
  session's first job is getting back under the cap.
- Area with no objectives — normal. An area governed only by Standards
  for a cycle is correct, not a gap. Say so rather than proposing one
  to fill the hole.
- No evidence found for an objective — report it plainly. Absence of
  evidence is itself the strongest drift-by-omission signal.

## MCP equivalents

`lexicon_triage_queue`, `lexicon_triage_submit`,
`lexicon_triage_pending`, `lexicon_read`, `lexicon_search`,
`lexicon_lint`, `lexicon_index`. This guide itself is
`lexicon_guide` / prompt `weekly_review`.
