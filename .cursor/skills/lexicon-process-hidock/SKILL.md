---
name: lexicon-process-hidock
description: Use when the user says "process my HiDock meetings", plugs in a HiDock device, or asks about pending HiDock transcripts.
---

# Process HiDock meetings

Sync from device, transcribe, summarize each **pending** transcript, optionally distill.

Selection is **not date-based** — use transcripts that have no meeting note yet.

## Prerequisites

- **hinotes_organizer** (separate repo) — install per `docs/SETUP.md` § HiDock:
  - `output.dir` → a directory **outside** the vault (absolute path); the plugin reads it and captures into the vault
  - `markdown.save_segments_json: false` (skip the `.segments.json` sidecar + `segments_file:` frontmatter)
  - **Multi-language meetings:** constrain language detection rather than hardcoding — e.g. `transcription.language_detection_options.expected_languages: [en, ja]` + `fallback_language: en` + `language_confidence_threshold: 0.7`. Bare auto-detect can mis-detect the language; hardcoding one language breaks meetings held in the other.
  - `secrets.assemblyai_api_key` set
- One-host flow needs `HIDOCK_ORGANIZER_ROOT=/path/to/hinotes_organizer` in the environment (see `plugins/hidock/README.md`)
- Run `python scripts/verify_setup.py` — HiDock section should be OK before first fetch

## Steps

1. **Init** — `python scripts/lexicon_init.py` (safe to re-run).

2. **Fetch** — Device plugged in, HiNotes/Chrome closed. One-host flow:
   ```bash
   python3 plugins/hidock/lexicon_hidock.py run
   ```
   Use `--limit N` when testing. Re-run anytime; the engine dedupes already-captured recordings.
   Two-host flow (device host and vault host differ): on the device host run `export --organizer-output DIR --out DIR`, move the record directory to the vault host, then run `capture-dir DIR` there. See `plugins/hidock/README.md`.

3. **List pending** — Transcripts without a meeting note, via the triage queue (`lexicon triage queue`). The old per-vendor pending script is retired.
   A transcript is **not** pending once any `Sources/Meetings/**/*.md` references it (wikilink to `Sources/Transcripts/hidock/...` or frontmatter `hidock_signature:`).

4. **Summarize** — For each pending file:
   - Read transcript under `Sources/Transcripts/hidock/`.
   - **Area:** infer from content + `Metadata/area_registry.md` (HiDock transcripts have no `area` field). Ask if unclear.
   - Create `Sources/Meetings/<Area>/YYYY-MM-DD [Title].md` per `.cursor/rules/summarize.mdc`.
   - Set meeting note `source: HiDock` and `hidock_signature: <stable_id>` from transcript frontmatter (the recording signature).
   - **Transcript Link:** wikilink to source file (basename without `.md` is enough).
   - **Speaker labels** — After attributions are clear (from dialogue: names spoken, roles, meeting note participants), **write back to the source transcript** per summarize rule (replace `Speaker N:` with `Full Name:`, add `participants:` to frontmatter). Skip write-back only if still uncertain — then leave a Context note on the meeting note.
   - Skip if a meeting note already references this transcript.

5. **Distill** — For each new meeting note (when user wants full pipeline):
   - Apply `.cursor/rules/distill.mdc` — evidence only, under `Evidence/<area>/`.
   - Fill `# Distilled` on the meeting note; lint touched files (`lint_vault.py --files`).

6. **Report** — Organizer run result, pending count before/after, notes created, evidence appended.

## Error handling

- **HIDOCK_ORGANIZER_ROOT / config missing** — Relay stderr; point to `plugins/hidock/README.md` and `docs/SETUP.md` § HiDock.
- **USB locked** — Close HiNotes/Chrome, replug device.
- **USB sync reports 0 new but device has files** — Re-run with device plugged in, HiNotes closed; if still stuck, run organizer `pipeline.py list` directly with full USB access.
- **Transcript in wrong language** — Check organizer `config.yaml` has `language_detection_options` + `language_confidence_threshold` (see Prerequisites); re-transcribe via hinotes_organizer if audio is still cached.
- **No pending after fetch** — Normal. Say "No new HiDock transcripts to summarize."
- **Multiple areas on one device** — Expected; assign area per transcript at summarize time.

## Related

- Single transcript: **lexicon-summarize** skill.
- Fireflies (date + account): **lexicon-process** skill — separate workflow.
