"""Register the local Lexicon MCP server with agent clients.

One stdio server per vault, bound via argv
(``lexicon --root <vault> mcp``). Three clients:

* Claude Code: ``claude mcp add lexicon --scope user -- ...`` (user scope).
* Codex: ``[mcp_servers.lexicon]`` in ``~/.codex/config.toml``.
* Cursor: ``lexicon`` entry in ``~/.cursor/mcp.json``.

All installers preserve other servers/configuration, back up existing
files before changing them, and are no-ops on repeat runs. They never
touch the vault.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from lexicon.private_backup import (
    BACKUP_MODE,
    BACKUP_SUFFIX,
    backup_path_for,
    write_private_backup,
)

SERVER_NAME = "lexicon"
LEXICON_COMMAND = "lexicon"

KNOWN_AGENTS: tuple[str, ...] = ("claude", "codex", "cursor")

CODEX_TABLE = "[mcp_servers.lexicon]"

#: Matches ``[mcp_servers.lexicon]`` with optional inner whitespace and an
#: optional trailing ``#`` comment (both valid TOML header forms).
_CODEX_LEXICON_HEADER_RE = re.compile(
    r"^\[\s*mcp_servers\.lexicon\s*\]\s*(#.*)?$"
)

#: Conservative TOML table-header detector for ending a skipped block:
#: starts with ``[`` and contains a closing ``]`` (covers ``[t]``,
#: ``[[array]]``, and trailing comments, not array-value lines).
_TABLE_HEADER_RE = re.compile(r"^\[[^\]]+\].*$")

#: Env var the real Claude CLI honors for its config location.
CLAUDE_CONFIG_DIR_ENV = "CLAUDE_CONFIG_DIR"


def claude_mcp_path(
    home: str | Path | None = None,
    config_dir: str | Path | None = None,
) -> Path:
    """Return the Claude user-scope MCP file.

    Honors ``CLAUDE_CONFIG_DIR`` like the real Claude CLI: when set to a
    non-empty directory, the file is ``$CLAUDE_CONFIG_DIR/.claude.json``.
    Otherwise it is ``~/.claude.json``. The explicit ``config_dir``
    argument wins over the environment (mainly for tests).
    """
    override = config_dir
    if override is None:
        override = os.environ.get(CLAUDE_CONFIG_DIR_ENV)
    if override is not None:
        text = os.fspath(override)
        if not isinstance(text, str):
            text = str(text)
        text = text.strip()
        if text:
            return Path(os.path.expanduser(text)) / ".claude.json"
    base = Path(home) if home is not None else Path.home()
    return base / ".claude.json"


def codex_config_path(home: str | Path | None = None) -> Path:
    """Return ``~/.codex/config.toml``."""
    base = Path(home) if home is not None else Path.home()
    return base / ".codex" / "config.toml"


def cursor_mcp_path(home: str | Path | None = None) -> Path:
    """Return ``~/.cursor/mcp.json``."""
    base = Path(home) if home is not None else Path.home()
    return base / ".cursor" / "mcp.json"


def _write_backup(source: str | Path, raw: bytes) -> Path:
    """Write ``raw`` to the ``.lexicon-bak`` backup with owner-only mode.

    Shared atomic writer (see :mod:`lexicon.private_backup`): a
    same-directory ``0o600`` temporary file is atomically replaced over
    the backup, so sensitive bytes never touch a stale permissive
    inode and a backup-path symlink is replaced, not followed.
    """
    return write_private_backup(source, raw)


def normalize_vault_root(vault_root: str | Path) -> str:
    """Normalize the vault root to an absolute string."""
    text = os.fspath(vault_root)
    if not isinstance(text, str):
        text = str(text)
    return os.path.abspath(text.strip())


def desired_args(vault_root: str | Path) -> list[str]:
    """Return the server argv binding this vault (``--root <vault> mcp``)."""
    return ["--root", normalize_vault_root(vault_root), "mcp"]


def desired_entry(vault_root: str | Path) -> dict:
    """Return the MCP server entry (command plus vault-bound args)."""
    return {"command": LEXICON_COMMAND, "args": desired_args(vault_root)}


def claude_add_argv(vault_root: str | Path) -> list[str]:
    """Return the ``claude mcp add`` argv (user scope, vault-bound)."""
    vault = normalize_vault_root(vault_root)
    return [
        "claude", "mcp", "add", SERVER_NAME,
        "--scope", "user", "--",
        LEXICON_COMMAND, "--root", vault, "mcp",
    ]


def claude_remove_argv() -> list[str]:
    """Return the ``claude mcp remove`` argv (user scope).

    Used to reconcile an existing-but-different lexicon entry before
    re-adding: plain ``claude mcp add`` exits when the server already
    exists, so an update is remove-then-add.
    """
    return ["claude", "mcp", "remove", SERVER_NAME, "--scope", "user"]


def _run_capture(argv: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def _claude_current(path: Path) -> dict | None:
    """Return the current lexicon entry in the Claude config, or None.

    None means missing, unreadable, or unparseable — the caller treats
    all three as "needs registration" and lets ``claude mcp add``
    reconcile the file (after a backup when the file exists).
    """
    try:
        if not path.is_file():
            return None
        raw = path.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return None
    entry = servers.get(SERVER_NAME)
    return entry if isinstance(entry, dict) else None


def _claude_matches(
    current: dict | None, want_command: str, want_args: list[str]
) -> bool:
    """Return True when the stored entry already binds this vault.

    Compares only the relevant ``command``/``args`` fields: the real
    Claude CLI stores extra ``type``/``env`` keys alongside them, so a
    whole-object comparison would miss an equivalent registration and
    needlessly re-invoke ``claude mcp add`` (which then exits because
    the server already exists).
    """
    if not isinstance(current, dict):
        return False
    return (
        current.get("command") == want_command
        and current.get("args") == want_args
    )


def install_claude_mcp(
    vault_root: str | Path,
    home: str | Path | None = None,
    dry_run: bool = False,
    config_dir: str | Path | None = None,
) -> dict:
    """Register via ``claude mcp add`` (user scope).

    No-op when the Claude config already carries a lexicon entry with
    matching ``command``/``args`` (extra stored keys like ``type`` and
    ``env`` are ignored). Otherwise backs up the existing file (when
    present); an existing-but-different entry is reconciled with
    ``claude mcp remove`` before ``claude mcp add`` (plain ``add``
    exits when the server already exists). Vault paths with spaces
    travel as one argv element. Honors ``CLAUDE_CONFIG_DIR`` like the
    real CLI (see :func:`claude_mcp_path`).
    """
    path = claude_mcp_path(home=home, config_dir=config_dir)
    vault = normalize_vault_root(vault_root)
    want_command = LEXICON_COMMAND
    want_args = desired_args(vault)
    current = _claude_current(path)
    if _claude_matches(current, want_command, want_args):
        return {
            "ok": True, "path": str(path), "changed": False,
            "backup": None,
            "detail": f"{path} already registers {SERVER_NAME} for {vault}",
        }
    add_argv = claude_add_argv(vault)
    needs_remove = current is not None
    remove_argv = claude_remove_argv()
    if dry_run:
        if needs_remove:
            detail = (
                "would run: "
                f"{' '.join(remove_argv)} ; {' '.join(add_argv)}"
            )
        else:
            detail = f"would run: {' '.join(add_argv)}"
        return {
            "ok": True, "path": str(path), "changed": True,
            "backup": None,
            "detail": detail,
        }
    claude_bin = shutil.which("claude")
    if claude_bin is None:
        return {
            "ok": False, "path": str(path), "changed": False,
            "backup": None,
            "detail": "claude CLI not found on PATH; install Claude Code first",
        }
    backup: str | None = None
    if path.is_file():
        try:
            raw = path.read_bytes()
        except OSError as exc:
            return {
                "ok": False, "path": str(path), "changed": False,
                "backup": None,
                "detail": f"cannot read {path}: {exc}",
            }
        try:
            backup_path = _write_backup(path, raw)
        except OSError as exc:
            return {
                "ok": False, "path": str(path), "changed": False,
                "backup": None,
                "detail": f"cannot back up {path}: {exc}",
            }
        backup = str(backup_path)
    if needs_remove:
        try:
            removed = _run_capture(remove_argv)
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "ok": False, "path": str(path), "changed": False,
                "backup": backup,
                "detail": f"claude mcp remove failed: {exc}",
            }
        if removed.returncode != 0:
            detail = (
                (removed.stderr or removed.stdout or "").strip()
                or "claude mcp remove failed"
            )
            return {
                "ok": False, "path": str(path), "changed": False,
                "backup": backup,
                "detail": detail,
            }
    try:
        proc = _run_capture(add_argv)
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "ok": False, "path": str(path), "changed": False,
            "backup": backup,
            "detail": f"claude mcp add failed: {exc}",
        }
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip() or "claude mcp add failed"
        return {
            "ok": False, "path": str(path), "changed": False,
            "backup": backup,
            "detail": detail,
        }
    verb = "updated" if needs_remove else "registered"
    detail = f"{verb} {SERVER_NAME} for {vault} via claude mcp add"
    if backup:
        detail += f" (backup {backup})"
    return {
        "ok": True, "path": str(path), "changed": True,
        "backup": backup, "detail": detail,
    }


def _toml_quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def desired_codex_block(vault_root: str | Path) -> str:
    """Return the ``[mcp_servers.lexicon]`` TOML block (trailing newline)."""
    vault = normalize_vault_root(vault_root)
    lines = [
        CODEX_TABLE,
        f"command = {_toml_quote(LEXICON_COMMAND)}",
        f"args = [{_toml_quote('--root')}, {_toml_quote(vault)}, {_toml_quote('mcp')}]",
    ]
    return "\n".join(lines) + "\n"


def _codex_current(path: Path) -> dict | None:
    """Return the current lexicon TOML table as a dict, or None.

    None means missing, unreadable, or unparseable. Invalid TOML is
    reported by the installer (which fails safe); a missing table is a
    normal "needs registration".
    """
    try:
        if not path.is_file():
            return None
        import tomllib

        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    servers = data.get("mcp_servers")
    if not isinstance(servers, dict):
        return None
    entry = servers.get(SERVER_NAME)
    return entry if isinstance(entry, dict) else None


def _is_codex_lexicon_header(stripped: str) -> bool:
    """Return True for a ``[mcp_servers.lexicon]`` header line.

    Accepts the safe TOML header forms: optional whitespace inside the
    brackets and an optional trailing ``#`` comment.
    """
    return bool(_CODEX_LEXICON_HEADER_RE.match(stripped))


def _strip_codex_lexicon_block(text: str) -> str:
    """Remove every ``[mcp_servers.lexicon]`` block, preserving the rest.

    Recognizes header lines with trailing comments or inner whitespace
    (both valid TOML); a stale entry such as
    ``[mcp_servers.lexicon] # existing server`` is removed like a bare
    header so the replacement never creates a duplicate table.
    """
    lines = text.splitlines(keepends=True)
    kept: list[str] = []
    skipping = False
    for line in lines:
        stripped = line.strip()
        if _is_codex_lexicon_header(stripped):
            skipping = True
            continue
        if skipping and _TABLE_HEADER_RE.match(stripped):
            skipping = False
        if not skipping:
            kept.append(line)
    return "".join(kept)


def install_codex_mcp(
    vault_root: str | Path,
    home: str | Path | None = None,
    dry_run: bool = False,
) -> dict:
    """Maintain ``[mcp_servers.lexicon]`` in ``~/.codex/config.toml``.

    Preserves other servers/configuration; backs up before changing;
    no-op when the table already matches. Invalid UTF-8 or invalid
    TOML leaves the file unchanged and returns a failure.
    """
    path = codex_config_path(home=home)
    vault = normalize_vault_root(vault_root)
    want_command = LEXICON_COMMAND
    want_args = ["--root", vault, "mcp"]
    try:
        if not path.is_file():
            if dry_run:
                return {
                    "ok": True, "path": str(path), "changed": True,
                    "backup": None,
                    "detail": f"would create {path} with [mcp_servers.lexicon]",
                }
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(desired_codex_block(vault), encoding="utf-8")
            return {
                "ok": True, "path": str(path), "changed": True,
                "backup": None,
                "detail": f"created {path} with [mcp_servers.lexicon]",
            }
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            return {
                "ok": False, "path": str(path), "changed": False,
                "backup": None,
                "detail": (
                    f"cannot merge into {path}: not valid UTF-8 ({exc}); "
                    "fix or remove the file, then re-run "
                    "`lexicon setup --agent codex` (original left unchanged)"
                ),
            }
        try:
            import tomllib

            tomllib.loads(text)
        except ValueError as exc:
            return {
                "ok": False, "path": str(path), "changed": False,
                "backup": None,
                "detail": (
                    f"cannot merge into {path}: invalid TOML ({exc}); "
                    "fix or remove the file, then re-run "
                    "`lexicon setup --agent codex` (original left unchanged)"
                ),
            }
        current = _codex_current(path)
        if (
            isinstance(current, dict)
            and current.get("command") == want_command
            and current.get("args") == want_args
        ):
            return {
                "ok": True, "path": str(path), "changed": False,
                "backup": None,
                "detail": f"{path} already registers {SERVER_NAME} for {vault}",
            }
        if dry_run:
            return {
                "ok": True, "path": str(path), "changed": True,
                "backup": None,
                "detail": f"would register [mcp_servers.lexicon] in {path}",
            }
        stripped = _strip_codex_lexicon_block(text)
        if stripped and not stripped.endswith("\n"):
            stripped += "\n"
        if stripped and not stripped.endswith("\n\n"):
            # Separate the appended table from the previous content.
            if not stripped.endswith("\n"):
                stripped += "\n"
            elif stripped.strip():
                stripped += "\n"
        proposed = stripped + desired_codex_block(vault)
        try:
            import tomllib

            tomllib.loads(proposed)
        except ValueError as exc:
            return {
                "ok": False, "path": str(path), "changed": False,
                "backup": None,
                "detail": (
                    f"cannot merge into {path}: proposed TOML is invalid"
                    f" ({exc}); fix or remove the file, then re-run "
                    "`lexicon setup --agent codex` (original left unchanged)"
                ),
            }
        backup = _write_backup(path, raw)
        path.write_text(proposed, encoding="utf-8")
        return {
            "ok": True, "path": str(path), "changed": True,
            "backup": str(backup),
            "detail": f"registered [mcp_servers.lexicon] in {path}"
            f" (backup {backup})",
        }
    except OSError as exc:
        return {
            "ok": False, "path": str(path), "changed": False,
            "backup": None,
            "detail": f"cannot write {path}: {exc}",
        }


def _cursor_matches(
    current: dict | None, want_command: str, want_args: list[str]
) -> bool:
    """Return True when the stored entry already binds this vault.

    Compares only the managed ``command``/``args`` fields: a valid
    entry may carry extra ``type``/``env`` or other supported keys,
    which must not turn a repeat run into a rewrite.
    """
    if not isinstance(current, dict):
        return False
    return (
        current.get("command") == want_command
        and current.get("args") == want_args
    )


def install_cursor_mcp(
    vault_root: str | Path,
    home: str | Path | None = None,
    dry_run: bool = False,
) -> dict:
    """Maintain the lexicon entry in ``~/.cursor/mcp.json``.

    Preserves other servers/top-level keys and unrelated entry fields;
    backs up before changing; no-op when ``command``/``args`` already
    match (extra stored keys like ``type`` and ``env`` are ignored). A
    stale ``command``/``args`` pair is merged in place so extras
    survive. Invalid UTF-8, invalid JSON, a non-object value, or a
    wrong-type ``mcpServers`` leaves the file unchanged and returns a
    failure. Never writes into the vault.
    """
    path = cursor_mcp_path(home=home)
    vault = normalize_vault_root(vault_root)
    want = desired_entry(vault)
    try:
        if not path.is_file():
            if dry_run:
                return {
                    "ok": True, "path": str(path), "changed": True,
                    "backup": None,
                    "detail": f"would create {path} with the lexicon server",
                }
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps({"mcpServers": {SERVER_NAME: want}},
                           indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            return {
                "ok": True, "path": str(path), "changed": True,
                "backup": None,
                "detail": f"created {path} with the lexicon server",
            }
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            return {
                "ok": False, "path": str(path), "changed": False,
                "backup": None,
                "detail": (
                    f"cannot merge into {path}: not valid UTF-8 ({exc}); "
                    "fix or remove the file, then re-run "
                    "`lexicon setup --agent cursor` (original left unchanged)"
                ),
            }
        try:
            data = json.loads(text)
        except ValueError as exc:
            return {
                "ok": False, "path": str(path), "changed": False,
                "backup": None,
                "detail": (
                    f"cannot merge into {path}: invalid JSON ({exc}); "
                    "fix or remove the file, then re-run "
                    "`lexicon setup --agent cursor` (original left unchanged)"
                ),
            }
        if not isinstance(data, dict):
            found = type(data).__name__
            return {
                "ok": False, "path": str(path), "changed": False,
                "backup": None,
                "detail": (
                    f"cannot merge into {path}: must contain a JSON object "
                    f"(found {found}); fix or remove the file, then re-run "
                    "`lexicon setup --agent cursor` (original left unchanged)"
                ),
            }
        if "mcpServers" not in data:
            servers: dict = {}
            data["mcpServers"] = servers
            servers[SERVER_NAME] = dict(want)
            needs_write = True
        else:
            servers = data["mcpServers"]
            if not isinstance(servers, dict):
                found = type(servers).__name__
                return {
                    "ok": False, "path": str(path), "changed": False,
                    "backup": None,
                    "detail": (
                        f"cannot merge into {path}: \"mcpServers\" must be "
                        f"an object (found {found}); fix or remove the file, "
                        "then re-run `lexicon setup --agent cursor` "
                        "(original left unchanged)"
                    ),
                }
            existing = servers.get(SERVER_NAME)
            if _cursor_matches(
                existing if isinstance(existing, dict) else None,
                want["command"],
                want["args"],
            ):
                needs_write = False
            else:
                needs_write = True
                if isinstance(existing, dict):
                    merged = dict(existing)
                    merged.update(want)
                    servers[SERVER_NAME] = merged
                else:
                    servers[SERVER_NAME] = dict(want)
        if not needs_write:
            return {
                "ok": True, "path": str(path), "changed": False,
                "backup": None,
                "detail": f"{path} already registers {SERVER_NAME} for {vault}",
            }
        if dry_run:
            return {
                "ok": True, "path": str(path), "changed": True,
                "backup": None,
                "detail": f"would register the lexicon server in {path}",
            }
        backup = _write_backup(path, raw)
        path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return {
            "ok": True, "path": str(path), "changed": True,
            "backup": str(backup),
            "detail": f"registered the lexicon server in {path}"
            f" (backup {backup})",
        }
    except OSError as exc:
        return {
            "ok": False, "path": str(path), "changed": False,
            "backup": None,
            "detail": f"cannot write {path}: {exc}",
        }


def install_mcp_clients(
    vault_root: str | Path,
    agents: list[str],
    home: str | Path | None = None,
    dry_run: bool = False,
    config_dir: str | Path | None = None,
) -> dict:
    """Register each requested agent client (shared installer)."""
    results: dict[str, dict] = {}
    for name in agents:
        if name == "claude":
            results[name] = install_claude_mcp(
                vault_root, home=home, dry_run=dry_run,
                config_dir=config_dir)
        elif name == "codex":
            results[name] = install_codex_mcp(
                vault_root, home=home, dry_run=dry_run)
        elif name == "cursor":
            results[name] = install_cursor_mcp(
                vault_root, home=home, dry_run=dry_run)
        else:
            results[name] = {
                "ok": False, "path": "", "changed": False, "backup": None,
                "detail": f"unknown agent: {name}",
            }
    ok = all(item.get("ok") for item in results.values()) if results else True
    changed = any(item.get("changed") for item in results.values())
    return {
        "ok": ok, "changed": changed, "dry_run": dry_run,
        "agents": results,
    }
