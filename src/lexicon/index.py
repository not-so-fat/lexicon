"""QMD-backed search index: one collection per tier, stored outside the vault.

The index lives in the per-machine user cache at
``<cache_dir>/qmd/`` (``index.yml``, ``index.sqlite``, ``state.json``),
where ``cache_dir`` is ``${XDG_CACHE_HOME:-~/.cache}/lexicon/<vault_id>``.
QMD runs with ``QMD_CONFIG_DIR=<cache_dir>/qmd`` and
``XDG_CACHE_HOME=<cache_dir>`` so its SQLite index lands at
``<cache_dir>/qmd/index.sqlite``. Retrieval is BM25 only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from lexicon.errors import LexiconError
from lexicon.qmd_pin import QMD_VERSION, qmd_local_bin

QMD_BIN_ENV_VAR = "LEXICON_QMD_BIN"
QMD_INSTALL_HINT = f"npm install -g @tobilu/qmd@{QMD_VERSION}"
QMD_DIR_NAME = "qmd"
INDEX_YML_NAME = "index.yml"
INDEX_DB_NAME = "index.sqlite"
STATE_NAME = "state.json"

# (collection name, vault tier directory).
COLLECTIONS: tuple[tuple[str, str], ...] = (
    ("synthesis", "Synthesis"),
    ("evidence", "Evidence"),
    ("sources", "Sources"),
)

COLLECTION_PATTERN = "**/*.md"
COLLECTION_IGNORE: tuple[str, ...] = (
    "**/README.md",
    "**/.gitkeep",
    "**/.*",
    "**/.*/**",
)

_QMD_TIMEOUT_SECONDS = 120
_QMD_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+)")


def parse_qmd_version(output: str | None) -> str | None:
    """Extract ``X.Y.Z`` from ``qmd --version`` output or recorded state."""
    if not output:
        return None
    match = _QMD_VERSION_RE.search(output)
    return match.group(1) if match else None


def qmd_dir(vault) -> Path:
    """Return the per-vault QMD directory inside the user cache."""
    return vault.cache_dir / QMD_DIR_NAME


def index_yml_path(vault) -> Path:
    return qmd_dir(vault) / INDEX_YML_NAME


def index_db_path(vault) -> Path:
    return qmd_dir(vault) / INDEX_DB_NAME


def state_path(vault) -> Path:
    return qmd_dir(vault) / STATE_NAME


def _probe_qmd_version(binary: str) -> str | None:
    """Return the parsed ``X.Y.Z`` for a binary, or ``None`` on failure."""
    try:
        proc = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return parse_qmd_version((proc.stdout or "") + (proc.stderr or ""))


def _same_binary(first: str, second: str) -> bool:
    try:
        if os.path.abspath(first) == os.path.abspath(second):
            return True
    except (OSError, ValueError):
        pass
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def resolve_qmd_bin(vault=None) -> str:
    """Resolve the QMD binary: env, then marker config, then PATH/local.

    When no explicit override wins and both a PATH ``qmd`` and the
    user-level install at ``~/.local/bin/qmd`` exist, the verified
    pinned local binary wins over a non-pinned PATH binary. This keeps
    ``build_index``/``search`` on the pinned engine even when an older
    ``qmd`` shadows it on PATH (``lexicon setup`` still warns about
    the shadow). The local fallback also keeps a fresh setup usable
    when ``~/.local/bin`` is not yet on PATH. Raises
    ``qmd_unavailable`` when no usable binary is found.
    """
    marker_candidate = vault.config.search_qmd_bin if vault is not None else None
    for candidate in (os.environ.get(QMD_BIN_ENV_VAR), marker_candidate):
        if not candidate:
            continue
        resolved = shutil.which(candidate)
        if resolved is None:
            raise LexiconError(
                "qmd_unavailable",
                f"qmd binary not found: {candidate} (hint: {QMD_INSTALL_HINT})",
            )
        return resolved
    found = shutil.which("qmd")
    local = qmd_local_bin()
    local_exists = local.is_file()
    if found is not None and local_exists and not _same_binary(found, str(local)):
        if _probe_qmd_version(str(local)) == QMD_VERSION and _probe_qmd_version(
            found
        ) != QMD_VERSION:
            return str(local)
        return found
    if found is not None:
        return found
    if local_exists:
        return str(local)
    raise LexiconError(
        "qmd_unavailable",
        f"qmd binary not found on PATH (hint: {QMD_INSTALL_HINT})",
    )


def qmd_env(vault) -> dict:
    """Build the environment for QMD subprocesses."""
    env = dict(os.environ)
    env["QMD_CONFIG_DIR"] = str(qmd_dir(vault))
    env["XDG_CACHE_HOME"] = str(vault.cache_dir)
    return env


def run_qmd(vault, argv: list[str]) -> subprocess.CompletedProcess:
    """Run QMD with the vault's cache layout. Raises on binary or run failure."""
    binary = resolve_qmd_bin(vault)
    workdir = qmd_dir(vault)
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        return subprocess.run(
            [binary, *argv],
            env=qmd_env(vault),
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=_QMD_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise LexiconError("qmd_failed", f"qmd {' '.join(argv)} timed out") from exc
    except OSError as exc:
        raise LexiconError("qmd_failed", f"cannot run qmd: {exc}") from exc


def qmd_version(vault) -> str:
    """Return the QMD version string (``qmd --version`` output)."""
    proc = run_qmd(vault, ["--version"])
    if proc.returncode != 0:
        raise LexiconError(
            "qmd_failed", f"qmd --version failed: {(proc.stderr or '').strip()}"
        )
    return (proc.stdout or "").strip()


def _yaml_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def write_index_yml(vault) -> dict:
    """Regenerate ``index.yml`` with exactly the three tier collections."""
    target = index_yml_path(vault)
    target.parent.mkdir(parents=True, exist_ok=True)
    collections: dict[str, str] = {}
    lines = ["collections:"]
    for name, tier in COLLECTIONS:
        path = str(vault.root / tier)
        collections[name] = path
        lines.append(f"  {name}:")
        lines.append(f"    path: {_yaml_quote(path)}")
        lines.append(f"    pattern: {_yaml_quote(COLLECTION_PATTERN)}")
        lines.append("    ignore:")
        for glob in COLLECTION_IGNORE:
            lines.append(f"      - {_yaml_quote(glob)}")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return collections


def read_state(vault) -> dict | None:
    """Return the parsed ``state.json``, or ``None`` when missing/invalid."""
    path = state_path(vault)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_state(vault, *, indexed_at: str, qmd_version: str) -> dict:
    """Write ``state.json`` and return it."""
    path = state_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {
        "indexed_at": indexed_at,
        "qmd_version": qmd_version,
        "root": str(vault.root),
    }
    path.write_text(json.dumps(state), encoding="utf-8")
    return state


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_indexed_at(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def iter_tier_files(vault) -> list[Path]:
    """Return every ``.md`` file under the three indexed tiers, sorted."""
    found: list[Path] = []
    for _, tier in COLLECTIONS:
        tier_dir = vault.root / tier
        if not tier_dir.is_dir():
            continue
        found.extend(sorted(p for p in tier_dir.rglob("*.md") if p.is_file()))
    return found


def index_exists(vault) -> bool:
    """Return True when a QMD index database exists for the vault."""
    return index_db_path(vault).is_file()


def compute_freshness(vault) -> dict:
    """Report index freshness without running QMD.

    ``stale`` is True when the index is missing, the root changed, the
    recorded QMD version is missing or not the pin, or any tier ``.md``
    file is newer than ``indexed_at``.
    """
    state = read_state(vault)
    exists = index_exists(vault)
    indexed_at = state.get("indexed_at") if state else None
    if not exists or state is None or state.get("root") != str(vault.root):
        return {"exists": exists, "indexed_at": indexed_at, "stale": True,
                "stale_files": []}
    recorded = state.get("qmd_version")
    recorded_str = recorded if isinstance(recorded, str) else ""
    if parse_qmd_version(recorded_str) != QMD_VERSION:
        return {"exists": exists, "indexed_at": indexed_at, "stale": True,
                "stale_files": []}
    indexed_ts = _parse_indexed_at(indexed_at)
    if indexed_ts is None:
        return {"exists": exists, "indexed_at": indexed_at, "stale": True,
                "stale_files": []}
    stale_files: list[str] = []
    for path in iter_tier_files(vault):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime > indexed_ts:
            stale_files.append(path.relative_to(vault.root).as_posix())
    stale_files.sort()
    return {
        "exists": exists,
        "indexed_at": indexed_at,
        "stale": bool(stale_files),
        "stale_files": stale_files,
    }


def build_index(vault) -> dict:
    """Regenerate ``index.yml``, run ``qmd update``, and write ``state.json``."""
    started = time.monotonic()
    # Fail fast on a missing binary before touching any index state.
    version = qmd_version(vault)
    collections = write_index_yml(vault)
    proc = run_qmd(vault, ["update"])
    if proc.returncode != 0:
        raise LexiconError(
            "qmd_failed", f"qmd update failed: {(proc.stderr or '').strip()}"
        )
    indexed_at = _now_iso()
    write_state(vault, indexed_at=indexed_at, qmd_version=version)
    duration_ms = int((time.monotonic() - started) * 1000)
    return {
        "ok": True,
        "index_path": str(index_db_path(vault)),
        "collections": collections,
        "indexed_at": indexed_at,
        "stale": False,
        "duration_ms": duration_ms,
    }


def index_status(vault) -> dict:
    """Report index status without running QMD."""
    freshness = compute_freshness(vault)
    return {
        "ok": True,
        "index_path": str(index_db_path(vault)),
        "exists": freshness["exists"],
        "indexed_at": freshness["indexed_at"],
        "stale": freshness["stale"],
        "stale_files": freshness["stale_files"],
    }


def post_write(vault, changed) -> dict:
    """Refresh the derived index after engine writes. Never raises."""
    try:
        if not index_exists(vault):
            return {"status": "skipped", "reason": "no_index"}
        try:
            proc = run_qmd(vault, ["update"])
        except LexiconError as exc:
            return {"status": "error", "message": f"[{exc.code}] {exc.message}"}
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip()
            return {"status": "error", "message": f"qmd update failed: {detail}"}
        indexed_at = _now_iso()
        previous = read_state(vault) or {}
        version = previous.get("qmd_version")
        if not version:
            try:
                version = qmd_version(vault)
            except LexiconError:
                version = "unknown"
        write_state(vault, indexed_at=indexed_at, qmd_version=version)
        return {"status": "refreshed", "indexed_at": indexed_at}
    except Exception as exc:  # never break an engine write on indexing
        return {"status": "error", "message": str(exc)}
