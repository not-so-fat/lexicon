"""Approval-queue records: ``Metadata/pending/<id>.json``.

Every triage operation writes one record, whatever its outcome, so retries
deduplicate on the stable operation ID and the owner can review proposed
diffs. The approval ticket builds ``pending``/``approve``/``reject`` on top
of this schema — keep the field names and statuses exact.
"""

from __future__ import annotations

import json
from pathlib import Path

from lexicon.errors import LexiconError
from lexicon.vault import Vault

PENDING_DIR = "Metadata/pending"

STATUSES = (
    "applied",
    "pending",
    "waiting",
    "declined",
    "duplicate",
    "invalid",
    "stale",
    "cancelled",
    "rejected",
    "superseded",
)

TERMINAL_STATUSES = frozenset(
    {"applied", "declined", "duplicate", "rejected", "cancelled", "superseded"}
)

OPEN_STATUSES = frozenset({"pending", "waiting", "invalid", "stale"})


def record_rel(op_id: str) -> str:
    """Vault-relative path of an operation's record file."""
    return f"{PENDING_DIR}/{op_id}.json"


def load_records(vault: Vault) -> list[dict]:
    """Load every record under ``Metadata/pending/``, sorted by operation ID.

    Raises ``invalid_record`` when a record file is not valid JSON or not an
    object. A missing pending directory means no records yet.
    """
    pending = vault.root / PENDING_DIR
    if not pending.is_dir():
        return []
    records: list[dict] = []
    for path in sorted(pending.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise LexiconError("invalid_record", f"cannot read {path.name}: {exc}") from exc
        if not isinstance(data, dict):
            raise LexiconError("invalid_record", f"{path.name} is not a JSON object")
        records.append(data)
    records.sort(key=lambda record: str(record.get("id", "")))
    return records


def read_record(vault: Vault, op_id: str) -> dict | None:
    """Return one record by operation ID, or ``None`` when absent."""
    path = vault.root / record_rel(op_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LexiconError("invalid_record", f"cannot read {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise LexiconError("invalid_record", f"{path.name} is not a JSON object")
    return data


def payload_matches(record: dict, change_type: str | None, target: str | None, payload: dict) -> bool:
    """Whether a resubmitted operation carries the identical payload.

    Identity is the change type, target, and type-specific payload — summary,
    sources, and prerequisites are metadata and do not affect it.
    """
    return (
        record.get("change_type") == change_type
        and record.get("target") == target
        and record.get("payload") == payload
    )


def dump_record(record: dict) -> str:
    """Serialize a record deterministically (field order as documented)."""
    return json.dumps(record, indent=2, ensure_ascii=False) + "\n"
