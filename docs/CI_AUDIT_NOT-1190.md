# Lexicon CI audit (NOT-1190)

Audit date: 2026-12-24. Base revision audited: `3933ae921161cb84edb76182fb134574291aaf22`
(0.5.0, current `main` head). Scope: audit only — no workflow, production, or
test changes. No manual CI runs were started; all hosted timings come from
reading existing run/job records through the public GitHub API.

## Verdict

**Retain the current baseline. No matrix rotation is justified today.**

The PR/main split the brief proposed for lexicon already landed on 2026-12-03
(commit `185327f`, [#38](https://github.com/not-so-fat/lexicon/pull/38)):
PRs run one Python cell (3.11, Ubuntu) plus Ubuntu-only fresh install; `main`
keeps Python 3.11+3.12 and macOS+Ubuntu fresh install. Measured ready-PR
feedback is ~80s wall (median), far under the 4-minute ready target in the
2026-12-15 brief
(`~/leaders/personal/briefs/2026-12-15-ci-bloat-research-result.md`, lexicon
row, line 53). Rotating the macOS cell off ordinary `main` pushes would save
~42–60s of runner time per push and **zero median wall time**, because the
parallel engine-tests jobs dominate the wall clock. It would delay real-macOS
install signal for non-installer diffs from same-day to the next rotation.
That trade is not worth it at lexicon's current size and price (public repo,
standard hosted runners). The one material tail risk — macOS runner queue —
is documented below with a cheaper guard than rotation.

## Method and limits

- Fresh hosted samples: latest successful PR and `main` runs per workflow as
  of the base revision (2026-12-17), plus the brief's 2026-12-12 sample pair
  fetched job-by-job for a before/after comparison. Queue time below is
  `started_at − created_at` per job; "run" is `completed_at − started_at`.
  Timestamps are whole seconds, so ±1s applies.
- Distributions: the 25 most recent successful runs per workflow
  (engine-check: `total_count=162`; fresh-install: `93`), split by event.
- Controlled local experiments: scratch Python 3.12.3 venv in `$TMPDIR`
  (matches the 3.12 CI cell; there is no local 3.11 interpreter), clean
  `HOME`, and a local `install.sh` mirror. Local results are labelled where
  the sandbox host leaks (preinstalled `uv`/`qmd`, warm uv cache, no systemd
  user bus) make them non-comparable to a clean runner.
- The lexicon GitHub service on the bound deck was disconnected
  (OAuth token absent), so samples were read from the public API instead.
  No Linear service is bound on this deck; ticket text plus the local brief
  are the follow-up sources used.

## Before/after: equivalent jobs, queue separate

Baseline = the brief's sample pair (2026-12-12, head `0474cc8` PR /
`6a6a866` main). Fresh = latest samples at the base revision (2026-12-17,
PR head `28e3ee3` on `release/0.5.0`; main head `3933ae9` = base).

| Job | Sample | Queue | Run | Key step |
|---|---|---|---|---|
| PR tests (3.11) | [Dec 12](https://github.com/not-so-fat/lexicon/actions/runs/48941922556/job/150528699283) | 2s | 86s | engine tests 78s |
| PR tests (3.11) | [Dec 17](https://github.com/not-so-fat/lexicon/actions/runs/50172168645/job/154722790478) | 2s | 83s | engine tests 73s |
| Main tests (3.11) | [Dec 12](https://github.com/not-so-fat/lexicon/actions/runs/48942087258) | 1s | 53s | engine tests 48s |
| Main tests (3.11) | [Dec 17](https://github.com/not-so-fat/lexicon/actions/runs/50172452209) | 7s | 83s | engine tests 78s |
| Main tests (3.12) | [Dec 12](https://github.com/not-so-fat/lexicon/actions/runs/48942087258) | 2s | 79s | engine tests 71s |
| Main tests (3.12) | [Dec 17](https://github.com/not-so-fat/lexicon/actions/runs/50172452209) | 2s | 85s | engine tests 77s |
| PR build | Dec 12 / Dec 17 | 1–2s | 13s / 12s | build sdist+wheel 5s/4s; venv smoke 3s/3s |
| Main build | Dec 12 / Dec 17 | 1–2s | 12s / 13s | build 4s/4s; venv smoke 3s/4s |
| PR qmd | Dec 12 / Dec 17 | 1–2s | 22s / 27s | Install QMD 10s/14s; QMD tests 3s/4s |
| Main qmd | Dec 12 / Dec 17 | 1–6s | 24s / 21s | Install QMD 13s/10s; QMD tests 4s/4s |
| PR fresh install (Ubuntu) | [Dec 12](https://github.com/not-so-fat/lexicon/actions/runs/48941922506) | 2s | 25s | `install.sh` step 17s |
| PR fresh install (Ubuntu) | [Dec 17](https://github.com/not-so-fat/lexicon/actions/runs/50172168584/job/154722785110) | 2s | 25s | `install.sh` step 13s |
| Main fresh install (Ubuntu) | Dec 12 / Dec 17 | 1s / 7s | 30s / 28s | `install.sh` step 18s/17s |
| Main fresh install (macOS) | [Dec 12](https://github.com/not-so-fat/lexicon/actions/runs/48942087237/job/150529215667) | 2s | 42s | `install.sh` step 28s |
| Main fresh install (macOS) | [Dec 17](https://github.com/not-so-fat/lexicon/actions/runs/50172452088) | 2s | 55s | `install.sh` step 36s |
| Main fresh install (macOS), slow sample | [Dec 17 03:59Z](https://github.com/not-so-fat/lexicon/actions/runs/49972076729/job/154032544381) | **302s** | 60s | `install.sh` step 41s |

Reading: the same jobs cost the same within noise five days apart; the suite
grew (Dec 12 main 3.11 step was 48s vs 78s on Dec 17, but the Dec 17 PR step
was 73s — runner variance dominates any trend claim from two samples).
Ubuntu queue is consistently 1–7s. The only outlier anywhere is macOS queue:
302s in the detailed slow sample.

Distribution over the latest successful runs (wall = created→updated,
queue included):

| Workflow / event | n | Median wall | Range |
|---|---|---|---|
| engine-check PR | 12 | 78s | 60–97s |
| engine-check main | 13 | 91s | 82–105s |
| fresh-install PR | 13 | 32s | 25–53s |
| fresh-install main | 12 | 60s | 45–371s (9 runs ≤79s; 3 runs 345–371s) |

The main fresh-install bimodality is the macOS queue tail, not execution:
in the 363s-wall sample the Ubuntu cell finished in 28s (queue 1s) while the
macOS cell waited 302s for a runner and then ran 60s. Since the workflows run
in parallel, author/merge feedback time is `max(engine, fresh)` ≈ 80s median
on PRs and ≈ 91s median on main (engine-bound), with a main-side fresh-install
tail past 5m45s in roughly a quarter of sampled main runs. That tail does not
block a PR decision; it delays the "did macOS install break?" signal after
merge.

Runner-seconds per event (from the detailed Dec 17 samples, parallel jobs
summed): PR ≈ 83+12+27 (engine) + 25 (fresh) ≈ 147s. Main ≈ 83+85+13+21 +
28+55 (fresh) ≈ 285s. Rotation of the macOS cell would cut ≈55s (≈19% of
main runner-seconds, ≈0 median wall). The repository is public
(`private: false`), so standard hosted runners are not billed per minute;
the saving would be wall-tail and capacity etiquette only.

## Clean install, measured separately from the test suite

Two different things are both called "install" CI; they must not be conflated:

1. **Wheel smoke** (`engine-check` `build` job, Ubuntu, Python 3.12, PR and
   main): `pip install build`, `python -m build`, then a fresh venv installs
   `dist/*.whl` and asserts the version string and guide output. Hosted cost:
   build step 4–5s, smoke step 3–4s. Local scratch-venv reproduction (warm
   backend cache): build 8s, wheel install <1s, version/guide assertions
   passed. This proves the *packaged artifact* installs and runs — on Linux
   only, from a local checkout build, never from PyPI.
2. **Fresh-machine install** (`fresh-install` workflow): real `install.sh`
   from the checkout (`LEXICON_SOURCE`) against a fixture vault in a local
   bare repo, then sync + `doctor`, then a second idempotent install.
   Hosted `install.sh` step: Ubuntu 13–18s, macOS 28–41s (cold uv/tool
   fetch dominates; doctor/sync/search steps are 1–5s). This is the only
   real-macOS execution in CI. The local mirror in this sandbox is **not** a
   clean-machine proof: host `uv`/`qmd`/Python 3.12.3 leaked via `PATH`, the
   uv cache was warm (~1s steps), and `setup` failed only at the systemd
   timer step (`systemctl daemon-reload`: no user bus in the sandbox) —
   which is exactly why the workflow enables `loginctl enable-linger` first.
   Treat the hosted job as the clean-install evidence; the local mirror only
   confirms the script path runs end-to-end where systemd exists.

## Python / macOS matrix, measured separately

| Surface | PR | Main push | Tag (`release`) | Manual |
|---|---|---|---|---|
| Full test suite | Ubuntu, 3.11 only | Ubuntu, 3.11 + 3.12 (2 parallel cells) | Ubuntu, 3.12 only | — |
| Wheel build + venv smoke | Ubuntu, 3.12 | Ubuntu, 3.12 | Ubuntu, 3.12 (rebuilds) | — |
| QMD real-binary test (1 test) | Ubuntu, 3.12 | Ubuntu, 3.12 | not run | — |
| Fresh `install.sh` | Ubuntu only | macOS + Ubuntu | **not run** | macOS + Ubuntu |
| `shellcheck install.sh` | in tests job | in tests job | no | — |

Notes: 3.12 gets smoke-level coverage on PRs (wheel venv + the single QMD
test run under 3.12) but the full suite only on main and at release. The
floor version (3.11) is the one fully exercised on every PR, which matches
`requires-python = ">=3.11"`. There is no Windows cell anywhere; `install.sh`
explicitly rejects non-Darwin/non-Linux, so this is a stated scope limit,
not a silent gap. There is no scheduled/nightly workflow, so "rotation"
today would mean *removing* coverage with no scheduled replacement — the
audit does not recommend it.

## Test inventory and skips

- Collected (local, Python 3.12.3): **1009 tests** from 809 test functions
  across 33 files (60 `parametrize` marks expand the rest). Largest files:
  `test_triage.py` 125, `test_capture.py` 111, `test_setup.py` 95,
  `test_lint.py` 67, `test_doctor.py` 60.
- Local full runs (clean `HOME`): 1009 passed in 139.92s; a first run with
  the host `HOME` took 137.13s with 1 environment-only failure
  (`test_no_marker_anywhere_raises_root_not_found` — the host
  `~/.config/lexicon/config.toml` default root leaks in; passes with a clean
  `HOME`, as on CI runners). Sandbox CPU is ~1.8× slower than the hosted
  73–78s engine-tests step; treat local absolutes as indicative only.
- Skips are conditional, not quarantined: module-level skip of the single
  `qmd`-marked test when no `qmd` binary exists (it runs in the dedicated
  `qmd` job instead); `codex`-dependent cases skip when `codex` is absent
  (expected in the CI tests job); `dash`/`shellcheck`/`git` guards in
  `test_install_sh.py`/`test_release.py`/`test_triage.py`; git-worktree
  cases in `test_setup.py`. No xfail/quarantine list exists. Two deliberate
  sleeps remain: `test_sync.py` 0.7s, `test_triage.py` 0.2s.
- Slowest local cases (`--durations`, first run): the docs-commands probe
  13.7s (one test; spawns `--help` per documented subcommand — also 13.5s
  standalone), a Fireflies checkpoint case 7.1s, then four setup/doctor
  `--fix` subprocess cases at 4–5s. Everything else is ≤2.5s locally. The
  docs-commands probe is the single most expensive test and grows with docs
  surface; it is also the reason the `tests` job deliberately has **no**
  docs-only shortcut while `build`/`qmd`/fresh-install do.

## Installer and release coverage

- `tests/test_install_sh.py` (19 collected) runs the real `install.sh` under
  `sh`/`dash` with fake `uv`/`curl`/launcher binaries: uv bootstrap, legacy
  `lexicon` tool removal, PyPI→git-tag fallback, `LEXICON_SOURCE`/`LEXICON_REF`
  precedence, verbatim arg forwarding, shellcheck cleanliness.
- `scripts/release.py check` (run in the tests job and the release guard)
  verifies, among other metadata, that `install.sh`'s
  `LEXICON_VERSION` pin matches the package version (currently 0.5.0), and
  `tests/test_release.py` (16 tests) covers that tooling.
- `release.yml` (tag `v*` only): guard tag↔version↔ancestor-of-main, full
  test suite under 3.12, build, PyPI trusted publishing with exists-guards,
  GitHub Release from `CHANGELOG.md`. No concurrency group (deliberately
  non-cancelling), no automatic retries.
- **Gap 1 — the published artifact is never installed in CI.** Every hosted
  install proof uses the checkout (`LEXICON_SOURCE`) or a locally built
  wheel. The exact user path — `uv tool install lexicon-kb==<pin>` from PyPI
  via the one-liner — is covered only by fake-`uv` unit tests. A broken
  sdist/wheel on PyPI (missing package data, bad metadata) would pass all
  current CI and fail for users.
- **Gap 2 — release does not re-prove fresh install.** The tag pipeline
  publishes without running `fresh-install` (Ubuntu or macOS) against the
  tagged tree. Fresh-install proof exists only at PR/main heads, which for a
  release branch normally coincide — but nothing binds the *tag* to it.
- Docs-only gating differs per job by design: `tests` always runs in full;
  `build` treats `README.md` as code (it is the packaged readme) while
  `qmd`/fresh-install treat root `*.md` as docs-only; all scope steps fail
  open (`run=true`) if the file list cannot be read, so a filter failure
  costs time, never coverage. Draft PRs start no jobs (`draft != true`);
  `ready_for_review` is an explicit trigger. Per-PR concurrency cancels only
  superseded PR runs; main runs get unique groups and are never cancelled.

## Coverage risks and owner

Owner: repository maintainer (`not-so-fat`); there is no `CODEOWNERS` file,
so workflow changes have no routed reviewer today.

| # | Risk | Evidence | Severity |
|---|---|---|---|
| 1 | PyPI-published install path unproven end-to-end | Gap 1 above; fake-uv tests only | Medium — user-facing, release-time |
| 2 | macOS queue tail delays post-merge mac signal | 302s queue sample; 3/12 main fresh walls >345s | Low — signal delay only, public runners |
| 3 | Job timeouts are 10–40× observed runs (15m/15m/20m/30m) | hangs would burn up to the timeout before failing | Low — no expected time saving from tightening |
| 4 | `qmd` job spends ~half its run on `npm install -g` (10–14s of 21–29s), uncached | step timings above | Low — parallel job, never the wall bottleneck |
| 5 | Draft→ready same-second cancellation race (playbook gotcha) | no instance in sampled runs (all attempt 1, success) | Low / unverified |
| 6 | Local runs ≠ CI when host lexicon config exists | `default_root` leak reproduced locally | Low — developer-machine fidelity only |

## Existing follow-ups (checked before proposing anything)

- The lexicon candidate in the 2026-12-15 brief ("preserve genuinely clean
  installs; require the extended matrix on installer changes and releases,
  rotate otherwise") **is this ticket (NOT-1190)**. The PR-trim half of it
  already landed 2026-12-03 (#38), before the brief was written.
- Brief leftovers are programme-level, not lexicon tickets: adopt the shared
  CI playbook and add the read-only daily exception check; review/queue the
  candidate repo audits starting with the P0 pilots (Orchard, agent-box,
  agent-dealer). No lexicon-specific follow-up exists in the repo (searched
  for NOT-1190/TODO/FIXME and workflow history; last workflow change is
  `185327f`). Linear could not be checked — no Linear service is bound on
  this deck — so treat "no other lexicon CI ticket" as repo-local only.

## Recommendation

1. **Retain the baseline; do not rotate the Python or macOS matrix.**
   PR feedback ≈80s median and main ≈91s median are well inside the brief's
   targets, the repo is public (standard runners unmetered), and rotation
   saves no median wall time. Revisit only if the suite grows past ~3
   minutes per cell or macOS queue tails become the common case.
2. Optional follow-up slice (not proposed as work here — audit only): bind
   the release to a real install proof — e.g. run the Ubuntu fresh-install
   (and ideally macOS) against the *published* pin on tag, or add a weekly
   scheduled fresh-install from PyPI. This closes Gap 1/2, the only
   user-facing coverage hole found.
3. Optional hygiene, any time: tighten job timeouts toward ~3× observed
   runs (tests/build 5m, qmd 3m, fresh-install 10m execution — queue is not
   counted by `timeout-minutes`), and cache the QMD npm install. Expected
   saving is seconds; do not bundle with (2).

## Reproduction

Hosted timings: public API job records for the runs linked above
(`actions/runs/<id>/jobs`). Local counts/timings: scratch Python 3.12 venv
with pytest, clean `HOME`; collection `pytest --collect-only -q` → 1009;
full suite `pytest -q` → 1009 passed (≈140s in this sandbox, 73–78s hosted
step); qmd subset `pytest -q -m qmd` → 1 passed in 1.73s locally.
