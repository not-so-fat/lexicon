"""Owner-only triage deny rules: shared installer for setup and doctor.

Installs ``lexicon triage approve`` / ``reject`` / ``supersede`` denials
into the two operator harnesses:

* Claude Code: ``~/.claude/settings.json`` ``permissions.deny`` (glob rules).
* Codex: ``~/.codex/rules/lexicon.rules`` (Starlark ``prefix_rule`` lines).

Both ``lexicon setup --fix-deny`` and ``lexicon doctor --fix`` call
:func:`install_deny_rules`. Plain ``lexicon doctor`` never calls it and
stays read-only. The installer never touches a vault.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

from lexicon.private_backup import (
    BACKUP_SUFFIX,
    backup_path_for,
    write_private_backup,
)

APPROVAL_VERBS = ("approve", "reject", "supersede")

#: Bare approve globs for Claude ``permissions.deny``. Reject and supersede
#: variants are derived by replacing ``approve`` with the verb.
CLAUDE_APPROVE_RULES = (
    "Bash(lexicon triage approve*)",
    "Bash(lexicon * triage approve*)",
    "Bash(*/lexicon triage approve*)",
    "Bash(*/lexicon * triage approve*)",
)

#: All twelve Claude deny rules (four per verb, in :data:`APPROVAL_VERBS`
#: order so existing approve/reject entries keep their positions).
CLAUDE_DENY_RULES: tuple[str, ...] = tuple(
    rule.replace("approve", verb)
    for verb in APPROVAL_VERBS
    for rule in CLAUDE_APPROVE_RULES
)

MANAGED_BEGIN = "# BEGIN lexicon-managed"
MANAGED_END = "# END lexicon-managed"

_NEW_FILE_HEADER = (
    "# Lexicon owner-only triage deny rules.\n"
    "# Managed by `lexicon setup --fix-deny` and `lexicon doctor --fix`.\n"
    "# Do not edit the managed block by hand; lines outside it are preserved.\n"
)

_MANAGED_COMMENT = (
    "# Lexicon owner-only triage deny rules (managed).",
    "# Authenticated exceptions put --owner-quote plus --source or --channel",
    "# before the verb; Lexicon verifies the evidence before changing state.",
    "# --root variants embed the configured vault path.",
)

_INDENT_RE = re.compile(r"^( +|\t+)\"")


def claude_settings_path(home: str | Path | None = None) -> Path:
    """Return ``~/.claude/settings.json`` (``home`` overrides ``Path.home``)."""
    base = Path(home) if home is not None else Path.home()
    return base / ".claude" / "settings.json"


def codex_rules_path(home: str | Path | None = None) -> Path:
    """Return ``~/.codex/rules/lexicon.rules``."""
    base = Path(home) if home is not None else Path.home()
    return base / ".codex" / "rules" / "lexicon.rules"


def resolve_lexicon_exe(explicit: str | None = None) -> str | None:
    """Return the absolute Lexicon executable path, or ``None``.

    ``explicit`` (e.g. the setup ``lexicon_exe`` probe) wins when absolute.
    Otherwise the first ``lexicon`` on ``PATH`` wins. ``None`` means only
    the bare ``lexicon`` form is used for Codex prefixes.
    """
    if explicit:
        candidate = explicit.strip()
        if candidate:
            if os.path.isabs(candidate):
                return os.path.abspath(candidate)
            found = shutil.which(candidate)
            if found:
                return os.path.abspath(found)
            return None
    found = shutil.which("lexicon")
    if found:
        return os.path.abspath(found)
    return None


def _normalize_vault_root(vault_root: str | Path | None) -> str | None:
    """Normalize an explicit vault root to an absolute string, or ``None``."""
    if vault_root is None:
        return None
    text = os.fspath(vault_root)
    if not isinstance(text, str):
        text = str(text)
    text = text.strip()
    if not text:
        return None
    return os.path.abspath(text)


def _auto_vault_root() -> str | None:
    """Resolve the configured vault root, or ``None`` when unresolvable.

    Uses the same precedence as the engine (explicit env, walk-up,
    default_root). Never raises: any failure yields ``None`` so the
    installer can still install the vault-independent bare/``--json``
    rules.
    """
    try:
        from lexicon.vault import resolve_root

        vault = resolve_root(explicit=None)
        return str(vault.root)
    except Exception:
        return None


def desired_claude_deny_rules() -> list[str]:
    """Return the twelve Claude deny rules (four per verb)."""
    return list(CLAUDE_DENY_RULES)


def _flag_token_suffixes(
    verb: str, vault_root: str | None
) -> list[list[str]]:
    """Global-flag token combinations before ``triage <verb>``.

    Bare and ``--json`` variants are always present. ``--root`` variants
    (space and ``=`` forms, both ``--json`` orders) require the
    configured vault path because prefix-rule argv tokens match literally.
    """
    suffixes: list[list[str]] = [
        ["triage", verb],
        ["--json", "triage", verb],
    ]
    if vault_root is None:
        return suffixes
    vault = vault_root
    suffixes.extend(
        [
            ["--root", vault, "triage", verb],
            [f"--root={vault}", "triage", verb],
            ["--json", "--root", vault, "triage", verb],
            ["--json", f"--root={vault}", "triage", verb],
            ["--root", vault, "--json", "triage", verb],
            [f"--root={vault}", "--json", "triage", verb],
        ]
    )
    return suffixes


def desired_codex_patterns(
    lexicon_exe: str | None = None,
    vault_root: str | Path | None = None,
) -> list[list[str]]:
    """Return argv token patterns to deny (bare + absolute, every verb).

    Covers the bare command, global ``--json``, global ``--root <vault>``
    (space and ``=`` forms, both ``--json`` orders) with the configured
    vault path embedded literally, and the resolved absolute executable.
    Token arrays support executable and vault paths containing spaces.
    """
    vault = _normalize_vault_root(vault_root)
    resolved = resolve_lexicon_exe(lexicon_exe)
    exes = ["lexicon"]
    if resolved and resolved not in exes:
        exes.append(resolved)
    patterns: list[list[str]] = []
    for exe in exes:
        for verb in APPROVAL_VERBS:
            for suffix in _flag_token_suffixes(verb, vault):
                patterns.append([exe, *suffix])
    return patterns


def desired_codex_prefixes(
    lexicon_exe: str | None = None,
    vault_root: str | Path | None = None,
) -> list[str]:
    """Return space-joined prefixes (display only; enforcement uses tokens).

    Joined strings are ambiguous when paths contain spaces; prefer
    :func:`desired_codex_patterns` and :func:`desired_codex_rule_lines`.
    """
    return [" ".join(tokens) for tokens in desired_codex_patterns(
        lexicon_exe=lexicon_exe, vault_root=vault_root
    )]


def _format_rule_line(pattern: list[str]) -> str:
    """Format one Starlark ``prefix_rule`` line for ``pattern`` tokens."""
    return (
        "prefix_rule(pattern = "
        f"{json.dumps(pattern, ensure_ascii=False)}"
        ', decision = "forbidden")'
    )


def desired_codex_rule_lines(
    lexicon_exe: str | None = None,
    vault_root: str | Path | None = None,
) -> list[str]:
    """Return Starlark ``prefix_rule`` lines for every token pattern."""
    return [
        _format_rule_line(pattern)
        for pattern in desired_codex_patterns(
            lexicon_exe=lexicon_exe, vault_root=vault_root
        )
    ]


def desired_codex_managed_block(
    lexicon_exe: str | None = None,
    vault_root: str | Path | None = None,
) -> str:
    """Return the managed block text (BEGIN..END, trailing newline)."""
    lines = [MANAGED_BEGIN, *_MANAGED_COMMENT]
    lines.extend(
        desired_codex_rule_lines(
            lexicon_exe=lexicon_exe, vault_root=vault_root
        )
    )
    lines.append(MANAGED_END)
    return "\n".join(lines) + "\n"


def _detect_indent(text: str) -> int | str | None:
    if "\n" not in text:
        return None
    spaces: list[int] = []
    for line in text.splitlines():
        match = _INDENT_RE.match(line)
        if not match:
            continue
        prefix = match.group(1)
        if prefix.startswith("\t"):
            return "\t"
        spaces.append(len(prefix))
    if not spaces:
        return None
    return min(spaces)


def _claude_malformed_result(path: Path, reason: str) -> dict:
    """Return a failure result that leaves the original file unchanged."""
    return {
        "ok": False, "path": str(path), "changed": False,
        "backup": None, "added": [],
        "detail": (
            f"cannot merge into {path}: {reason}; "
            "fix or remove the file, then re-run "
            "`lexicon setup --fix-deny` or `lexicon doctor --fix` "
            "(original left unchanged)"
        ),
    }


def install_claude_rules(
    home: str | Path | None = None, dry_run: bool = False
) -> dict:
    """Merge deny rules into ``~/.claude/settings.json``.

    Preserves existing keys and deny entries; backs up the existing file
    (byte-identical) before changing it; no-op when all rules are present.
    Invalid UTF-8, invalid JSON, a non-object JSON value, or a wrong-type
    ``permissions`` / ``permissions.deny`` value leaves the original file
    unchanged and returns a failure. Missing keys are created normally.
    """
    path = claude_settings_path(home=home)
    desired = desired_claude_deny_rules()
    try:
        if not path.is_file():
            if dry_run:
                return {
                    "ok": True, "path": str(path), "changed": True,
                    "backup": None, "added": desired,
                    "detail": f"would create {path} with {len(desired)} deny rule(s)",
                }
            path.parent.mkdir(parents=True, exist_ok=True)
            data = {"permissions": {"deny": desired}}
            path.write_text(
                json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            return {
                "ok": True, "path": str(path), "changed": True,
                "backup": None, "added": desired,
                "detail": f"created {path} with {len(desired)} deny rule(s)",
            }
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            return _claude_malformed_result(
                path, f"not valid UTF-8 ({exc})"
            )
        try:
            data = json.loads(text)
        except ValueError as exc:
            return _claude_malformed_result(
                path, f"invalid JSON ({exc})"
            )
        if not isinstance(data, dict):
            found = type(data).__name__
            return _claude_malformed_result(
                path, f"must contain a JSON object (found {found})"
            )
        if "permissions" not in data:
            permissions: dict = {}
            data["permissions"] = permissions
            needs_write = True
        else:
            permissions = data["permissions"]
            if not isinstance(permissions, dict):
                found = type(permissions).__name__
                return _claude_malformed_result(
                    path,
                    f'"permissions" must be an object (found {found})',
                )
            needs_write = False
        if "deny" not in permissions:
            missing = list(desired)
            permissions["deny"] = list(desired)
            needs_write = True
        else:
            deny = permissions["deny"]
            if not isinstance(deny, list):
                found = type(deny).__name__
                return _claude_malformed_result(
                    path,
                    f'"permissions.deny" must be a list (found {found})',
                )
            missing = [rule for rule in desired if rule not in deny]
            if missing:
                permissions["deny"] = [*deny, *missing]
                needs_write = True
        if not needs_write:
            return {
                "ok": True, "path": str(path), "changed": False,
                "backup": None, "added": [],
                "detail": f"{path} already denies triage approve, reject and supersede",
            }
        if dry_run:
            return {
                "ok": True, "path": str(path), "changed": True,
                "backup": None, "added": missing,
                "detail": f"would add {len(missing)} deny rule(s) to {path}",
            }
        backup = write_private_backup(path, raw)
        indent = _detect_indent(text)
        trailing_newline = text.endswith("\n")
        new_text = json.dumps(data, indent=indent, ensure_ascii=False)
        if trailing_newline and not new_text.endswith("\n"):
            new_text += "\n"
        path.write_text(new_text, encoding="utf-8")
        return {
            "ok": True, "path": str(path), "changed": True,
            "backup": str(backup), "added": missing,
            "detail": f"added {len(missing)} deny rule(s) to {path}"
            f" (backup {backup})",
        }
    except OSError as exc:
        return {
            "ok": False, "path": str(path), "changed": False,
            "backup": None, "added": [],
            "detail": f"cannot write {path}: {exc}",
        }


def _split_managed(text: str) -> tuple[list[str], int | None, int | None]:
    lines = text.splitlines()
    begin: int | None = None
    end: int | None = None
    for pos, line in enumerate(lines):
        if line.strip() == MANAGED_BEGIN:
            begin = pos
            break
    if begin is not None:
        for pos in range(begin + 1, len(lines)):
            if lines[pos].strip() == MANAGED_END:
                end = pos
                break
    return lines, begin, end


def _codex_malformed_result(path: Path, reason: str) -> dict:
    """Return a failure result that leaves the original file unchanged."""
    return {
        "ok": False, "path": str(path), "changed": False,
        "backup": None, "added": [],
        "detail": (
            f"cannot merge into {path}: {reason}; "
            "fix or remove the file, then re-run "
            "`lexicon setup --fix-deny` or `lexicon doctor --fix` "
            "(original left unchanged)"
        ),
    }


def _marker_counts(lines: list[str]) -> tuple[int, int]:
    """Count managed-block BEGIN/END marker lines (whitespace-tolerant)."""
    begins = sum(1 for line in lines if line.strip() == MANAGED_BEGIN)
    ends = sum(1 for line in lines if line.strip() == MANAGED_END)
    return begins, ends


def install_codex_rules(
    home: str | Path | None = None,
    lexicon_exe: str | None = None,
    vault_root: str | Path | None = None,
    dry_run: bool = False,
) -> dict:
    """Maintain ``~/.codex/rules/lexicon.rules`` managed block.

    Preserves lines outside the managed block; backs up the existing file
    before changing it; no-op when the block already matches. ``--root``
    variants embed the configured vault path (explicit ``vault_root`` or
    the auto-resolved vault); without a resolvable vault only the
    vault-independent bare and ``--json`` rules are installed. Invalid
    UTF-8, or managed-block markers that are incomplete, duplicated, or
    misordered, leaves the original file unchanged and returns a failure.
    """
    path = codex_rules_path(home=home)
    explicit_vault = _normalize_vault_root(vault_root)
    effective_vault = explicit_vault if explicit_vault is not None else _auto_vault_root()
    desired_block = desired_codex_managed_block(
        lexicon_exe=lexicon_exe, vault_root=effective_vault
    )
    desired_lines = desired_block.splitlines()
    rule_lines = desired_codex_rule_lines(
        lexicon_exe=lexicon_exe, vault_root=effective_vault
    )
    try:
        if not path.is_file():
            if dry_run:
                return {
                    "ok": True, "path": str(path), "changed": True,
                    "backup": None, "added": rule_lines,
                    "detail": f"would create {path} with"
                    f" {len(rule_lines)} prefix_rule(s)",
                }
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                _NEW_FILE_HEADER + desired_block, encoding="utf-8"
            )
            return {
                "ok": True, "path": str(path), "changed": True,
                "backup": None, "added": rule_lines,
                "detail": f"created {path} with {len(rule_lines)} prefix_rule(s)",
            }
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            return _codex_malformed_result(
                path, f"not valid UTF-8 ({exc})"
            )
        lines, begin, end = _split_managed(text)
        begins, ends = _marker_counts(lines)
        if (begins, ends) != (0, 0) and (begins, ends) != (1, 1):
            return _codex_malformed_result(
                path,
                "managed block markers are incomplete or duplicated "
                f"(found {begins} BEGIN, {ends} END)",
            )
        if (begins, ends) == (1, 1) and (
            begin is None or end is None or end < begin
        ):
            return _codex_malformed_result(
                path, "managed block END marker precedes BEGIN marker"
            )
        if begin is not None and end is not None:
            if lines[begin : end + 1] == desired_lines:
                return {
                    "ok": True, "path": str(path), "changed": False,
                    "backup": None, "added": [],
                    "detail": f"{path} already denies triage approve, reject and supersede",
                }
            if dry_run:
                return {
                    "ok": True, "path": str(path), "changed": True,
                    "backup": None, "added": rule_lines,
                    "detail": f"would update managed block in {path}"
                    f" ({len(rule_lines)} prefix_rule(s))",
                }
            backup = write_private_backup(path, raw)
            keep = text.splitlines(keepends=True)
            begin_start = sum(len(item) for item in keep[:begin])
            end_end = sum(len(item) for item in keep[: end + 1])
            prefix = text[:begin_start]
            suffix = text[end_end:]
            path.write_text(prefix + desired_block + suffix, encoding="utf-8")
            return {
                "ok": True, "path": str(path), "changed": True,
                "backup": str(backup), "added": rule_lines,
                "detail": f"updated managed block in {path}"
                f" ({len(rule_lines)} prefix_rule(s), backup {backup})",
            }
        if dry_run:
            return {
                "ok": True, "path": str(path), "changed": True,
                "backup": None, "added": rule_lines,
                "detail": f"would append managed block to {path}"
                f" ({len(rule_lines)} prefix_rule(s))",
            }
        backup = write_private_backup(path, raw)
        if text and not text.endswith("\n"):
            text += "\n"
        path.write_text(text + desired_block, encoding="utf-8")
        return {
            "ok": True, "path": str(path), "changed": True,
            "backup": str(backup), "added": rule_lines,
            "detail": f"appended managed block to {path}"
            f" ({len(rule_lines)} prefix_rule(s), backup {backup})",
        }
    except OSError as exc:
        return {
            "ok": False, "path": str(path), "changed": False,
            "backup": None, "added": [],
            "detail": f"cannot write {path}: {exc}",
        }


def install_deny_rules(
    home: str | Path | None = None,
    lexicon_exe: str | None = None,
    vault_root: str | Path | None = None,
    dry_run: bool = False,
) -> dict:
    """Install both Claude and Codex deny rules (shared installer)."""
    claude = install_claude_rules(home=home, dry_run=dry_run)
    codex = install_codex_rules(
        home=home, lexicon_exe=lexicon_exe,
        vault_root=vault_root, dry_run=dry_run,
    )
    ok = bool(claude.get("ok") and codex.get("ok"))
    changed = bool(claude.get("changed") or codex.get("changed"))
    return {
        "ok": ok, "changed": changed, "dry_run": dry_run,
        "claude": claude, "codex": codex,
    }
