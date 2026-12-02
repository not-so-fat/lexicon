# Updating

Updating Lexicon means updating the engine package; your vault content stays yours and is never rewritten by an update.

The engine and the vault evolve separately. You collect into `Sources/`, agents curate `Evidence/` and propose `Synthesis/`, and you approve synthesis changes — an engine update changes the software that runs those stages, not the notes themselves. This page covers upgrading the package, how the engine checks vault compatibility, and refreshing the derived search index afterwards. Vault migration guides are out of scope: there is no vault conversion step.

## Update the engine

Upgrade from the same source you installed from:

```bash
pipx upgrade lexicon
```

or:

```bash
uv tool install git+https://github.com/not-so-fat/lexicon.git --force
```

Confirm the new engine answers and sees your vault:

```bash
lexicon --help
lexicon info
```

`lexicon info` prints the vault root, vault ID, `schema_version`, cache directory, and the approval policy. The periodic sync timer keeps working across upgrades because it invokes the installed `lexicon` entry point; only re-run `lexicon sync install-timer` if the install location itself changed.

Re-running `lexicon init` on an existing vault is safe at any time: it adds missing directories and template files and never overwrites existing content.

```bash
lexicon init "$HOME/vault"
```

## Verify with `lexicon doctor`

After upgrading, confirm the machine is healthy in one command:

```bash
lexicon doctor
```

`lexicon doctor` reports one line per check — engine version, Python, Node, git, QMD, vault, index freshness, sync timer, last sync, conflicts, Obsidian Git, and the agent approval deny rules — and exits 1 when any check fails (warnings alone exit 0). Add `--json` for the machine-readable report. Doctor is read-only: it prints `fix:` hints but never changes anything; `lexicon setup` applies the fixes.

## Compatibility: `schema_version`

Each vault root carries a `.lexicon.toml` marker with `vault_id` and `schema_version`. The engine supports exactly one schema version (currently 1) and refuses anything else before touching the vault:

```text
error [unsupported_schema]: schema_version 2 is not supported
```

If you see this error, the vault marker is newer than the engine: upgrade the engine to a version that supports that schema, then retry. The engine never rewrites the marker or migrates vault content on your behalf.

## Refresh the search index

Rebuild the derived search index after every engine update, as well as after external edits and Git pulls:

```bash
lexicon index
lexicon index --status
```

`lexicon index` rebuilds the per-machine QMD state under `${XDG_CACHE_HOME:-~/.cache}/lexicon/<vault_id>/qmd/`; `lexicon index --status` reports freshness without rebuilding. Engine writes refresh the index on their own, so this step matters for updates, pulls, and hand edits.
