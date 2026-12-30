"""``lexicon setup``: idempotent one-command install and upgrade.

Takes a machine with Python, Node and git to a working Lexicon: pinned QMD,
vault cloned or adopted, index built, sync timer installed, Obsidian Git
auto-sync detected. Re-running is the upgrade path.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from lexicon import __version__
from lexicon import deny_rules as deny_rules_mod
from lexicon import index as index_mod
from lexicon import mcp_clients as mcp_clients_mod
from lexicon import obsidian_git
from lexicon.commands import sync as sync_cmd
from lexicon.config import MARKER_NAME
from lexicon.errors import LexiconError
from lexicon.plugins import audio as audio_mod
from lexicon.plugins import plugins_dir
from lexicon.qmd_pin import QMD_VERSION
from lexicon.qmd_pin import qmd_local_bin as pinned_qmd_local_bin
from lexicon.vault import Vault, read_default_root, resolve_root, user_config_path

MIN_PYTHON = (3, 11)
MIN_NODE_MAJOR = 22

SETUP_USAGE = "lexicon setup --vault <git-url> --path <dir>"
NODE_VERSION_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
QMD_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+)")

LINUX_NODE_FIX = (
    "curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -\n"
    "sudo apt-get install -y nodejs"
)
MACOS_NODE_FIX = "brew install node@22"
LINUX_GIT_FIX = "sudo apt-get install -y git"
MACOS_GIT_FIX = "brew install git  # or run: xcode-select --install"
LINUX_PYTHON_FIX = "sudo apt-get install -y python3.11"
MACOS_PYTHON_FIX = "brew install python@3.11"


def _step(name: str, status: str, detail: str, fix: str | None = None) -> dict:
    step: dict = {"name": name, "status": status, "detail": detail}
    if fix is not None:
        step["fix"] = fix
    return step


def _is_macos(platform: str | None) -> bool:
    if platform is not None:
        return platform == "darwin" or platform.startswith("macos")
    return sys.platform == "darwin"


def _run_capture(argv: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


# Prereqs


def check_prereqs(
    python_version: tuple[int, ...] | None = None,
    platform: str | None = None,
) -> dict:
    """Check Python, Node, npm and git without writing anything."""
    macos = _is_macos(platform)
    if python_version is None:
        info = sys.version_info
        python_version = (info.major, info.minor, info.micro)
    python_ok = tuple(python_version[:2]) >= MIN_PYTHON
    python_str = ".".join(str(part) for part in python_version[:3])

    node_bin = shutil.which("node")
    node_ok = False
    node_str: str | None = None
    node_major: int | None = None
    if node_bin is not None:
        try:
            proc = _run_capture([node_bin, "--version"])
            output = ((proc.stdout or "") + (proc.stderr or "")).strip()
            match = NODE_VERSION_RE.search(output)
            if proc.returncode == 0 and match:
                node_major = int(match.group(1))
                node_str = match.group(0)
                node_ok = node_major >= MIN_NODE_MAJOR
            else:
                node_str = output or "unknown"
        except (OSError, subprocess.SubprocessError):
            node_str = "unknown"

    npm_bin = shutil.which("npm")
    npm_ok = npm_bin is not None
    npm_str: str | None = None
    if npm_ok:
        try:
            proc = _run_capture([npm_bin, "--version"])
            if proc.returncode == 0:
                npm_str = (proc.stdout or "").strip().splitlines()[0:1][0] if proc.stdout else ""
        except (OSError, subprocess.SubprocessError, IndexError):
            npm_str = None

    git_bin = shutil.which("git")
    git_ok = git_bin is not None

    failures: list[str] = []
    fixes: list[str] = []
    if not python_ok:
        failures.append(f"python {python_str} too old (need >=3.11)")
        fixes.append(MACOS_PYTHON_FIX if macos else LINUX_PYTHON_FIX)
    if node_bin is None:
        failures.append("node not found (need >=22)")
        fixes.append(MACOS_NODE_FIX if macos else LINUX_NODE_FIX)
    elif not node_ok:
        failures.append(f"node {node_str or 'unknown'} too old (need >=22)")
        fixes.append(MACOS_NODE_FIX if macos else LINUX_NODE_FIX)
    if not npm_ok:
        failures.append("npm not found")
        fixes.append(MACOS_NODE_FIX if macos else LINUX_NODE_FIX)
    if not git_ok:
        failures.append("git not found")
        fixes.append(MACOS_GIT_FIX if macos else LINUX_GIT_FIX)

    if failures:
        # Deduplicate fixes while keeping order (node+npm share one fix).
        seen: set[str] = set()
        ordered: list[str] = []
        for fix in fixes:
            if fix not in seen:
                seen.add(fix)
                ordered.append(fix)
        return _step("prereqs", "fail", "; ".join(failures), "\n".join(ordered))
    parts = [f"python {python_str}", f"node {node_str}"]
    parts.append(f"npm {npm_str}" if npm_str else "npm ok")
    parts.append("git ok")
    return _step("prereqs", "ok", ", ".join(parts))


# QMD


def parse_qmd_version(output: str) -> str | None:
    """Extract ``X.Y.Z`` from ``qmd --version`` output."""
    match = QMD_VERSION_RE.search(output or "")
    return match.group(1) if match else None


def qmd_version_of(binary: str) -> str | None:
    """Return the parsed QMD version for a binary, or None on failure."""
    try:
        proc = _run_capture([binary, "--version"])
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return parse_qmd_version((proc.stdout or "") + (proc.stderr or ""))


def _home() -> Path:
    return Path.home()


def qmd_prefix() -> Path:
    """Return the user-level npm prefix (``$HOME/.local``)."""
    return _home() / ".local"


def qmd_local_bin() -> Path:
    """Return the expected user-level QMD binary."""
    return pinned_qmd_local_bin()


def npm_install_argv() -> list[str]:
    """Return the exact user-level QMD install command."""
    return [
        "npm",
        "install",
        "-g",
        "--prefix",
        str(qmd_prefix()),
        f"@tobilu/qmd@{QMD_VERSION}",
    ]


def _same_path(first: str, second: str) -> bool:
    try:
        return os.path.abspath(first) == os.path.abspath(second)
    except (OSError, ValueError):
        return first == second


def validate_effective_qmd(vault: Vault, qmd_step: dict | None = None) -> dict | None:
    """Validate the vault marker QMD override after vault resolution.

    ``check_qmd`` runs before the vault is known and already validates
    ``LEXICON_QMD_BIN`` (which outranks the marker). The effective binary
    used by ``build_index``/``search`` is ``resolve_qmd_bin`` (env, then
    ``[search] qmd_bin``, then PATH/local). When the marker override is
    set and reports anything other than the pin, return a replacement
    ``qmd`` fail step; else return ``None``. Never modifies the vault.
    """
    if os.environ.get(index_mod.QMD_BIN_ENV_VAR):
        # Env wins over the marker and was validated in check_qmd.
        return None
    marker = vault.config.search_qmd_bin
    if not marker:
        return None
    marker_path = vault.root / MARKER_NAME
    local_bin = qmd_local_bin()
    fix = (
        f"update [search] qmd_bin in {marker_path} to a QMD {QMD_VERSION}"
        f" binary (e.g. {local_bin}) or remove the override"
    )
    resolved = shutil.which(marker)
    if resolved is None:
        detail = f"[search] qmd_bin {marker!r} not found (need QMD {QMD_VERSION})"
    else:
        version = qmd_version_of(resolved)
        if version == QMD_VERSION:
            return None
        detail = (
            f"[search] qmd_bin {resolved} reports {version or 'unknown'}"
            f" (need {QMD_VERSION})"
        )
    if qmd_step is not None and qmd_step.get("status") == "changed":
        detail = f"{qmd_step.get('detail')}, but {detail}"
    return _step("qmd", "fail", detail, fix)


def check_qmd(dry_run: bool = False) -> dict:
    """Ensure the pinned QMD, installing user-level when needed."""
    local_bin = qmd_local_bin()
    env_candidate = os.environ.get(index_mod.QMD_BIN_ENV_VAR)
    env_resolved = shutil.which(env_candidate) if env_candidate else None

    def _local_state() -> str | None:
        if local_bin.is_file():
            return qmd_version_of(str(local_bin))
        return None

    # ENV takes precedence in resolve_qmd_bin: when set, only it counts.
    # An explicit override that is invalid or not the pin must fail setup
    # instead of installing another binary and reporting success, since
    # index/search would still use the override.
    if env_candidate:
        if env_resolved:
            version = qmd_version_of(env_resolved)
            if version == QMD_VERSION:
                return _step(
                    "qmd", "skipped",
                    f"{QMD_VERSION} at {env_resolved} (LEXICON_QMD_BIN)",
                )
            return _step(
                "qmd", "fail",
                f"LEXICON_QMD_BIN {env_resolved} reports"
                f" {version or 'unknown'} (need {QMD_VERSION})",
                f"unset LEXICON_QMD_BIN or point it at {local_bin}",
            )
        return _step(
            "qmd", "fail",
            f"LEXICON_QMD_BIN {env_candidate!r} not found"
            f" (need QMD {QMD_VERSION})",
            f"unset LEXICON_QMD_BIN or point it at {local_bin}",
        )
    path_bin = shutil.which("qmd")
    if path_bin:
        version = qmd_version_of(path_bin)
        if version == QMD_VERSION:
            return _step("qmd", "skipped", f"{QMD_VERSION} at {path_bin}")
    local_version = _local_state()
    if local_version == QMD_VERSION:
        if path_bin:
            return _step(
                "qmd", "warn",
                f"{QMD_VERSION} at {local_bin}, but {path_bin} shadows it",
                f"remove the shadowing qmd or put {local_bin.parent} first on PATH",
            )
        return _step("qmd", "skipped", f"{QMD_VERSION} at {local_bin}")

    argv = npm_install_argv()
    if dry_run:
        return _step(
            "qmd", "changed",
            f"would install @tobilu/qmd@{QMD_VERSION} to {local_bin} via npm",
        )
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as exc:
        return _step("qmd", "fail", f"npm install failed: {exc}", " ".join(argv))
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip() or "npm install failed"
        return _step("qmd", "fail", detail, " ".join(argv))
    version = _local_state()
    if version != QMD_VERSION:
        return _step(
            "qmd", "fail",
            f"verify failed: {local_bin} reports {version or 'unknown'}"
            f" (need {QMD_VERSION})",
            " ".join(argv),
        )
    # Re-check PATH after install for a shadow (env overrides never
    # reach the install path: they return skipped or fail above).
    path_bin = shutil.which("qmd")
    if path_bin and not _same_path(path_bin, str(local_bin)):
        return _step(
            "qmd", "warn",
            f"installed {QMD_VERSION} at {local_bin},"
            f" but {path_bin} shadows it",
            f"remove the shadowing qmd or put {local_bin.parent} first on PATH",
        )
    return _step("qmd", "changed", f"{QMD_VERSION} at {local_bin}")


# Vault


def _is_empty_dir(path: Path) -> bool:
    try:
        return path.is_dir() and not any(path.iterdir())
    except OSError:
        return False


def _read_git_origin(directory: Path) -> str | None:
    """Return the effective ``origin`` URL via git, or None.

    Read-only: delegates config precedence (including
    ``extensions.worktreeConfig`` per-worktree overrides and includes)
    to git itself. Returns None when there is no ``origin``, the
    directory is not a checkout, or git fails.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(directory), "config", "--get", "remote.origin.url"],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    lines = (proc.stdout or "").strip().splitlines()
    if not lines:
        return None
    return lines[0].strip() or None


def _is_git_worktree_root(directory: Path) -> bool:
    """Return True when ``directory`` is itself a git worktree root.

    Filesystem-only (no git subprocess): a ``.git`` directory means a
    checkout root, and a ``.git`` file with a ``gitdir:`` pointer to an
    existing directory covers linked worktrees. A directory merely
    nested under an unrelated checkout has no ``.git`` of its own and
    yields False. Absent ``origin`` still counts as a checkout.
    """
    dot_git = directory / ".git"
    try:
        if dot_git.is_dir():
            return True
        if dot_git.is_file():
            try:
                text = dot_git.read_text(encoding="utf-8").strip()
            except OSError:
                return False
            if not text.startswith("gitdir:"):
                return False
            gitdir = text[len("gitdir:"):].strip()
            if not gitdir:
                return False
            base = Path(gitdir)
            if not base.is_absolute():
                base = directory / gitdir
            try:
                return base.is_dir()
            except OSError:
                return False
        return False
    except OSError:
        return False


def _vault_from(directory: Path) -> Vault:
    return Vault(directory)


def check_vault(
    url: str | None,
    path_arg: str | None,
    dry_run: bool = False,
) -> tuple[dict, Vault | None]:
    """Clone or adopt the vault. Returns ``(step, vault_or_None)``."""
    if url and path_arg:
        directory = Path(os.path.abspath(path_arg))
        if not directory.exists() or _is_empty_dir(directory):
            if dry_run:
                return (
                    _step(
                        "vault", "changed",
                        f"would clone {url} to {directory}",
                    ),
                    None,
                )
            try:
                proc = subprocess.run(
                    ["git", "clone", url, str(directory)],
                    capture_output=True, text=True, timeout=300,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                return (
                    _step("vault", "fail", f"git clone failed: {exc}"),
                    None,
                )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip() or "git clone failed"
                return (_step("vault", "fail", detail), None)
            if not (directory / MARKER_NAME).is_file():
                return (
                    _step(
                        "vault", "fail",
                        f"cloned {url} to {directory}, but no {MARKER_NAME};"
                        f" run `lexicon init {directory}` (and push) first",
                        f"lexicon init {directory}",
                    ),
                    None,
                )
            try:
                vault = _vault_from(directory)
            except LexiconError as exc:
                return (_step("vault", "fail", exc.message), None)
            return (_step("vault", "changed", f"cloned {url} to {directory}"), vault)
        if (directory / MARKER_NAME).is_file():
            if not _is_git_worktree_root(directory):
                return (
                    _step(
                        "vault", "fail",
                        f"{directory} has {MARKER_NAME} but is not a git checkout;"
                        f" clone {url} to an empty directory or adopt a git checkout",
                        f"git clone {url} <empty-dir>",
                    ),
                    None,
                )
            try:
                vault = _vault_from(directory)
            except LexiconError as exc:
                return (_step("vault", "fail", exc.message), None)
            origin = _read_git_origin(directory)
            if origin is not None and origin != url:
                return (
                    _step(
                        "vault", "warn",
                        f"adopted {directory}; origin {origin} differs"
                        f" from --vault {url}, keeping the clone",
                    ),
                    vault,
                )
            return (_step("vault", "skipped", f"adopted {directory}"), vault)
        return (
            _step(
                "vault", "fail",
                f"{directory} exists without {MARKER_NAME};"
                f" run `lexicon init {directory}` (and push) first",
                f"lexicon init {directory}",
            ),
            None,
        )
    if url and not path_arg:
        return (
            _step(
                "vault", "fail",
                f"--vault needs --path: {SETUP_USAGE}",
                SETUP_USAGE,
            ),
            None,
        )
    if path_arg and not url:
        directory = Path(os.path.abspath(path_arg))
        if (directory / MARKER_NAME).is_file():
            try:
                vault = _vault_from(directory)
            except LexiconError as exc:
                return (_step("vault", "fail", exc.message), None)
            return (_step("vault", "skipped", f"adopted {directory}"), vault)
        return (
            _step(
                "vault", "fail",
                f"{directory} has no {MARKER_NAME};"
                f" run `lexicon init {directory}` (and push) first"
                f" or pass {SETUP_USAGE}",
                f"lexicon init {directory}",
            ),
            None,
        )
    # Neither: recorded default or walk-up (via resolve_root).
    try:
        vault = resolve_root(explicit=None)
    except LexiconError:
        return (
            _step(
                "vault", "fail",
                f"no vault found; run {SETUP_USAGE}"
                " or pass --path <existing-vault>",
                SETUP_USAGE,
            ),
            None,
        )
    return (_step("vault", "skipped", f"using {vault.root}"), vault)


# Default vault


def check_default_vault(vault: Vault, dry_run: bool = False) -> dict:
    """Record ``default_root`` in the user config when it changes."""
    desired = str(vault.root)
    current = read_default_root()
    config = user_config_path()
    if current == desired:
        return _step("default_vault", "ok", f"default_root already {desired}")
    if dry_run:
        return _step(
            "default_vault", "changed",
            f'would record default_root = "{desired}" in {config}',
        )
    try:
        from lexicon.vault import write_default_root

        _, changed = write_default_root(vault.root)
    except OSError as exc:
        return _step("default_vault", "fail", f"cannot write {config}: {exc}")
    if changed:
        return _step(
            "default_vault", "changed",
            f'recorded default_root = "{desired}" in {config}',
        )
    return _step("default_vault", "ok", f"default_root already {desired}")


# Index


def check_index(vault: Vault, no_index: bool = False, dry_run: bool = False) -> dict:
    """Build the search index unless fresh or skipped."""
    if no_index:
        return _step("index", "skipped", "skipped (--no-index)")
    try:
        freshness = index_mod.compute_freshness(vault)
    except Exception:  # never fail setup on a freshness probe
        freshness = {"exists": False, "stale": True}
    if freshness.get("exists") and not freshness.get("stale"):
        return _step("index", "skipped", "index already fresh")
    if dry_run:
        return _step("index", "changed", "would build the search index")
    try:
        result = index_mod.build_index(vault)
    except LexiconError as exc:
        return _step("index", "fail", f"[{exc.code}] {exc.message}")
    except (OSError, subprocess.SubprocessError) as exc:
        return _step("index", "fail", str(exc))
    return _step("index", "changed", f"indexed {result['index_path']}")


# Timer


def check_timer(vault: Vault, no_timer: bool = False, dry_run: bool = False) -> dict:
    """Install and enable the periodic sync timer."""
    if no_timer:
        return _step("timer", "skipped", "skipped (--no-timer)")
    if dry_run:
        try:
            preview = sync_cmd.install_timer(vault, "auto", dry_run=True, enable=True)
        except Exception as exc:  # keep dry-run total
            return _step("timer", "fail", str(exc))
        files = preview.get("files", [])
        return _step(
            "timer", "changed",
            f"would install {preview.get('platform')} timer"
            f" ({len(files)} file(s))",
        )
    try:
        preview = sync_cmd.install_timer(vault, "auto", dry_run=True, enable=True)
    except Exception as exc:
        return _step("timer", "fail", str(exc))
    expected: dict = preview.get("contents", {})
    needs_write = False
    for path, content in expected.items():
        try:
            if Path(path).read_text(encoding="utf-8") != content:
                needs_write = True
                break
        except OSError:
            needs_write = True
            break
    if not expected:
        needs_write = True
    try:
        result = sync_cmd.install_timer(vault, "auto", dry_run=False, enable=True)
    except (OSError, subprocess.SubprocessError) as exc:
        return _step("timer", "fail", str(exc))
    if not result.get("ok"):
        return _step("timer", "fail", str(result.get("message", "timer failed")))
    if needs_write:
        return _step("timer", "changed", str(result.get("message", "timer installed")))
    return _step("timer", "ok", str(result.get("message", "timer already installed")))


# Obsidian Git


def check_obsidian_git(
    vault: Vault, fix: bool = False, dry_run: bool = False
) -> dict:
    """Detect Obsidian Git auto-sync, optionally zeroing the auto keys."""
    info = obsidian_git.inspect(vault.root)
    if not info["present"]:
        return _step("obsidian_git", "skipped", "Obsidian Git not installed")
    if not info["valid"]:
        return _step(
            "obsidian_git", "warn",
            f"cannot parse {info['path']}; Lexicon owns Git for the vault",
        )
    enabled: dict = info["enabled"]
    if not enabled:
        return _step("obsidian_git", "ok", "auto-sync already off")
    listing = ", ".join(f"{key}={value!r}" for key, value in sorted(enabled.items()))
    if not fix:
        return _step(
            "obsidian_git", "warn",
            f"auto-sync on ({listing}); Lexicon owns Git for the vault",
            "lexicon setup --fix-obsidian-git",
        )
    if dry_run:
        return _step(
            "obsidian_git", "changed",
            f"would zero {listing} in {info['path']}",
        )
    try:
        outcome = obsidian_git.fix(vault.root)
    except (OSError, ValueError) as exc:
        return _step("obsidian_git", "fail", f"cannot fix {info['path']}: {exc}")
    fixed = ", ".join(sorted(outcome["fixed"]))
    return _step(
        "obsidian_git", "changed",
        f"zeroed {fixed} in {info['path']} (backup {outcome['backup']})",
    )


# Legacy triage deny rules (removed; decisions are audited in git)


def check_deny_rules(
    fix_deny: bool = False,
    dry_run: bool = False,
    lexicon_exe: str | None = None,
    vault_root: str | Path | None = None,
) -> dict:
    """Remove legacy triage deny rules when ``--fix-deny`` is passed.

    Triage decisions apply immediately and are audited in git history,
    so no deny rules are installed; the flag strips any legacy rules
    from Claude ``permissions.deny`` and the Codex managed block via
    the shared remover. Without the flag this step never writes.
    """
    if not fix_deny:
        return _step(
            "deny_rules", "skipped",
            "skipped (pass --fix-deny to remove legacy triage deny rules)",
            "lexicon setup --fix-deny",
        )
    outcome = deny_rules_mod.install_deny_rules(
        lexicon_exe=lexicon_exe, vault_root=vault_root, dry_run=dry_run
    )
    claude = outcome.get("claude", {})
    codex = outcome.get("codex", {})
    if not outcome.get("ok"):
        detail = "; ".join(
            part for part in (
                claude.get("detail"), codex.get("detail")
            ) if part
        ) or "legacy deny rule removal failed"
        return _step("deny_rules", "fail", detail)
    if not outcome.get("changed"):
        return _step(
            "deny_rules", "ok",
            "no legacy triage deny rules present; triage decisions apply "
            "and are audited in git history"
            f" ({claude.get('path')}, {codex.get('path')})",
        )
    if dry_run:
        return _step(
            "deny_rules", "changed",
            "would remove legacy triage deny rules"
            f" ({claude.get('detail')}; {codex.get('detail')})",
        )
    backups = ", ".join(
        part for part in (
            claude.get("backup"), codex.get("backup")
        ) if part
    )
    detail = (
        "removed legacy triage deny rules; triage decisions apply and "
        "are audited in git history"
        f" ({claude.get('path')}, {codex.get('path')})"
    )
    if backups:
        detail += f" (backup {backups})"
    return _step("deny_rules", "changed", detail)


# Optional plugins


FIREFLIES_ENV_TEMPLATE = """\
# Lexicon Fireflies plugin credentials (per account).
# One raw API key (sent as a bearer token) per account, plus an optional
# default area; add more suffixes (e.g. _kite) as needed.
# Environment variables win over this file. Keep this file out of any vault.
FIREFLIES_API_KEY_personal=
AREA_personal=
"""

KNOWN_PLUGINS = ("fireflies", "hidock", "audio")

LINUX_UV_FIX = "curl -LsSf https://astral.sh/uv/install.sh | sh"
MACOS_UV_FIX = "brew install uv"


def check_plugin_fireflies(dry_run: bool = False) -> dict:
    """Create the plugins dir (0700) and a fireflies.env template (0600).

    Never overwrites an existing file and never touches the vault.
    """
    directory = plugins_dir()
    env_file = directory / "fireflies.env"
    if env_file.is_file():
        return _step(
            "plugin_fireflies", "skipped",
            f"{env_file} already present; leaving untouched",
        )
    if dry_run:
        return _step(
            "plugin_fireflies", "changed",
            f"would create {env_file} (0600)",
        )
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        return _step(
            "plugin_fireflies", "fail", f"cannot create {directory}: {exc}"
        )
    try:
        fd = os.open(str(env_file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return _step(
            "plugin_fireflies", "skipped",
            f"{env_file} already present; leaving untouched",
        )
    except OSError as exc:
        return _step(
            "plugin_fireflies", "fail", f"cannot write {env_file}: {exc}"
        )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(FIREFLIES_ENV_TEMPLATE)
        os.chmod(env_file, 0o600)
    except OSError as exc:
        try:
            env_file.unlink()
        except OSError:
            pass
        return _step(
            "plugin_fireflies", "fail", f"cannot write {env_file}: {exc}"
        )
    return _step(
        "plugin_fireflies", "changed",
        f"created {env_file} (0600); fill in credentials, then run"
        " `lexicon fireflies fetch-date --help`",
    )


def check_plugin_hidock() -> dict:
    """Report whether HIDOCK_ORGANIZER_ROOT is set. Never writes anything."""
    root = (os.environ.get("HIDOCK_ORGANIZER_ROOT") or "").strip()
    if root:
        return _step(
            "plugin_hidock", "ok",
            f"HIDOCK_ORGANIZER_ROOT={root}; next: lexicon hidock run",
        )
    return _step(
        "plugin_hidock", "warn",
        "HIDOCK_ORGANIZER_ROOT is not set; next: lexicon hidock run",
        "export HIDOCK_ORGANIZER_ROOT=<hinotes_organizer checkout>",
    )


def check_plugin_audio(
    dry_run: bool = False, platform: str | None = None
) -> dict:
    """Install the audio-transcribe processor via uv when missing.

    Repeatable: an installed processor is left untouched. Dry-run reports
    without writing or invoking uv. Never touches the vault.
    """
    exe = audio_mod.resolve_executable()
    if exe is not None:
        return _step(
            "plugin_audio", "ok",
            f"audio-transcribe at {exe};"
            " next: lexicon audio transcribe FILE --title TITLE --area AREA",
        )
    if dry_run:
        return _step(
            "plugin_audio", "changed",
            f"would install {audio_mod.processor_spec()} via uv",
        )
    uv_bin = shutil.which("uv")
    if uv_bin is None:
        fix = MACOS_UV_FIX if _is_macos(platform) else LINUX_UV_FIX
        return _step(
            "plugin_audio", "fail",
            "uv not found (need uv to install audio-transcribe)",
            fix,
        )
    argv = [uv_bin, "tool", "install", audio_mod.processor_spec()]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as exc:
        return _step(
            "plugin_audio", "fail", f"uv install failed: {exc}", " ".join(argv)
        )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip() or "uv install failed"
        return _step("plugin_audio", "fail", detail, " ".join(argv))
    exe = audio_mod.resolve_executable()
    if exe is None:
        return _step(
            "plugin_audio", "fail",
            "verify failed: audio-transcribe still not found after install",
            " ".join(argv),
        )
    return _step(
        "plugin_audio", "changed",
        f"installed audio-transcribe at {exe};"
        " next: lexicon audio transcribe FILE --title TITLE --area AREA",
    )


def _plugin_steps(
    with_plugins: list[str] | None, dry_run: bool = False
) -> list[dict]:
    steps: list[dict] = []
    seen: set[str] = set()
    for name in with_plugins or []:
        if name in seen:
            continue
        seen.add(name)
        if name == "fireflies":
            steps.append(check_plugin_fireflies(dry_run=dry_run))
        elif name == "hidock":
            steps.append(check_plugin_hidock())
        elif name == "audio":
            steps.append(check_plugin_audio(dry_run=dry_run))
        else:
            steps.append(
                _step(
                    f"plugin_{name}", "fail", f"unknown plugin: {name}",
                    "lexicon setup --with fireflies"
                    "  # or: --with hidock --with audio",
                )
            )
    return steps


# MCP clients (--agent)


def check_agent_client(
    agent: str,
    vault_root: str | Path | None,
    dry_run: bool = False,
) -> dict:
    """Register the Lexicon MCP server with one agent client.

    ``vault_root`` is the selected vault the server binds to via argv.
    Without a vault the step fails without writing anything. Unknown
    agents fail the same way unknown plugins do.
    """
    name = f"agent_{agent}"
    if agent not in mcp_clients_mod.KNOWN_AGENTS:
        return _step(
            name, "fail", f"unknown agent: {agent}",
            "lexicon setup --agent claude  # or: --agent codex --agent cursor",
        )
    if vault_root is None:
        return _step(
            name, "fail",
            f"no vault; cannot register the {agent} MCP server",
            SETUP_USAGE,
        )
    outcome = mcp_clients_mod.install_mcp_clients(
        vault_root, [agent], dry_run=dry_run)
    result = outcome["agents"][agent]
    if not result.get("ok"):
        return _step(name, "fail", str(result.get("detail", "failed")))
    if result.get("changed"):
        return _step(name, "changed", str(result.get("detail", "")))
    return _step(name, "ok", str(result.get("detail", "")))


def _agent_steps(
    agents: list[str] | None,
    vault_root: str | Path | None,
    dry_run: bool = False,
) -> list[dict]:
    steps: list[dict] = []
    seen: set[str] = set()
    for name in agents or []:
        if name in seen:
            continue
        seen.add(name)
        steps.append(check_agent_client(name, vault_root, dry_run=dry_run))
    return steps


def _planned_agent_steps(
    agents: list[str] | None, directory: Path
) -> list[dict]:
    """Report agent registrations for a planned dry-run clone."""
    steps: list[dict] = []
    seen: set[str] = set()
    for name in agents or []:
        if name in seen:
            continue
        seen.add(name)
        if name not in mcp_clients_mod.KNOWN_AGENTS:
            steps.append(
                _step(
                    f"agent_{name}", "fail", f"unknown agent: {name}",
                    "lexicon setup --agent claude"
                    "  # or: --agent codex --agent cursor",
                )
            )
        else:
            steps.append(
                _step(
                    f"agent_{name}", "changed",
                    f"would register the {name} MCP server"
                    f" for {directory} after cloning",
                )
            )
    return steps


# PATH


def _lexicon_exe_candidates(explicit: str | None = None) -> list[str]:
    if explicit:
        return [explicit]
    argv0 = sys.argv[0] if sys.argv else ""
    base = os.path.basename(argv0)
    if os.sep in argv0 and base in ("lexicon", "lexicon.exe"):
        return [argv0]
    found = shutil.which("lexicon")
    if found:
        return [found]
    return []


def check_path(
    lexicon_exe: str | None = None, path_env: str | None = None
) -> dict:
    """Warn when the running ``lexicon`` directory is not on PATH."""
    candidates = _lexicon_exe_candidates(lexicon_exe)
    if not candidates:
        return _step("path", "ok", "lexicon on PATH")
    exe = candidates[0]
    directory = os.path.dirname(os.path.abspath(exe))
    raw = path_env if path_env is not None else os.environ.get("PATH", "")
    entries = [entry for entry in raw.split(os.pathsep) if entry]
    normalized = set()
    for entry in entries:
        try:
            normalized.add(os.path.abspath(os.path.expanduser(entry)))
        except (OSError, ValueError):
            normalized.add(entry)
    if directory in normalized:
        return _step("path", "ok", "lexicon on PATH")
    home = str(_home())
    display = directory.replace(home, "~") if directory.startswith(home) else directory
    return _step(
        "path", "warn",
        f"{display} not on PATH",
        f'uv tool update-shell  # or: export PATH="{directory}:$PATH"',
    )


# Orchestration


def _planned_post_clone_steps(
    directory: Path,
    no_timer: bool = False,
    no_index: bool = False,
) -> list[dict]:
    """Report the vault-dependent steps for a planned dry-run clone.

    The vault does not exist yet, so these records describe what a
    real run would do after cloning instead of inspecting anything.
    """
    desired = str(directory)
    config = user_config_path()
    if read_default_root() == desired:
        default_step = _step(
            "default_vault", "ok", f"default_root already {desired}"
        )
    else:
        default_step = _step(
            "default_vault", "changed",
            f'would record default_root = "{desired}" in {config}',
        )
    if no_index:
        index_step = _step("index", "skipped", "skipped (--no-index)")
    else:
        index_step = _step(
            "index", "changed",
            f"would build the search index after cloning to {directory}",
        )
    if no_timer:
        timer_step = _step("timer", "skipped", "skipped (--no-timer)")
    else:
        timer_step = _step(
            "timer", "changed",
            f"would install the sync timer after cloning to {directory}",
        )
    obsidian_step = _step(
        "obsidian_git", "skipped",
        f"vault not present yet; would inspect after cloning to {directory}",
    )
    return [default_step, index_step, timer_step, obsidian_step]


def run_setup(
    vault_url: str | None = None,
    path: str | None = None,
    fix_obsidian_git: bool = False,
    fix_deny: bool = False,
    no_timer: bool = False,
    no_index: bool = False,
    dry_run: bool = False,
    python_version: tuple[int, ...] | None = None,
    platform: str | None = None,
    lexicon_exe: str | None = None,
    with_plugins: list[str] | None = None,
    agents: list[str] | None = None,
) -> dict:
    """Run every setup step in order and return the machine-readable report."""
    steps: list[dict] = []

    prereqs = check_prereqs(python_version=python_version, platform=platform)
    steps.append(prereqs)
    if prereqs["status"] == "fail":
        return {
            "ok": False,
            "dry_run": dry_run,
            "steps": steps,
            "root": None,
            "vault_id": None,
            "version": __version__,
        }

    steps.append(check_qmd(dry_run=dry_run))

    vault_step, vault = check_vault(vault_url, path, dry_run=dry_run)
    steps.append(vault_step)
    # Plugin preparation is vault-independent (XDG config only), so it runs
    # in every path past prereqs, including vault failures and dry runs.
    steps.extend(_plugin_steps(with_plugins, dry_run=dry_run))
    if vault is None:
        if dry_run and vault_step["status"] != "fail" and vault_url and path:
            planned = Path(os.path.abspath(path))
            steps.extend(
                _planned_post_clone_steps(
                    planned, no_timer=no_timer, no_index=no_index
                )
            )
            steps.append(
                check_deny_rules(
                    fix_deny=fix_deny, dry_run=True,
                    lexicon_exe=lexicon_exe,
                    vault_root=str(planned),
                )
            )
            steps.extend(_planned_agent_steps(agents, planned))
            steps.append(check_path(lexicon_exe=lexicon_exe))
            failed = any(step["status"] == "fail" for step in steps)
            return {
                "ok": not failed,
                "dry_run": dry_run,
                "steps": steps,
                "root": str(planned),
                "vault_id": None,
                "version": __version__,
            }
        steps.append(
            check_deny_rules(
                fix_deny=fix_deny, dry_run=dry_run,
                lexicon_exe=lexicon_exe,
                vault_root=path,
            )
        )
        steps.extend(_agent_steps(agents, None, dry_run=dry_run))
        steps.append(check_path(lexicon_exe=lexicon_exe))
        failed = any(step["status"] == "fail" for step in steps)
        return {
            "ok": not failed,
            "dry_run": dry_run,
            "steps": steps,
            "root": None,
            "vault_id": None,
            "version": __version__,
        }

    # The marker override outranks PATH/local; validate the effective
    # binary now that the vault is resolved. Never modifies the vault.
    # LEXICON_QMD_BIN outranks the marker and is validated in check_qmd;
    # when it fails, the effective binary is unusable and the index must
    # not be built with it.
    qmd_step = steps[1] if len(steps) > 1 else None
    effective_fail = validate_effective_qmd(vault, qmd_step) if vault else None
    if (
        effective_fail is not None
        and qmd_step is not None
        and qmd_step.get("status") != "fail"
    ):
        steps[1] = effective_fail
        qmd_step = steps[1]
    marker_mismatch = effective_fail is not None
    env_mismatch = (
        bool(os.environ.get(index_mod.QMD_BIN_ENV_VAR))
        and qmd_step is not None
        and qmd_step.get("status") == "fail"
    )

    def _index_step() -> dict:
        if not no_index:
            if marker_mismatch:
                return _step(
                    "index", "skipped",
                    f"skipped: QMD mismatch ({effective_fail['detail']})",
                )
            if env_mismatch:
                return _step(
                    "index", "skipped",
                    f"skipped: QMD mismatch ({qmd_step['detail']})",
                )
        if dry_run:
            return check_index(vault, no_index=no_index, dry_run=True)
        return check_index(vault, no_index=no_index)

    if dry_run:
        # Dry-run reports vault-dependent steps without writing.
        steps.append(check_default_vault(vault, dry_run=True))
        steps.append(_index_step())
        steps.append(check_timer(vault, no_timer=no_timer, dry_run=True))
        steps.append(
            check_obsidian_git(vault, fix=fix_obsidian_git, dry_run=True)
        )
        steps.append(
            check_deny_rules(
                fix_deny=fix_deny, dry_run=True,
                lexicon_exe=lexicon_exe,
                vault_root=str(vault.root),
            )
        )
    else:
        steps.append(check_default_vault(vault))
        steps.append(_index_step())
        steps.append(check_timer(vault, no_timer=no_timer))
        steps.append(check_obsidian_git(vault, fix=fix_obsidian_git))
        steps.append(
            check_deny_rules(
                fix_deny=fix_deny, lexicon_exe=lexicon_exe,
                vault_root=str(vault.root),
            )
        )
    steps.extend(_agent_steps(agents, str(vault.root), dry_run=dry_run))
    steps.append(check_path(lexicon_exe=lexicon_exe))

    failed = any(step["status"] == "fail" for step in steps)
    return {
        "ok": not failed,
        "dry_run": dry_run,
        "steps": steps,
        "root": str(vault.root),
        "vault_id": vault.vault_id,
        "version": __version__,
    }
