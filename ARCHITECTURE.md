# Lexicon architecture

Reviewed: 2026-12-30 at 0.6.0 (12a7488)

## Purpose

Lexicon helps people and their agents turn raw material into searchable Markdown
and trace a curated claim back to its source.

## Owns

- The engine resolves the vault root, validates paths and note formats, and
  chooses capture destinations and duplicate handling. Import plugins handle
  vendor formats, credentials and device access.
- Search ranks Synthesis ahead of Evidence and falls back to Sources.
  The engine maintains a separate search index for each vault.
- Triage evaluates the vault policy, stages proposals, applies decisions and
  records their history. Actor names and quotes are audit data. The engine
  does not authenticate them or restrict decisions to the owner.
- A per-vault lock serializes engine writes and Git sync. Setup installs a
  systemd user timer on Linux or a launchd job on macOS to run
  sync every three minutes by default, including when the editor is closed.
- The CLI and the local MCP server share operations. Each server handles one
  vault over stdio and opens no listening port.

## Does not own

- No personal vault content or integration credentials in the distribution.
- No agent state, operating rules, task execution or work tracking.
  Direction and Objectives are knowledge notes.
- No authoritative copy of project designs or published team documentation.
- No automatic promotion of raw captures to curated claims.

## Contracts

### Provides

These are the shipped interface names and implementation references.
There are no separate definitions in `contract/`. CLI and MCP versions below
refer to the package release.

| id | kind | definition | version |
| --- | --- | --- | --- |
| `lexicon` | CLI | [Parser](src/lexicon/cli.py) and [subcommands](src/lexicon/commands/) | 0.6.0 |
| `lexicon_*` tools and guide prompts | MCP | [Tool schemas and dispatch](src/lexicon/mcp_server.py) | 0.6.0 |
| `.lexicon.toml` | file format | [Vault configuration](src/lexicon/config.py) | 1 |
| Vault notes | Markdown | [Templates](src/lexicon/templates/notes/) and [lint rules](src/lexicon/lint.py) | No independent version |

The [command reference](docs/DESIGN.md#vault-and-engine) pairs CLI operations
with MCP tools. Approval and rejection are CLI operations. See also
[capture formats](docs/CAPTURE.md) and [scan results](docs/plugins/fireflies.md#scheduled-scan-and-checkpoint).

### Uses

| id | pinned at | what for, in a few words |
| --- | --- | --- |
| QMD CLI | [2.9.0](src/lexicon/qmd_pin.py) | Index and search Markdown |
| Git CLI | Host installation, unpinned | Commit, rebase and push |
| Fireflies API | Unpinned | Import transcripts |
| `audio-transcribe` | External executable, unpinned | Transcribe audio |

## Data and secrets

- The private Git vault holds `.lexicon.toml`, `Sources/`, `Evidence/`,
  `Synthesis/` and tracked `Metadata/` for proposals, recaps and reviews.
- Under the user's XDG directories, `$XDG_CONFIG_HOME/lexicon/config.toml` records the
  default root. The index lives under `$XDG_CACHE_HOME/lexicon/<vault_id>/qmd/`.
  Fireflies checkpoints live under `$XDG_STATE_HOME/lexicon/<vault_id>/fireflies/`.
- The [Fireflies plugin](docs/plugins/fireflies.md) reads account keys from
  the environment or `$XDG_CONFIG_HOME/lexicon/plugins/fireflies.env`.
  The [audio processor](docs/plugins/audio.md) reads its own AssemblyAI key.
  Git uses the host's credentials.

## Deploy

- [Publishing](docs/PUBLISHING.md) releases `lexicon-kb` to PyPI from a
  `vX.Y.Z` tag matching the package version on main.
- Follow [Setup](docs/SETUP.md) to install and configure a vault.
  Start a server with `lexicon --root "$HOME/vault" mcp`.
- To roll back, run `uv tool install --force "lexicon-kb==<previous-version>"`
  with a release compatible with the [vault schema](docs/UPDATING.md).

## Open questions

- 2026-12-30: Which CLI operations need independently versioned contracts, and what IDs should they use?
