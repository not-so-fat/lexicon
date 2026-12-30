"""Parse and validate the ``.lexicon.toml`` vault marker."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from datetime import timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from lexicon.errors import LexiconError

MARKER_NAME = ".lexicon.toml"
SCHEMA_VERSION = 1

CHANGE_TYPES = (
    "new_evidence",
    "evidence_source_repair",
    "synthesis_edit",
    "idea_create",
    "idea_status",
    "direction_edit",
    "objectives_edit",
    "note_retire",
)

POLICIES = ("auto_approve", "require_approval")
SEARCH_MODES = ("bm25", "hybrid")

VAULT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

DEFAULT_INTERVAL_MINUTES = 3
DEFAULT_SEARCH_MODE = "bm25"
DEFAULT_LINT_CAPS = {
    "synthesis_cap": 120,
    "direction_cap": 60,
    "lens_cap": 220,
    "objectives_cap": 5,
}


@dataclass(frozen=True)
class Config:
    """Validated contents of a vault marker."""

    vault_id: str
    schema_version: int = SCHEMA_VERSION
    approval: dict = field(default_factory=dict)
    owner_id: str | None = None
    self_retire_enabled: bool = True
    self_retire_window_hours: int = 24
    sync_interval_minutes: int = DEFAULT_INTERVAL_MINUTES
    search_mode: str = DEFAULT_SEARCH_MODE
    search_qmd_bin: str | None = None
    lint: dict = field(default_factory=lambda: dict(DEFAULT_LINT_CAPS))
    timezone: tzinfo = timezone.utc


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _invalid(message: str) -> LexiconError:
    return LexiconError("invalid_marker", message)


def _check_no_unknown(table: dict, allowed: set[str], where: str) -> None:
    for key in table:
        if key not in allowed:
            raise _invalid(f"unknown key {key!r} in {where}")


def load_config(root: str | Path) -> Config:
    """Load and validate ``.lexicon.toml`` from a vault root."""
    marker = Path(root) / MARKER_NAME
    if not marker.is_file():
        raise LexiconError("root_not_found", f"no {MARKER_NAME} in {root}")
    try:
        with marker.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise _invalid(f"cannot parse {MARKER_NAME}: {exc}") from exc
    if not isinstance(data, dict):
        raise _invalid(f"{MARKER_NAME} must be a TOML table")

    _check_no_unknown(
        data, {"vault_id", "schema_version", "triage", "sync", "search", "lint", "timezone"}, MARKER_NAME
    )

    vault_id = data.get("vault_id")
    if not isinstance(vault_id, str) or not VAULT_ID_RE.fullmatch(vault_id):
        raise _invalid("vault_id must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

    schema_version = data.get("schema_version")
    if not _is_int(schema_version):
        raise _invalid("schema_version must be an integer")
    if schema_version != SCHEMA_VERSION:
        raise LexiconError(
            "unsupported_schema", f"schema_version {schema_version} is not supported"
        )

    triage = data.get("triage", {})
    if not isinstance(triage, dict):
        raise _invalid("[triage] must be a table")
    _check_no_unknown(triage, {"approval", "owner_id", "self_retire"}, "[triage]")
    owner_id = triage.get("owner_id")
    if owner_id is not None and (
        not isinstance(owner_id, str) or not owner_id.strip()
    ):
        raise _invalid("[triage] owner_id must be a non-blank string")
    approval_raw = triage.get("approval", {})
    if not isinstance(approval_raw, dict):
        raise _invalid("[triage.approval] must be a table")
    approval = dict.fromkeys(CHANGE_TYPES, "require_approval")
    for change_type, policy in approval_raw.items():
        if change_type not in CHANGE_TYPES:
            raise _invalid(f"unknown change type {change_type!r}")
        if policy not in POLICIES:
            raise _invalid(f"unknown policy {policy!r} for {change_type!r}")
        approval[change_type] = policy

    self_retire_raw = triage.get("self_retire", {})
    if not isinstance(self_retire_raw, dict):
        raise _invalid("[triage.self_retire] must be a table")
    _check_no_unknown(self_retire_raw, {"enabled", "window_hours"}, "[triage.self_retire]")
    self_retire_enabled = self_retire_raw.get("enabled", True)
    if not isinstance(self_retire_enabled, bool):
        raise _invalid("[triage.self_retire] enabled must be a boolean")
    self_retire_window_hours = self_retire_raw.get("window_hours", 24)
    if not _is_int(self_retire_window_hours) or not 1 <= self_retire_window_hours <= 720:
        raise _invalid(
            "[triage.self_retire] window_hours must be an integer from 1 to 720"
        )

    sync = data.get("sync", {})
    if not isinstance(sync, dict):
        raise _invalid("[sync] must be a table")
    _check_no_unknown(sync, {"interval_minutes"}, "[sync]")
    interval_minutes = sync.get("interval_minutes", DEFAULT_INTERVAL_MINUTES)
    if not _is_int(interval_minutes) or not 1 <= interval_minutes <= 1440:
        raise _invalid("[sync] interval_minutes must be an integer from 1 to 1440")

    search = data.get("search", {})
    if not isinstance(search, dict):
        raise _invalid("[search] must be a table")
    _check_no_unknown(search, {"mode", "qmd_bin"}, "[search]")
    search_mode = search.get("mode", DEFAULT_SEARCH_MODE)
    if search_mode not in SEARCH_MODES:
        raise _invalid(f"[search] mode must be one of {', '.join(SEARCH_MODES)}")
    search_qmd_bin = search.get("qmd_bin")
    if search_qmd_bin is not None and not isinstance(search_qmd_bin, str):
        raise _invalid("[search] qmd_bin must be a string")

    lint_raw = data.get("lint", {})
    if not isinstance(lint_raw, dict):
        raise _invalid("[lint] must be a table")
    _check_no_unknown(lint_raw, set(DEFAULT_LINT_CAPS), "[lint]")
    lint = dict(DEFAULT_LINT_CAPS)
    for cap, default in DEFAULT_LINT_CAPS.items():
        value = lint_raw.get(cap, default)
        if not _is_int(value) or value < 1:
            raise _invalid(f"[lint] {cap} must be a positive integer")
        lint[cap] = value

    timezone_name = data.get("timezone", "UTC")
    if not isinstance(timezone_name, str):
        raise _invalid("timezone must be an IANA timezone name")
    try:
        vault_timezone = timezone.utc if timezone_name == "UTC" else ZoneInfo(timezone_name)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise _invalid(f"unknown timezone {timezone_name!r}") from exc

    return Config(
        timezone=vault_timezone,
        vault_id=vault_id,
        schema_version=schema_version,
        approval=approval,
        owner_id=owner_id.strip() if isinstance(owner_id, str) else None,
        self_retire_enabled=self_retire_enabled,
        self_retire_window_hours=self_retire_window_hours,
        sync_interval_minutes=interval_minutes,
        search_mode=search_mode,
        search_qmd_bin=search_qmd_bin,
        lint=lint,
    )
