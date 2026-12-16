"""``lexicon doctor``: one read-only health report for install and vault.

Every check returns ``{id, status, detail, fix?}`` where ``status`` is one
of ``ok``, ``warn``, ``fail`` or ``skip``. Doctor never writes, never uses
the network, never runs QMD indexing, and bounds every subprocess with a
10 s timeout.
"""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from lexicon import __version__
from lexicon import deny_rules as deny_rules_mod
from lexicon import index as index_mod
from lexicon import obsidian_git
from lexicon import setup as setup_mod
from lexicon import sync as sync_mod
from lexicon import vault as vault_mod
from lexicon.commands import sync as sync_cmd
from lexicon.config import MARKER_NAME
from lexicon.errors import LexiconError
from lexicon.plugins import audio as audio_mod
from lexicon.qmd_pin import QMD_VERSION

#: Every subprocess doctor spawns is bounded by this timeout.
SUBPROCESS_TIMEOUT = 10

CHECK_IDS = (
    "lexicon_version",
    "python",
    "node",
    "git",
    "qmd",
    "vault",
    "index",
    "timer",
    "last_sync",
    "conflicts",
    "obsidian_git",
    "approval_deny",
    "audio_ffmpeg",
    "audio_processor",
    "audio_key",
)

APPROVAL_EXAMPLES = deny_rules_mod.CLAUDE_APPROVE_RULES

_APPROVAL_VERBS = deny_rules_mod.APPROVAL_VERBS


def _check(check_id: str, status: str, detail: str, fix: str | None = None) -> dict:
    check: dict = {"id": check_id, "status": status, "detail": detail}
    if fix is not None:
        check["fix"] = fix
    return check


def _is_macos(platform: str | None) -> bool:
    if platform is not None:
        return platform == "darwin" or platform.startswith("macos")
    return sys.platform == "darwin"


def _run(argv: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT, **kwargs
    )


def check_lexicon_version() -> dict:
    """The engine itself: always ok, reporting version and executable."""
    exe = shutil.which("lexicon") or sys.argv[0] or sys.executable
    return _check("lexicon_version", "ok", f"lexicon {__version__} at {exe}")


def check_python(
    python_version: tuple[int, ...] | None = None, platform: str | None = None
) -> dict:
    """Python must be >=3.11; fix strings match ``lexicon setup``."""
    if python_version is None:
        info = sys.version_info
        python_version = (info.major, info.minor, info.micro)
    dotted = ".".join(str(part) for part in python_version[:3])
    if tuple(python_version[:2]) >= setup_mod.MIN_PYTHON:
        return _check("python", "ok", f"python {dotted}")
    fix = setup_mod.MACOS_PYTHON_FIX if _is_macos(platform) else setup_mod.LINUX_PYTHON_FIX
    return _check("python", "fail", f"python {dotted} too old (need >=3.11)", fix)


def check_node(platform: str | None = None) -> dict:
    """Node must be >=22; fix strings match ``lexicon setup``."""
    fix = setup_mod.MACOS_NODE_FIX if _is_macos(platform) else setup_mod.LINUX_NODE_FIX
    node_bin = shutil.which("node")
    if node_bin is None:
        return _check("node", "fail", "node not found (need >=22)", fix)
    try:
        proc = _run([node_bin, "--version"])
    except (OSError, subprocess.SubprocessError):
        return _check("node", "fail", "node unknown too old (need >=22)", fix)
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    match = setup_mod.NODE_VERSION_RE.search(output)
    if proc.returncode == 0 and match:
        if int(match.group(1)) >= setup_mod.MIN_NODE_MAJOR:
            return _check("node", "ok", f"node {match.group(0)}")
        return _check(
            "node", "fail", f"node {match.group(0)} too old (need >=22)", fix
        )
    return _check("node", "fail", f"node {output or 'unknown'} too old (need >=22)", fix)


def check_git(platform: str | None = None) -> dict:
    """Git must be installed; fix strings match ``lexicon setup``."""
    git_bin = shutil.which("git")
    if git_bin is None:
        fix = setup_mod.MACOS_GIT_FIX if _is_macos(platform) else setup_mod.LINUX_GIT_FIX
        return _check("git", "fail", "git not found", fix)
    return _check("git", "ok", f"git {git_bin}")


def _probe_qmd(binary: str) -> str | None:
    try:
        proc = _run([binary, "--version"])
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return index_mod.parse_qmd_version((proc.stdout or "") + (proc.stderr or ""))


def check_qmd(vault=None) -> dict:
    """Probe the binary selected by indexing and search without writing state."""
    fix = "lexicon setup"
    env_candidate = os.environ.get(index_mod.QMD_BIN_ENV_VAR)
    marker_candidate = vault.config.search_qmd_bin if vault is not None else None
    try:
        binary = index_mod.resolve_qmd_bin(vault)
    except LexiconError:
        if env_candidate:
            detail = f"{index_mod.QMD_BIN_ENV_VAR} {env_candidate!r} not found"
        elif marker_candidate:
            detail = f"[search] qmd_bin {marker_candidate!r} not found"
        else:
            detail = "qmd not found"
        return _check("qmd", "fail", f"{detail} (need QMD {QMD_VERSION})", fix)

    version = _probe_qmd(binary)
    source = " ([search] qmd_bin)" if marker_candidate and not env_candidate else ""
    if version == QMD_VERSION:
        return _check("qmd", "ok", f"qmd {version} at {binary}{source}")
    if version:
        return _check(
            "qmd", "warn",
            f"qmd {version} at {binary}{source} (need {QMD_VERSION})", fix
        )
    return _check(
        "qmd", "warn", f"qmd unknown at {binary}{source} (need {QMD_VERSION})",
        fix,
    )


def _walk_up(start: Path) -> Path | None:
    current = start
    while True:
        if (current / MARKER_NAME).is_file():
            return current
        parent = current.parent
        if parent == current:
            return None
        current = parent


def _vault_source(explicit: str | Path | None) -> str:
    if explicit is not None:
        return "--root"
    if os.environ.get(vault_mod.ROOT_ENV_VAR):
        return "LEXICON_ROOT"
    if _walk_up(Path(os.path.abspath(os.getcwd()))) is not None:
        return "walk-up"
    if vault_mod.read_default_root():
        return "default_root"
    return "unknown"


def check_vault(explicit: str | Path | None) -> tuple[dict, object | None]:
    """Resolve the vault, reporting root, id, and how it was resolved."""
    source = _vault_source(explicit)
    try:
        vault = vault_mod.resolve_root(explicit=explicit)
    except LexiconError as exc:
        fix = setup_mod.SETUP_USAGE if exc.code == "root_not_found" else None
        return _check("vault", "fail", exc.message, fix), None
    return (
        _check(
            "vault", "ok",
            f"root {vault.root} vault_id {vault.vault_id} via {source}",
        ),
        vault,
    )


def check_index(vault) -> dict:
    """The search index must exist and be fresh (no QMD run)."""
    if vault is None:
        return _check("index", "skip", "skipped: no vault")
    try:
        freshness = index_mod.compute_freshness(vault)
    except Exception as exc:
        return _check("index", "fail", f"cannot inspect index: {exc}")
    if not freshness.get("exists"):
        return _check(
            "index", "fail",
            f"index missing at {index_mod.index_db_path(vault)}",
            "lexicon index",
        )
    if freshness.get("stale"):
        stale_files = freshness.get("stale_files") or []
        if stale_files:
            shown = ", ".join(stale_files[:5])
            more = f" (+{len(stale_files) - 5} more)" if len(stale_files) > 5 else ""
            detail = (
                f"index stale: {len(stale_files)} file(s) newer than index"
                f" ({shown}{more})"
            )
        else:
            state = index_mod.read_state(vault) or {}
            recorded = state.get("qmd_version")
            parsed = index_mod.parse_qmd_version(
                recorded if isinstance(recorded, str) else ""
            )
            if state.get("root") != str(vault.root):
                detail = f"index built for {state.get('root')} (vault moved)"
            elif parsed != QMD_VERSION:
                detail = (
                    f"index built with qmd {parsed or 'unknown'}"
                    f" (need {QMD_VERSION})"
                )
            else:
                detail = "index state outdated"
        return _check("index", "warn", detail, "lexicon index")
    return _check("index", "ok", f"index fresh (indexed_at {freshness.get('indexed_at')})")


def _timer_active(platform: str, vault_id: str) -> tuple[bool | None, str]:
    """Best-effort active probe: True/False, or None when undetectable."""
    try:
        if platform == "systemd":
            unit = f"{sync_cmd.systemd_unit_name(vault_id)}.timer"
            proc = _run(["systemctl", "--user", "is-active", unit])
            if proc.returncode == 0:
                return True, f"{unit} active"
            return False, f"systemctl is-active {unit} exited {proc.returncode}"
        label = sync_cmd.launchd_label(vault_id)
        proc = _run(["launchctl", "print", f"gui/{os.getuid()}/{label}"])
        if proc.returncode == 0:
            return True, f"{label} loaded"
        return False, f"launchctl print {label} exited {proc.returncode}"
    except FileNotFoundError as exc:
        return None, f"{exc.filename or 'helper'} not found"
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc)


def check_timer(vault) -> dict:
    """The periodic sync timer must be installed, ideally active."""
    if vault is None:
        return _check("timer", "skip", "skipped: no vault")
    platform = sync_cmd.resolve_platform("auto")
    home = Path.home()
    if platform == "systemd":
        service, timer = sync_cmd.systemd_paths(home, vault.vault_id)
        files = [service, timer]
    else:
        files = [sync_cmd.launchd_path(home, vault.vault_id)]
    missing = [path for path in files if not path.is_file()]
    if missing:
        names = ", ".join(path.name for path in missing)
        return _check(
            "timer", "fail",
            f"{platform} timer not installed (missing {names})",
            "lexicon sync install-timer",
        )
    active, reason = _timer_active(platform, vault.vault_id)
    if active is True:
        return _check("timer", "ok", f"{platform} timer installed and active")
    if active is False:
        return _check(
            "timer", "warn",
            f"{platform} timer installed but not active ({reason})",
            "lexicon sync install-timer",
        )
    return _check(
        "timer", "ok", f"{platform} timer installed (active state unknown: {reason})"
    )


def _parse_at(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _format_age(seconds: float) -> str:
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    if total < 3600:
        return f"{total // 60}m"
    if total < 86400:
        return f"{total // 3600}h"
    return f"{total // 86400}d"


def check_last_sync(vault) -> dict:
    """The last sync record must be recent and free of conflicts/errors."""
    if vault is None:
        return _check("last_sync", "skip", "skipped: no vault")
    path = sync_mod.last_sync_path(vault)
    record = sync_mod.read_last_sync(vault)
    if record is None:
        return _check(
            "last_sync", "warn", f"never recorded (no {path})", "lexicon sync"
        )
    status = record.get("status")
    at = record.get("at")
    message = record.get("message") or ""
    if status in ("conflict", "error"):
        detail = f"last sync {status}"
        if at:
            detail += f" at {at}"
        if message:
            detail += f": {message}"
        return _check("last_sync", "fail", detail)
    stamp = _parse_at(at)
    if stamp is None:
        return _check(
            "last_sync", "warn",
            f"never recorded (invalid timestamp in {path})",
            "lexicon sync",
        )
    age_seconds = max(
        0.0, datetime.now(timezone.utc).timestamp() - stamp
    )
    age = _format_age(age_seconds)
    interval = vault.config.sync_interval_minutes
    if age_seconds > 5 * interval * 60:
        return _check(
            "last_sync", "warn",
            f"last sync {status} {age} ago (older than 5x{interval}min)",
            "lexicon sync",
        )
    return _check("last_sync", "ok", f"last sync {status} {age} ago")


def _git_dir(root) -> Path | None:
    try:
        proc = _run(["git", "rev-parse", "--absolute-git-dir"], cwd=root)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return Path(proc.stdout.strip())


def _unmerged_paths(root) -> list[str]:
    try:
        proc = _run(["git", "diff", "--name-only", "--diff-filter=U"], cwd=root)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    return sorted(line for line in proc.stdout.splitlines() if line.strip())


def check_conflicts(vault) -> dict:
    """No unmerged paths and no rebase/merge in progress (read-only)."""
    if vault is None:
        return _check("conflicts", "skip", "skipped: no vault")
    if shutil.which("git") is None:
        return _check("conflicts", "skip", "skipped: git not found")
    git_dir = _git_dir(vault.root)
    if git_dir is None:
        return _check("conflicts", "ok", "no conflicts (not a git repository)")
    operation = sync_mod._operation_in_progress(git_dir)
    paths = _unmerged_paths(vault.root)
    if operation is None and not paths:
        return _check("conflicts", "ok", "no conflicts")
    if operation is not None and paths:
        detail = f"{operation} in progress: {', '.join(paths)}"
    elif operation is not None:
        detail = f"{operation} in progress"
    else:
        detail = f"unmerged paths: {', '.join(paths)}"
    return _check("conflicts", "fail", detail)


def check_obsidian_git(vault) -> dict:
    """Obsidian Git auto-sync must stay off; Lexicon owns Git."""
    if vault is None:
        return _check("obsidian_git", "skip", "skipped: no vault")
    info = obsidian_git.inspect(vault.root)
    if not info["present"]:
        return _check("obsidian_git", "skip", "Obsidian Git not installed")
    if not info["valid"]:
        return _check(
            "obsidian_git", "warn", f"cannot parse {info['path']}"
        )
    enabled: dict = info["enabled"]
    if enabled:
        listing = ", ".join(
            f"{key}={value!r}" for key, value in sorted(enabled.items())
        )
        return _check(
            "obsidian_git", "warn",
            f"auto-sync on ({listing})",
            "lexicon setup --fix-obsidian-git",
        )
    return _check("obsidian_git", "ok", "auto-sync off")


def _deny_patterns(deny: object) -> list[str]:
    if not isinstance(deny, list):
        return []
    patterns: list[str] = []
    for rule in deny:
        if (
            isinstance(rule, str)
            and rule.startswith("Bash(")
            and rule.endswith(")")
        ):
            patterns.append(rule[len("Bash("):-1])
    return patterns


def check_approval_deny() -> dict:
    """Claude Code deny rules must cover every owner-only triage verb.

    Covers ``triage approve``, ``reject``, and ``supersede`` (via
    :data:`lexicon.deny_rules.APPROVAL_VERBS`).

    Independent of the vault: probes the ``*`` globs in
    ``~/.claude/settings.json`` ``permissions.deny`` against both a bare
    and an absolute-path invocation of each verb.
    """
    path = Path.home() / ".claude" / "settings.json"
    if not path.is_file():
        return _check("approval_deny", "skip", "no ~/.claude/settings.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    deny: object = None
    if isinstance(data, dict):
        permissions = data.get("permissions")
        if isinstance(permissions, dict):
            deny = permissions.get("deny")
    patterns = _deny_patterns(deny)
    missing: list[str] = []
    for verb in _APPROVAL_VERBS:
        probes = [
            f"lexicon triage {verb} x",
            f"/abs/lexicon --root v triage {verb} x",
        ]
        covered = all(
            any(fnmatch.fnmatchcase(probe, pattern) for pattern in patterns)
            for probe in probes
        )
        if not covered:
            missing.append(verb)
    if not missing:
        return _check(
            "approval_deny", "ok",
            "deny rules cover unattested triage approve, reject and supersede; "
            "signed owner-chat exceptions are verified by Lexicon"
            f" ({len(patterns)} Bash rule(s))",
        )
    names = ", ".join(f"lexicon triage {verb}" for verb in missing)
    all_examples = [
        rule.replace("approve", verb)
        for verb in _APPROVAL_VERBS
        for rule in APPROVAL_EXAMPLES
    ]
    fix = (
        "lexicon doctor --fix  # or: lexicon setup --fix-deny\n"
        "add to permissions.deny in ~/.claude/settings.json:\n"
        + "\n".join(all_examples)
    )
    return _check("approval_deny", "warn", f"missing deny rule(s) for: {names}", fix)


def check_audio_ffmpeg() -> dict:
    """ffmpeg and ffprobe must be present for ``lexicon audio transcribe``.

    Optional: every processor media path needs both tools, so a missing
    pair skips, an incomplete pair warns, and neither fails core doctor.
    """
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if ffmpeg is None and ffprobe is None:
        return _check(
            "audio_ffmpeg", "skip",
            "ffmpeg and ffprobe not found"
            " (needed only for `lexicon audio transcribe`)",
        )
    if ffmpeg is None or ffprobe is None:
        if ffmpeg is None:
            present, missing = "ffprobe", "ffmpeg"
            present_path = ffprobe
        else:
            present, missing = "ffmpeg", "ffprobe"
            present_path = ffmpeg
        return _check(
            "audio_ffmpeg", "warn",
            f"{present} at {present_path} but {missing} not found"
            " (both needed only for `lexicon audio transcribe`)",
            "install ffmpeg (provides ffmpeg and ffprobe)",
        )
    return _check(
        "audio_ffmpeg", "ok", f"ffmpeg at {ffmpeg}, ffprobe at {ffprobe}"
    )


def _probe_audio_help(executable: str) -> str | None:
    """Probe the processor with ``--help`` (it has no ``--version``).

    Returns the first help line on success, else None. Read-only and
    offline like every other doctor probe.
    """
    try:
        proc = _run([executable, "--help"])
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return output.splitlines()[0] if output else None


def check_audio_processor() -> dict:
    """The audio-transcribe processor binary (optional)."""
    override = (os.environ.get(audio_mod.EXECUTABLE_ENV_VAR) or "").strip()
    exe = audio_mod.resolve_executable()
    if exe is None:
        if override:
            return _check(
                "audio_processor", "warn",
                f"{audio_mod.EXECUTABLE_ENV_VAR} {override!r}"
                " is not an executable file",
                f"unset {audio_mod.EXECUTABLE_ENV_VAR}"
                " or run `lexicon setup --with audio`",
            )
        return _check(
            "audio_processor", "skip",
            "audio-transcribe not found"
            " (needed only for `lexicon audio transcribe`)",
        )
    help_line = _probe_audio_help(exe)
    if help_line:
        return _check(
            "audio_processor", "ok", f"audio-transcribe at {exe} ({help_line})"
        )
    return _check(
        "audio_processor", "warn",
        f"audio-transcribe at {exe} did not respond to --help",
        "lexicon setup --with audio",
    )


def check_audio_key() -> dict:
    """The transcription API key, via processor ``--check-key`` (optional).

    Runs only ``audio-transcribe --check-key`` (argv list, bounded
    timeout), which checks the key without calling the provider. Processor
    output is never quoted, so no credential material can leak into the
    report.
    """
    exe = audio_mod.resolve_executable()
    if exe is None:
        return _check("audio_key", "skip", "skipped: no audio-transcribe")
    try:
        proc = _run([exe, "--check-key"])
    except (OSError, subprocess.SubprocessError):
        return _check(
            "audio_key", "warn",
            "audio-transcribe --check-key did not respond",
            f"export {audio_mod.KEY_ENV_VAR}=..."
            "  # then: lexicon doctor (see docs/plugins/audio.md)",
        )
    if proc.returncode == 0:
        return _check(
            "audio_key", "ok",
            "API key available (audio-transcribe --check-key passed)",
        )
    return _check(
        "audio_key", "warn",
        "audio-transcribe --check-key failed;"
        f" set {audio_mod.KEY_ENV_VAR} (see docs/plugins/audio.md)",
        f"export {audio_mod.KEY_ENV_VAR}=...  # then: lexicon doctor",
    )


def run_doctor(
    explicit_root: str | Path | None = None,
    python_version: tuple[int, ...] | None = None,
    platform: str | None = None,
) -> dict:
    """Run every health check in order. Read-only; never raises."""
    # Resolve the vault first so the qmd check can probe the vault's
    # effective binary ([search] qmd_bin); the report order is unchanged.
    vault_check, vault = check_vault(explicit_root)
    checks = [
        check_lexicon_version(),
        check_python(python_version=python_version, platform=platform),
        check_node(platform=platform),
        check_git(platform=platform),
        check_qmd(vault),
    ]
    checks.append(vault_check)
    checks.extend(
        [
            check_index(vault),
            check_timer(vault),
            check_last_sync(vault),
            check_conflicts(vault),
            check_obsidian_git(vault),
        ]
    )
    checks.append(check_approval_deny())
    # Optional audio transcription dependencies: warn/skip only, so a
    # machine without them still reports a healthy core install.
    checks.append(check_audio_ffmpeg())
    checks.append(check_audio_processor())
    checks.append(check_audio_key())
    return {
        "ok": all(check["status"] != "fail" for check in checks),
        "checks": checks,
        "version": __version__,
    }
