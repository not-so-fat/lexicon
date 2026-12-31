# Publishing lexicon-kb

See [Architecture](../ARCHITECTURE.md) for module boundaries and interfaces.

This page covers cutting a release of the Lexicon engine. The install flow
(`lexicon setup`, `install.sh`) is documented in [Setup](SETUP.md); this page
is only about publishing new versions.

## Packages

| Distribution | Version source | Console script | Import package |
| --- | --- | --- | --- |
| `lexicon-kb` | `lexicon.__version__` in `src/lexicon/__init__.py` | `lexicon` | `lexicon` |

The distribution is named `lexicon-kb` because `lexicon` itself is taken on
PyPI. The console script stays `lexicon` and the import package stays
`lexicon`; only the distribution name carries the `-kb` suffix.

## Prerequisites

- A clean checkout of `main`, up to date with `origin/main`.
- Python ≥ 3.11 with `pytest` and `build` installed (`pip install pytest build`).
- `git` and the `gh` CLI, authenticated (`gh auth status`).
- No previous `v*` tag is needed for the first release; after that, the range
  since the previous tag must be non-empty.

## Release order

Every release goes prepare → review PR → finish → watch `release.yml` → verify:

1. Cut the release branch (one `Ship X.Y.Z` commit, PR opened for review):

   ```bash
   python3 scripts/release.py prepare patch --summary "why this release exists"
   ```

   `prepare` accepts `patch`, `minor`, `major`, or an explicit `X.Y.Z`. It
   rewrites `__version__` and every registered pin, stubs the CHANGELOG
   section from `git log`, runs `pytest`, `python -m build`, and a twine
   metadata check, then pushes `release/X.Y.Z` and opens the PR. Pass `--dry`
   to do everything except push and PR creation. `release.py check` is the
   same version-drift guard that CI runs on every PR.

2. Review the release PR and let engine-check go green (tests on 3.11/3.12,
   the `release.py check` step, and the wheel smoke job).

3. Merge and tag from the release branch:

   ```bash
   python3 scripts/release.py finish
   ```

   `finish` waits for PR checks (`gh pr checks --watch`), squash-merges the
   PR, pulls `main`, creates the annotated tag `vX.Y.Z` on the merge commit,
   and pushes the tag. It is resumable: if the PR is already merged it
   continues at the tag step. It never publishes and never creates the GitHub
   Release.

4. Watch the `release.yml` run on the pushed tag: it guards the tag (tag ==
   `v` + `lexicon.__version__`, tagged commit on `origin/main`, CHANGELOG
   section present, `release.py check` green), runs pytest, builds
   sdist+wheel, publishes to PyPI via trusted publishing, and creates the
   GitHub Release from the CHANGELOG section.

5. Verify the release at `https://pypi.org/project/lexicon-kb/X.Y.Z/` and
   install it in a fresh environment:

   ```bash
   pipx install lexicon-kb==X.Y.Z
   lexicon --version
   ```

## Keep-the-version rule

Versions change only in a `Ship X.Y.Z: <why>` commit cut by
`release.py prepare`. Never bump `__version__`, a registered pin, or the CHANGELOG
section heading in a feature commit; `release.py check` fails the tree while
any of them disagree, and engine-check runs it on every PR.

## Failed releases keep their version

A release that fails before PyPI keeps its version: fix the cause and re-run
`release.py finish` (resumable at the tag step) or re-push the tag so
`release.yml` runs again. Do not cut a new version just because an upload or
tag push failed. `release.yml` also skips gracefully when the version is
already on PyPI or the GitHub Release already exists.

## Trusted-publisher setup (owner only)

PyPI trusted publishing and the `pypi` environment are configured once by the
repository owner; release runners never touch credentials. There is no API
token anywhere in the repo or workflows.

PyPI → `lexicon-kb` → Settings → Publishing → Add a new pending publisher:

| Field | Value |
| --- | --- |
| PyPI project name | `lexicon-kb` |
| Owner | `not-so-fat` |
| Repository name | `lexicon` |
| Workflow name | `release.yml` |
| Environment name | `pypi` |

GitHub → `not-so-fat/lexicon` → Settings → Environments → New environment
`pypi`, with no required reviewers (the `v*` tag push is the approval).
`release.yml` publishes only from the `pypi` environment with `id-token:
write` via `pypa/gh-action-pypi-publish`.

Trusted-publisher failures (OIDC claim mismatch, missing environment, wrong
project name) are owner-only to diagnose: re-check the five fields above
against the workflow, then re-run the failed `release.yml` job.

## Manual fallback (owner only)

If trusted publishing is unavailable, the owner can publish by hand from a
tag checkout after the guards pass:

```bash
python scripts/release.py check
python -m build
python -m twine upload dist/*
```

This is the only flow that uses a PyPI credential, and it stays on the
owner's machine — never in CI or the repo.
