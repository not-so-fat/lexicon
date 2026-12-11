"""Per-account scan checkpoint for scheduled Fireflies fetches (NOT-798).

A scheduled ``lexicon fetch fireflies --account A`` (no ``--since`` or
``--day``) scans from the last fully successful scan instead of a fixed
"previous UTC day" window, so missed timer days, credential outages, and
restarts leave no gap:

* **checkpoint** — the UTC instant the last fully successful scan ran up
  to. It advances to the scan's end when listing and capture complete
  with no credential, detail-fetch, write, or pending-state error; listed
  transcripts that have no sentences yet are saved as pending and retried
  by ID, so they no longer block advancement.
* **incremental scan** — from ``checkpoint - overlap`` through now
  (``DEFAULT_OVERLAP_HOURS``, 48 h), so transcripts Fireflies finishes
  processing late are listed again.
* **backfill** — on first enablement (no checkpoint yet) and on the first
  run after a credential failure, the scan starts at
  ``min(now - backfill_days, checkpoint - overlap)``: the backfill bound
  (``DEFAULT_BACKFILL_DAYS``, 60) never truncates an older checkpoint's
  unscanned interval.
* **pending_empty** — Fireflies IDs of listed transcripts that had zero
  sentences. They are stored in the state file and retried by ID on later
  scheduled runs even after they fall outside the overlap window. A pending
  ID is cleared once its detail yields sentences and captures.

State lives outside the vault and survives restarts, one JSON file per
vault and account::

  ${XDG_STATE_HOME:-~/.local/state}/lexicon/<vault_id>/fireflies/<account>.json

The file also keeps ``last_outcome`` — the account-specific result of the
latest scheduled run — for the Agent Box bridge and watch
(``lexicon fireflies status --account A``).
"""

from __future__ import annotations

import fcntl
import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lexicon.errors import LexiconError

STATE_VERSION = 1
DEFAULT_BACKFILL_DAYS = 60
DEFAULT_OVERLAP_HOURS = 48
BACKFILL_ENV = "FIREFLIES_BACKFILL_DAYS"
PENDING_KEY = "pending_empty"


def state_base() -> Path:
    raw = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(raw).expanduser() / "lexicon"


def state_path(vault, account: str) -> Path:
    return state_base() / vault.vault_id / "fireflies" / f"{account}.json"


@contextmanager
def scan_lock(vault, account: str):
    """Serialize scheduled scans for this vault and Fireflies account."""
    path = state_path(vault, account).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + (
        f"{dt.microsecond // 1000:03d}Z"
    )


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _is_pending_list(value: object) -> bool:
    return (
        isinstance(value, list)
        and all(isinstance(item, str) and item for item in value)
    )


def load(vault, account: str) -> dict:
    """The stored state, or ``{}`` before the first scheduled run.

    A corrupt file raises ``checkpoint_corrupt`` rather than silently
    starting over: the operator decides (delete it to re-backfill).
    """
    path = state_path(vault, account)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LexiconError(
            "checkpoint_corrupt", f"Unreadable Fireflies checkpoint {path}: {exc}"
        ) from exc
    if not isinstance(data, dict) or (
        data.get("checkpoint") is not None and _parse(data["checkpoint"]) is None
    ):
        raise LexiconError("checkpoint_corrupt", f"Invalid Fireflies checkpoint {path}.")
    pending = data.get(PENDING_KEY, [])
    if PENDING_KEY in data and not _is_pending_list(pending):
        raise LexiconError("checkpoint_corrupt", f"Invalid Fireflies checkpoint {path}.")
    return data


def save(vault, account: str, state: dict) -> None:
    """Write the state atomically (temp file + rename)."""
    path = state_path(vault, account)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def backfill_days(value: int | None = None) -> int:
    """``--backfill-days``, else ``FIREFLIES_BACKFILL_DAYS``, else 60."""
    if value is None:
        raw = os.environ.get(BACKFILL_ENV, "").strip()
        if not raw:
            return DEFAULT_BACKFILL_DAYS
        try:
            value = int(raw)
        except ValueError as exc:
            raise LexiconError(
                "invalid_params", f"{BACKFILL_ENV} must be a whole number of days: {raw!r}"
            ) from exc
    if value < 1:
        raise LexiconError("invalid_params", "backfill days must be at least 1")
    return value


def plan_scan(
    state: dict,
    now: datetime,
    *,
    days: int = DEFAULT_BACKFILL_DAYS,
    overlap: timedelta = timedelta(hours=DEFAULT_OVERLAP_HOURS),
) -> dict:
    """Window and mode for a scheduled scan ending at ``now``."""
    checkpoint = _parse(state.get("checkpoint"))
    bound = now - timedelta(days=days)
    if state.get("credential_failure"):
        mode, reason = "backfill", "credential_recovery"
        start = min(bound, checkpoint - overlap) if checkpoint is not None else bound
    elif checkpoint is None:
        mode, reason, start = "backfill", "first_enablement", bound
    else:
        mode, reason, start = "incremental", None, checkpoint - overlap
    return {
        "mode": mode,
        "reason": reason,
        "start": min(start, now),
        "end": now,
        "checkpoint": checkpoint,
        "backfill_days": days,
    }


def is_credential_error(exc: BaseException) -> bool:
    """Missing key, or Fireflies rejecting the key (HTTP 401/403)."""
    if not isinstance(exc, LexiconError):
        return False
    if exc.code == "missing_config":
        return True
    return exc.code == "fireflies_api_error" and getattr(exc, "status", None) in (401, 403)


def _clean_ids(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return sorted({item for item in value if isinstance(item, str) and item})


def record(
    vault, account: str, state: dict, plan: dict | None, *,
    now: datetime, stats: dict | None = None, error: BaseException | None = None,
    exit_code: int = 0,
) -> dict:
    """Persist the run's outcome; advance the checkpoint on success.

    Success means no ``error``, a zero fetch ``exit_code`` (migration
    conflicts and sync errors return nonzero) and, in ``stats``, zero
    capture failures and zero listed transcripts whose detail could not be
    fetched. Listed transcripts with zero sentences are tolerated: their IDs
    are stored under ``pending_empty`` and retried by ID on later scheduled
    runs, so the checkpoint still advances. Credential, detail-fetch, write,
    and pending-state errors fail and leave the checkpoint unchanged.
    Returns the account-specific outcome (also stored as ``last_outcome``).
    """
    stats = dict(stats or {})
    before = state.get("checkpoint")
    pending_before = state.get(PENDING_KEY, [])
    if PENDING_KEY in state and not _is_pending_list(pending_before):
        raise LexiconError(
            "checkpoint_corrupt",
            f"Invalid Fireflies checkpoint {state_path(vault, account)}.",
        )
    pending_before_ids = _clean_ids(pending_before)
    empty_ids = _clean_ids(stats.get("empty_ids"))
    captured_ids = _clean_ids(stats.get("pending_captured_ids"))
    failed_items = (stats.get("capture_failures", 0) + stats.get("missing_details", 0))
    ok = error is None and not failed_items and exit_code == 0
    if ok:
        new_pending = sorted((set(pending_before_ids) - set(captured_ids)) | set(empty_ids))
    else:
        new_pending = sorted(set(pending_before_ids) | set(empty_ids))
    outcome: dict = {
        "account": account,
        "status": "ok" if ok else "failed",
        "at": _iso(now),
        "mode": plan["mode"] if plan else None,
        "reason": plan["reason"] if plan else None,
        "from": _iso(plan["start"]) if plan else None,
        "to": _iso(plan["end"]) if plan else None,
        "checkpoint_before": before,
        "checkpoint_after": before,
        "advanced": False,
        "credential_error": False,
        "error": None,
        **{key: stats[key] for key in (
            "listed", "chosen", "created", "updated", "exists",
            "capture_failures", "missing_details", "empty_transcripts",
            "pending_retried", "pending_captured",
        ) if key in stats},
        PENDING_KEY: len(new_pending),
    }
    new = {**state, "version": STATE_VERSION, "account": account, PENDING_KEY: new_pending}
    if ok:
        assert plan is not None
        outcome["checkpoint_after"] = _iso(plan["end"])
        outcome["advanced"] = True
        new.update(checkpoint=outcome["checkpoint_after"], last_success_at=_iso(now),
                   consecutive_failures=0, credential_failure=False)
    else:
        if error is not None:
            outcome["error"] = (
                error.to_dict() if isinstance(error, LexiconError)
                else {"code": type(error).__name__, "message": str(error)}
            )
        elif failed_items:
            outcome["error"] = {
                "code": "capture_incomplete",
                "message": f"{failed_items} listed transcript(s) were not captured",
            }
        else:
            outcome["error"] = {
                "code": "fetch_failed",
                "message": f"fetch exited with status {exit_code} "
                           "(migration conflict or sync error)",
            }
        credential = error is not None and is_credential_error(error)
        outcome["credential_error"] = credential
        new["consecutive_failures"] = int(state.get("consecutive_failures") or 0) + 1
        new["last_failure_at"] = _iso(now)
        if credential:
            new["credential_failure"] = True
    new["last_outcome"] = outcome
    save(vault, account, new)
    return outcome
