# Objectives

See [Architecture](../ARCHITECTURE.md) for module boundaries and interfaces.

Objectives record what you are trying to make true, by when — intent with a finish line, kept apart from what is already true.

The [memory model](MEMORY_MODEL.md) covers the descriptive tiers: you collect into `Sources/`, agents distill `Evidence/` and propose `Synthesis/`, and you approve. Objectives and Direction sit at the top of that stack as the reviewed pair: the objectives review re-reads them against new evidence, proposes revisions, and you approve each change. This page covers the review ritual, the objective schema, the Direction file sections, and the membership test that sorts durable intent into its home.

## The review is a triage variant

At each review, read `Synthesis/Objectives.md`, the relevant `Synthesis/Direction/<area>.md` notes, and the new evidence since the last review. Summarize progress, then propose revisions or retirements as a triage plan with `"kind": "review"`:

```json
{
  "plan_id": "review-2026-49",
  "area": "acme",
  "kind": "review",
  "sources": [],
  "operations": [
    {
      "id": "op-obj-1",
      "type": "objectives_edit",
      "summary": "retire the shipped pilot objective",
      "sources": [],
      "target": "Synthesis/Objectives.md",
      "expected_revision": "<revision of the file you read>",
      "content": "<full replacement text>"
    }
  ],
  "unresolved": []
}
```

Submit and approve exactly like a triage plan:

```bash
lexicon triage submit review-2026-49.json
lexicon triage pending
lexicon triage approve op-obj-1
```

Edits to `Synthesis/Objectives.md` classify as `objectives_edit` and edits to `Synthesis/Direction/<area>.md` as `direction_edit`; both default to `require_approval`, so the review proposes and you dispose. Decisions apply immediately for any actor and are audited in git history (`lexicon triage history`); no harness deny rules are installed. The agent records each review in `Metadata/review/YYYY-Www.md` by ISO week, with linked evidence, your decisions, and any pending approval IDs.

Review never writes `Sources/`, `Evidence/`, or area `Synthesis/`; triage never writes Direction or Objectives. Candidates flow one way: triage stages `## Direction candidates` lines in area synthesis notes, and the review promotes or rejects each one.

## The objective schema

Objectives live flat in `Synthesis/Objectives.md` under `## Active`, with the area as a field rather than a heading. The heading states the outcome, not the activity. Six fields, all required — `lexicon lint` errors on a missing one:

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

- At most the objectives cap ([lint] `objectives_cap`, default 5) across all areas, not per area. At cap, a new objective requires a retirement first.
- Exactly one `[WIG]` while any objective is active.
- The area names an existing `Synthesis/Direction/<area>.md`.
- Every `Evidence:` path exists on disk — a dead path would make the review's evidence step silently empty.

> Note: `[WIG]` marks the single most important objective right now — the one that matters more than the rest.

## Direction file sections

Each `Synthesis/Direction/<area>.md` note carries exactly three `## ` sections:

- `## Purpose` — why this area exists, in a few lines.
- `## Principles` — lines that cannot be failed but must not be compromised.
- `## Standards` — lines with a quality bar the work must clear.

Principles and standards are one line each, ID'd (`P` for principles, `S` for standards) and dated with provenance:

```markdown
- P1 — Pilot with a signed scope before building — (adopted 2026-11-20 — [[log]])
```

The note fits the direction cap ([lint] `direction_cap`, default 60 lines) and stamps `direction_updated:` in frontmatter. Promoting an item at cap means retiring another. Runnable procedures too big for one line live in `Synthesis/Direction/Lenses/`, each lens carrying `## When to run this`, `## Process`, and `## Failure-mode guards` under the lens cap ([lint] `lens_cap`, default 220 lines); a one-line Standard points at the lens.

## The membership test

Where does a durable thing belong?

> No finish line, can't be failed → **Principle** (`Synthesis/Direction/<area>.md`)
> No finish line, but has a quality bar → **Standard** (`Synthesis/Direction/<area>.md`)
> Has a date and can be missed → **Objective** (`Synthesis/Objectives.md`)
> Has a deliverable → it's a **Project** — it does not live in this vault
> Runnable procedure, no finish line, too big for one line → **Lens** (`Synthesis/Direction/Lenses/`), pointed at by a Standard

The test applies wherever the wrong thing gets added: objectives that are really principles move to Direction, and direction items that grow a finish line move to Objectives. On a first review, expect most retirements to be reclassifications — sorting a previously unsorted list into the test's buckets is the normal outcome of running the test for the first time.
