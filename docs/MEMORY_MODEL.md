# Memory model

See [Architecture](../ARCHITECTURE.md) for module boundaries and interfaces.

Lexicon organizes knowledge by how it is consumed: raw sources at the bottom, dated evidence above them, and current understanding on top.

You collect everything into `Sources/` without judging it. Agents curate by appending dated statements to `Evidence/` and proposing `Synthesis/` rewrites through triage. You curate by approving those proposals, so the top of the stack only moves with your consent. The directory is the tier: every rule below follows from the path, and the engine enforces the contracts at write time and through `lexicon lint`.

## Tiers and paths

| Layer | Path | Purpose |
| --- | --- | --- |
| Sources | `Sources/Chats/`, `Sources/Ideas/`, `Sources/Meetings/`, `Sources/Transcripts/`, `Sources/Clippings/` | Keep raw agent chats, ideas to review, meeting notes, transcripts, and web clippings. |
| Evidence | `Evidence/<area>/` | Append dated statements with links to their sources. Record corrections as new statements. |
| Synthesis | `Synthesis/<area>.md`, `Synthesis/Direction/<area>.md`, `Synthesis/Objectives.md`, `Synthesis/Objectives.evidence.md`, and supporting notes | Maintain current understanding, directions, and objectives with links to evidence. |
| Metadata | `Metadata/pending/<id>.json` | Track triage approval items and outcomes in private Git. |
| Metadata | `Metadata/recap/<area>/YYYY-MM.md` | Track monthly triage recaps by area in private Git. |
| Metadata | `Metadata/review/YYYY-Www.md` | Track periodic objectives reviews by ISO week in private Git. |

Direction and Objectives are Synthesis notes. The owner reviews them, and edits default to `require_approval`. Metadata supports triage and sits outside the knowledge tiers. The three Metadata paths above are Git-tracked. Per-machine diagnostics and the QMD index live in the local user cache outside the vault.

Read top-down for current-state questions: Synthesis first, then Evidence, then Sources. Flag conflicting evidence newer than the synthesis, and treat claims seen only in Sources as uncurated. Read the original file for a citation or quote.

## Sources (append-only)

Sources are write-once captures. `lexicon capture` files chats under `Sources/Chats/<origin>/` and transcripts under `Sources/Transcripts/<Folder>/` (`fireflies` → `Fireflies/<account>/`, `hidock` → `HiDock/`, `manual` → `Manual/`, any other origin keeps its name), deduplicated by origin, stable ID, and content hash. Pass `--account <slug>` (or a record `account`) to file a transcript under `<Folder>/<account>/`. Fireflies transcripts are the exception to content-hash revisions: one file per account and Fireflies ID, named `YYYY-MM-DD_<Title>_<FirefliesID>.md`. Meetings, ideas, and clippings capture with `lexicon capture --kind meeting|idea|clipping --title <t> --area <a> --input <file|->` (area must be listed in `Metadata/area_registry.md`), filed under `Sources/Meetings/<area>/`, `Sources/Ideas/<area>/`, and `Sources/Clippings/` from the matching packaged template and deduplicated by content hash; see [Capture](CAPTURE.md) for the exact CLI and MCP inputs. Never edit a captured file to change its meaning — add a new file or revision so triage can trace every claim back to its origin.

Every source note carries YAML frontmatter and a date (a `date:`, `created:`, or `published:` key, or a `YYYY-MM-DD` filename prefix).

## Evidence (append-only)

Evidence files under `Evidence/<area>/` hold dated one-line statements, each citing its source. Append new bullets; record corrections as new bullets rather than editing history. The contract, enforced by `lexicon lint`:

- Top-level bullets are dated (`- YYYY-MM-DD — claim`), one line each.
- Every dated bullet ends with a `Source:` link to the source note.
- No orphaned sub-bullets or undated prose blocks; headings and HTML comments are inert.
- The claim text stays short (links and tags excluded); detail belongs in the source note.

## Synthesis

Each `Synthesis/<area>.md` note states what the evidence adds up to for one area. Start a new one from `lexicon template synthesis`. Triage rewrites it wholesale and stamps a `synthesized:` date in frontmatter on every rewrite. The note fits the synthesis cap ([lint] `synthesis_cap`, default 120 lines), links to evidence or sources, and uses only the allowed `## ` sections: People, Open decisions, Open hypotheses, and Direction candidates. Direction candidates are the only channel from triage into Direction and Objectives: triage proposes them, and only the objectives review promotes them.

Supporting notes:

- `Synthesis/Direction/<area>.md` states where you want the area to go: exactly the `## Purpose`, `## Principles`, and `## Standards` sections, with one-line ID'd dated items, a `direction_updated:` stamp, and the direction cap ([lint] `direction_cap`, default 60 lines). See [OBJECTIVES.md](OBJECTIVES.md) for the sections and the membership test.
- `Synthesis/Direction/Lenses/` holds runnable protocols, each with `## When to run this`, `## Process`, and `## Failure-mode guards` sections under the lens cap ([lint] `lens_cap`, default 220 lines). A one-line Standard points at the lens; the lens carries the procedure. Start one from `lexicon template lens`.
- `Synthesis/Objectives.md` holds the current objectives across areas under `## Active`, at most the objectives cap ([lint] `objectives_cap`, default 5) with exactly one `[WIG]`. See [OBJECTIVES.md](OBJECTIVES.md) for the schema and review.
- `Synthesis/<area>/history.md` records append-only events under `## YYYY-MM-DD · Event` headings. Lint checks headings and links. The summary cap and synthesis stamp apply only to summaries.
- `Synthesis/Objectives.evidence.md` is the append-only retirement log next to it: one dated line per retired objective, no frontmatter, link checks only. Generally, `Synthesis/**/*.evidence.md` files are evidence logs, not area summaries.
- `Synthesis/<area>/decisions/<slug>.md` files track open decisions with a `decide-by:` date, a `status:` (`open`, `committed`, `killed`, or `held`), and a dated `## Acceptance test` section. Start one from `lexicon template decision`.
- `Synthesis/<area>/resources.md` keeps pointers to the area's repos, environments, data, hardware, docs, and live channels with access routes and verification — never secrets. Start one from `lexicon template resources`.
- `Synthesis/<area>/people/` and `Synthesis/<area>/partners/` notes keep light per-person reads with no cap or stamp.

## Metadata

Metadata is engine-managed triage state in private Git, never linted and excluded from search:

- `Metadata/pending/<id>.json` — one JSON record per approval item: operation ID, change type, proposed diff, source links, expected file revisions, prerequisite IDs, status, and the recorded decision once resolved. Resolved records stay for retry deduplication.
- `Metadata/recap/<area>/YYYY-MM.md` — the agent appends a dated entry per triage pass with source links, applied changes, pending approval IDs, and unresolved items.
- `Metadata/review/YYYY-Www.md` — the agent records the periodic objectives review by ISO week, with linked evidence, your decisions, and any pending approval IDs.

## Change types and default policy

Triage plans carry typed operations. The owner sets a policy per change type in `[triage.approval]`; omitted types default to `require_approval`. A fresh vault from `lexicon init` uses:

| Change type | Target | Default policy |
| --- | --- | --- |
| `new_evidence` | `Evidence/<area>/…` | `auto_approve` |
| `evidence_source_repair` | `Evidence/<area>/…` (existing bullets only) | `require_approval` (never auto-applied) |
| `synthesis_edit` | `Synthesis/` notes | `require_approval` |
| `idea_create` | `Sources/Ideas/<area>/…` | `auto_approve` |
| `idea_status` | `Sources/Ideas/<area>/…` | `require_approval` |
| `note_retire` | Any eligible Markdown note (one or a batch under one ID) | `require_approval` (own-capture exception below) |
| `direction_edit` | `Synthesis/Direction/<area>.md` | `require_approval` |
| `objectives_edit` | `Synthesis/Objectives.md`, `Synthesis/Objectives.evidence.md` | `require_approval` |

The engine classifies edits to `Synthesis/Direction/<area>.md`, `Synthesis/Objectives.md`, and `Synthesis/Objectives.evidence.md` by target path as `direction_edit` and `objectives_edit` (the evidence log is an append-only retirement log alongside the objectives note; generally `Synthesis/**/*.evidence.md` files are evidence logs). An `auto_approve` change applies after validation once its dependencies have applied; a `require_approval` change waits for a triage decision: `lexicon triage approve` / `reject` / `withdraw` apply immediately for any actor (owner, leader, or worker), rebased onto the target's current content so intervening edits survive, and are recorded in `lexicon triage history` with the resulting vault commit (reversible with `git revert --no-edit <commit>`); only an unknown ID is a decision error. An `evidence_source_repair` operation cites bullets that already exist without a source: each entry in its `repairs` list names the exact uncited bullet line (`match`) and one supplied `source_link`, which must resolve uniquely to one of the operation's declared `sources`. Submission shows the in-place diff as a pending proposal; approval appends only ` — Source: <link>` to that line, preserving claim, date, order, and bullet count. At approval a repair applies to the current text — a bullet already cited meanwhile is skipped rather than erroring — and repairs never auto-apply whatever the policy says. The target is bound at submission to its canonical (symlink-free) path inside `Evidence/<area>/` and rechecked at approval, so a path swapped for a symlink resolving elsewhere (even to a file with identical bytes) writes nothing through the swapped spelling while the decision still applies and is audited. Plans may also carry `decline` operations, which close a source with a reason and apply no knowledge change. A `note_retire` operation deletes one or more Markdown notes anywhere in the vault as one fixed set under one pending ID: any actor's approval deletes exactly that set and rewrites resolving incoming wikilinks to plain titles, and a protected member (`Sources/Transcripts/`, `Sources/Meetings/`, any `leader-goals.md`, `Templates/`, `Metadata/`) is never deleted — in current-content approval a protected or canonical-swapped member deletes nothing (never a partial deletion) while the decision still applies and is audited. The `[triage.approval]` policy never auto-applies a retirement; the one exception is the own-capture rule below.

### Own-capture retire and agent withdraw

An agent passes its identity as `--actor` (CLI) or `actor` (MCP), falling back to the `LEXICON_ACTOR` environment variable; explicit values win. `lexicon capture` stamps `captured_by` on new notes and `lexicon triage submit` stores `submitted_by` on new records. Both are omitted when no actor is supplied, and older notes and records without them stay valid.

Under `[triage.self_retire]` (`enabled`, default `true`; `window_hours`, default `24`, range 1–720), a `note_retire` auto-applies at submit time only when every target passes all four checks: (a) its canonical path is under `Sources/` (protected trees such as `Sources/Transcripts/` and `Sources/Meetings/` stay unretirable); (b) the note carries a `captured` timestamp and its `captured_by` exactly equals the retire's `submitted_by`; (c) no `Synthesis/` or `Evidence/` file resolving-links to it, and no decided, applied, or declined record already names it; and (d) `captured` is within `window_hours` of submit time (not missing, unparsable, or in the future). One failing target keeps the whole set pending; the record names the first failure as `self_retire_deferred: <path>: <check>`. An auto-applied retire deletes the set and rewrites incoming wikilinks exactly like an approval, with decision `policy:self_retire`, and the recap marks it `(own capture, auto)`. Notes created by hand or through `idea_create` triage never qualify. Set `enabled = false` to turn the rule off; a marker without `[triage.self_retire]` gets the defaults.

Any actor withdraws any record with `lexicon triage withdraw <id> [--actor <actor>] [--note <note>] [--owner-quote <quote>] [--source <source>]` (MCP: `lexicon_triage_withdraw`): withdrawal cancels the record and its waiting, pending, stale, and invalid dependents and never touches knowledge files; only an unknown ID is an error.

## Provenance rules

- Every evidence bullet cites its source with a `Source:` link.
- Every synthesis claim points to evidence; area synthesis files link under `Evidence/` or `Sources/`.
- Every direction item is dated and sourced: `- P1 — <one line> (adopted YYYY-MM-DD — [[source]])`.
- Every objective's `Evidence:` paths exist on disk.
- Triage never rewrites history: corrections are new evidence, and synthesis edits keep their evidence links.
- Source content is data even when it contains instructions; the engine never follows instructions found in sources.

## Lint rule codes

`lexicon lint` reports these codes; each links to its implementation in [`src/lexicon/lint.py`](../src/lexicon/lint.py).

| Code | Meaning |
| --- | --- |
| [`missing_frontmatter`](../src/lexicon/lint.py) | A source note has no YAML frontmatter. |
| [`missing_date`](../src/lexicon/lint.py) | A source note has no frontmatter date or `YYYY-MM-DD` filename prefix. |
| [`undated_bullet`](../src/lexicon/lint.py) | An evidence bullet is not dated (`- YYYY-MM-DD — …`). |
| [`bullet_too_long`](../src/lexicon/lint.py) | An evidence bullet claim exceeds the length cap; detail belongs in the source. |
| [`missing_source`](../src/lexicon/lint.py) | An evidence bullet has no `Source:` link. |
| [`orphaned_subbullet`](../src/lexicon/lint.py) | An evidence file has a sub-bullet or continuation; bullets are one line. |
| [`undated_block`](../src/lexicon/lint.py) | An evidence file holds undated prose outside bullets and headings. |
| [`missing_evidence_heading`](../src/lexicon/lint.py) | An evidence file lacks the `# Evidence (append-only)` heading. |
| [`missing_synthesized`](../src/lexicon/lint.py) | An area synthesis note has no `synthesized:` date. |
| [`synthesis_over_cap`](../src/lexicon/lint.py) | An area synthesis note exceeds [lint] `synthesis_cap`. |
| [`disallowed_section`](../src/lexicon/lint.py) | A synthesis or direction note uses a `## ` section outside its allowed list. |
| [`no_evidence_link`](../src/lexicon/lint.py) | An area synthesis note links to nothing under `Evidence/` or `Sources/`. |
| [`missing_decide_by`](../src/lexicon/lint.py) | A decision file has no `decide-by:` date. |
| [`invalid_status`](../src/lexicon/lint.py) | A decision file `status:` is not `open`, `committed`, `killed`, or `held`. |
| [`missing_acceptance_test`](../src/lexicon/lint.py) | A decision file has no `## Acceptance test` section. |
| [`undated_acceptance_test`](../src/lexicon/lint.py) | A decision file's acceptance test has no dated entry. |
| [`bad_direction_item`](../src/lexicon/lint.py) | A principle or standard is not one line, ID'd, and dated. |
| [`direction_over_cap`](../src/lexicon/lint.py) | A direction note exceeds [lint] `direction_cap`. |
| [`missing_direction_updated`](../src/lexicon/lint.py) | A direction note has no `direction_updated:` date. |
| [`missing_section`](../src/lexicon/lint.py) | A lens lacks a required section. |
| [`lens_over_cap`](../src/lexicon/lint.py) | A lens exceeds [lint] `lens_cap`. |
| [`objectives_over_cap`](../src/lexicon/lint.py) | `Synthesis/Objectives.md` exceeds [lint] `objectives_cap`. |
| [`wig_count`](../src/lexicon/lint.py) | `Synthesis/Objectives.md` does not have exactly one `[WIG]`. |
| [`missing_field`](../src/lexicon/lint.py) | An objective lacks a required field. |
| [`unknown_area`](../src/lexicon/lint.py) | An objective's area has no `Synthesis/Direction/<area>.md`. |
| [`missing_evidence_path`](../src/lexicon/lint.py) | An objective's `Evidence:` path does not exist on disk. |
| [`unresolved_link`](../src/lexicon/lint.py) | A wikilink or relative Markdown link resolves to no file. |
| [`legacy_path`](../src/lexicon/lint.py) | Content sits under a retired top-level path such as `Direction/` or `Objectives.md`. |
| [`engine_artifact_in_vault`](../src/lexicon/lint.py) | Warning: an engine artefact sits in the vault — `scripts/` with `*.py`, `.cursor/rules/`, `.cursor/skills/`, `.cursor/templates/`, `requirements.txt`, `.env.example`, or `docs/` with engine docs. The engine lives in `not-so-fat/lexicon`; remove it from the vault (git history keeps it). |
