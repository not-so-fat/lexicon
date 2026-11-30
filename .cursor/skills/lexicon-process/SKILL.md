---
name: lexicon-process
description: Use when the user says "process my Fireflies meetings", or names a date and Fireflies account to fetch and process.
---

# Process Fireflies meetings

Fetch transcripts for a date + account, summarize each, distill each.

## Inputs

- **date** — YYYY-MM-DD, "today", or "yesterday"
- **account** — matches the plugin credential suffix (e.g. personal, acme)

If either is missing, ask: "Which date and which account?"

## Steps

1. **Init** — `python scripts/lexicon_init.py` (safe to re-run).

2. **Fetch** — Resolve date, then run the Fireflies plugin:
   ```bash
   python3 plugins/fireflies/lexicon_fireflies.py fetch-date YYYY-MM-DD --account <account>
   ```
   - This step may be re-run during the day; it captures new transcripts into `Sources/Transcripts/fireflies/` (one file per transcript ID) and dedupes reruns through the engine.
   - Do **not** decide what to summarize based on file name prefixes.

3. **Select transcripts to summarize (by frontmatter date, not filename)**  
   For the requested `date`:
   - Because Fireflies stores timestamps in UTC and local time may differ, treat the requested date as a **local date** and search a **three-day window**: `date-1`, `date`, and `date+1` in frontmatter.
   - For each of these three dates, search `Sources/Transcripts/fireflies/` for files whose **frontmatter** contains:
   ```yaml
   created: "YYYY-MM-DD"
   ```
   - Filter to `area: <area>` (or ask the user which area if missing).
   - This selection is based **only on the `created:` field**, not on which `fetch-date` command produced the file or what date appears in the filename.  
   - This avoids missing meetings when a `fetch-date 2026-03-11` run captures a meeting created on `2026-03-10`, or when UTC vs local time causes a one-day shift.

   A simple way to find candidate files for this three-day window is to run `rg` for each date:
   ```bash
   rg '^created: "YYYY-MM-DD"' "Sources/Transcripts/fireflies/" --glob "*.md" --files-with-matches
   rg '^created: "YYYY-MM-DD_MINUS_1"' "Sources/Transcripts/fireflies/" --glob "*.md" --files-with-matches
   rg '^created: "YYYY-MM-DD_PLUS_1"' "Sources/Transcripts/fireflies/" --glob "*.md" --files-with-matches
   ```
   Then, for each matching file, read the frontmatter and confirm `area: <area>` before summarizing.

4. **Summarize** — For each matching transcript:
   - If a meeting note for `(area, date, title)` does **not** exist:
     - Create `Sources/Meetings/<Area>/YYYY-MM-DD [Title].md` following `.cursor/rules/summarize.mdc`.
   - If it already exists, only re-summarize when the user explicitly asks to refresh.

5. **Distill** — For each new meeting note:
   - Apply `.cursor/rules/distill.mdc` — **evidence only**, appended under `Evidence/<area>/`; never `Synthesis/`.
   - Fill the note's **# Distilled** section with links to updated files.
   - Lint what was touched: `python3 scripts/lint_vault.py --files <files>`; fix errors before moving on.

6. **Report** — Tell user: transcripts fetched, notes created, evidence appended (and lint clean). Remind that **triage** (interactive recap + Ideas queue) is a separate user-kicked step — not part of this batch run.

## Error handling

- **Missing key** — Plugin prints a clear message. Relay it and suggest checking the plugin config (`plugins/fireflies/README.md`).
- **No transcripts for that date** — Normal. Say "No meetings found" and stop.
- **Missing `area` in frontmatter** — Ask user which area to use for this run.
