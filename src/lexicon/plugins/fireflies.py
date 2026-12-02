"""Fireflies ingestion plugin for Lexicon (optional).

Fetches Fireflies transcripts over GraphQL and feeds them to the engine as
transcript capture records. The plugin owns credentials, the vendor format,
and the fetch/dedupe rules; the engine owns paths, validation, dedupe of
stored notes, and indexing.

Usage:
  lexicon fireflies fetch-date YYYY-MM-DD --account ACCOUNT [--emit-only]
  lexicon fireflies fetch ID --account ACCOUNT [--emit-only]

  --emit-only  Print records as JSON Lines instead of capturing them.
  The global --root selects the vault for capture (otherwise the engine
  resolves LEXICON_ROOT or walks up).

Credentials (per account) come from the environment, or from
`${XDG_CONFIG_HOME:-~/.config}/lexicon/plugins/fireflies.env`:

  FIREFLIES_API_KEY_<account>=...
  EMAIL_<account>=...
  AREA_<account>=...        # optional default area hint

The plugin never reads credentials from the vault and never writes them
anywhere.

Fetch rules (kept from the original collector):
  * One transcript per logical meeting: same title plus a 15-minute time
    bucket. When several recordings exist, prefer the one whose
    organizer_email matches EMAIL_<account>; otherwise keep the first.
  * Meetings under 5 minutes are skipped.

Each transcript becomes one record::

  {"kind": "transcript", "origin": "fireflies", "stable_id": <id>,
   "timestamp": <ISO UTC>, "title": <title>, "area": <area>?,
   "account": <account>, "body": <markdown>}

Without --emit-only, each record is captured in-process through the
engine capture path (the equivalent of ``lexicon capture --kind
transcript --origin fireflies --format record``). Notes land under
`Sources/Transcripts/Fireflies/<account>/`.

Stdlib only (``urllib.request`` for one GraphQL POST).
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

from lexicon.capture import capture as engine_capture
from lexicon.commands import capture as capture_cmd
from lexicon.errors import LexiconError
from lexicon.plugins import plugins_dir
from lexicon.vault import Vault

URL = "https://api.fireflies.ai/graphql"
ORIGIN = "fireflies"
MIN_DURATION_MIN = 5
TIME_BUCKET_MS = 15 * 60 * 1000
GRAPHQL_TIMEOUT = 30


def plugin_env_path() -> str:
    """Config file holding credentials. Always outside any vault."""
    return str(plugins_dir() / "fireflies.env")


def load_plugin_env(path: str | None = None) -> None:
    """Load KEY=VALUE lines from the plugin env file without overriding."""
    path = path or plugin_env_path()
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def get_config(account: str) -> dict:
    """Env: FIREFLIES_API_KEY_<account>, EMAIL_<account>; optional AREA_<account> (PROJECT_<account> fallback)."""
    key = account.lower()
    area = (os.getenv(f"AREA_{key}") or os.getenv(f"PROJECT_{key}") or "").strip()
    return {
        "api_key": (os.getenv(f"FIREFLIES_API_KEY_{key}") or "").strip(),
        "email": (os.getenv(f"EMAIL_{key}") or "").strip(),
        "area": area,
        "name": key,
    }


def validate_config(config: dict, account: str) -> None:
    """Raise when required variables are missing."""
    key = config["name"]
    missing = []
    if not config["api_key"]:
        missing.append(f"FIREFLIES_API_KEY_{key}")
    if not config["email"]:
        missing.append(f"EMAIL_{key}")
    if not missing:
        return
    raise LexiconError(
        "missing_config",
        f"Configuration error for account '{account}': missing or empty "
        f"{', '.join(missing)}; set them in the environment or in "
        f"{plugin_env_path()} (see docs/plugins/fireflies.md).",
    )


def _api_error(status: int, reason: str, detail: object, account: str) -> LexiconError:
    message = f"API request failed ({status} {reason}). {detail}"
    if status in (401, 403):
        message += (
            f" Check that FIREFLIES_API_KEY_{account} is correct and not expired."
        )
    return LexiconError("fireflies_api_error", message)


def _error_body(raw: bytes) -> object:
    try:
        text = raw.decode("utf-8", errors="replace")
    except Exception:
        return ""
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return text.strip()
    if isinstance(parsed, dict):
        return parsed.get("errors", parsed) or text.strip()
    return parsed


def run_query(
    query: str, config: dict, variables: dict | None = None,
    timeout: int = GRAPHQL_TIMEOUT,
) -> dict:
    """POST one GraphQL query. Raises LexiconError on transport or API errors."""
    if not config["api_key"]:
        validate_config(config, config["name"])
    payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    request = urllib.request.Request(
        URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    request.add_unredirected_header("Authorization", f"Bearer {config['api_key']}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200) or 200)
            raw = response.read()
            headers = getattr(response, "headers", None)
            content_type = headers.get("content-type", "") if headers else ""
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
        except Exception:
            raw = b""
        raise _api_error(
            exc.code, exc.reason or "", _error_body(raw), config["name"]
        ) from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise LexiconError(
            "fireflies_unavailable", f"API request failed: {reason}"
        ) from exc
    body: dict = {}
    if content_type.startswith("application/json"):
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
        except (ValueError, TypeError) as exc:
            raise LexiconError(
                "fireflies_api_error",
                f"API request failed ({status}): invalid JSON response.",
            ) from exc
        if isinstance(parsed, dict):
            body = parsed
    if status >= 400:
        raise _api_error(
            status, "", body.get("errors", body) if body else "", config["name"]
        )
    return body.get("data", {})


def parse_date(date_str: str) -> datetime:
    """Return datetime for date_str. Raise on a wrong format."""
    if not date_str or not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str.strip()):
        raise LexiconError(
            "invalid_params", "Invalid date. Use YYYY-MM-DD (e.g. 2026-02-17)."
        )
    try:
        return datetime.strptime(date_str.strip(), "%Y-%m-%d")
    except ValueError as exc:
        raise LexiconError(
            "invalid_params",
            f"Invalid date '{date_str}'. Use YYYY-MM-DD (e.g. 2026-02-17).",
        ) from exc


def dedup_transcripts(
    transcripts: list[dict],
    priority_email: str,
    min_duration_min: int = MIN_DURATION_MIN,
    time_bucket_ms: int = TIME_BUCKET_MS,
) -> tuple[list[dict], list[str]]:
    """
    One transcript per logical meeting (same title + same 15-min time bucket).
    Prefer the recording where organizer_email == priority_email; else first in group.
    Returns (chosen_transcripts, ignored_short_descriptions).
    """
    ignored = []
    grouped: dict[tuple, list[dict]] = {}
    for item in transcripts:
        if item.get("duration") is not None and item["duration"] < min_duration_min:
            ignored.append(f"{item['title']} ({item['duration']} min)")
            continue
        bucket = (item["date"] // time_bucket_ms) * time_bucket_ms
        key = (item["title"], bucket)
        grouped.setdefault(key, []).append(item)
    chosen = [
        next(
            (m for m in meetings if m.get("organizer_email") == priority_email),
            meetings[0],
        )
        for meetings in grouped.values()
    ]
    return chosen, ignored


def build_record(
    detail: dict, area: str, account: str = "personal"
) -> dict | None:
    """Build a transcript capture record from a full transcript object."""
    sentences = detail.get("sentences") or []
    lines = [
        f"{s.get('speaker_name', '')}: {s.get('text', '')}" for s in sentences
    ]
    body = "\n".join(lines).strip()
    if not body:
        return None
    timestamp = datetime.fromtimestamp(
        detail["date"] / 1000, tz=timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    record: dict = {
        "kind": "transcript",
        "origin": ORIGIN,
        "stable_id": detail["id"],
        "timestamp": timestamp,
        "title": detail["title"],
        "body": body,
        "account": account,
    }
    if area:
        record["area"] = area
    return record


def fetch_detail(meeting_id: str, config: dict) -> dict | None:
    """Fetch one full transcript by Fireflies ID. Returns the detail or None."""
    query = """
    query GetTranscript($id: String!) {
      transcript(id: $id) {
        id, title, date, participants, transcript_url
        sentences { speaker_name, text }
      }
    }
    """
    data = run_query(query, config, {"id": meeting_id})
    return data.get("transcript")


def list_for_date(date_str: str, config: dict) -> list[dict]:
    """List transcript summaries for a date (paginated past the 50-row cap)."""
    dt = parse_date(date_str)
    from_date = dt.replace(hour=0, minute=0, second=0, microsecond=0).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z"
    )
    to_date = dt.replace(hour=23, minute=59, second=59, microsecond=999000).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z"
    )
    query = """
    query GetTranscripts($fromDate: DateTime, $toDate: DateTime, $limit: Int!, $skip: Int!) {
      transcripts(fromDate: $fromDate, toDate: $toDate, limit: $limit, skip: $skip) {
        id, title, date, organizer_email, duration, transcript_url
      }
    }
    """
    page_size = 50
    transcripts: list[dict] = []
    skip = 0
    while True:
        data = run_query(
            query,
            config,
            {
                "fromDate": from_date,
                "toDate": to_date,
                "limit": page_size,
                "skip": skip,
            },
        )
        batch = data.get("transcripts") or []
        transcripts.extend(batch)
        if len(batch) < page_size:
            break
        skip += page_size
    return transcripts


def capture_record(record: dict, vault: Vault) -> tuple[bool, str]:
    """Capture one record through the engine (in-process). Returns (ok, output)."""
    try:
        result = engine_capture(
            vault,
            kind="transcript",
            origin=ORIGIN,
            raw=json.dumps(record),
            fmt="record",
        )
    except LexiconError as exc:
        return False, f"error [{exc.code}]: {exc.message}"
    return True, capture_cmd.render(result)


def emit_or_capture(
    records: list[dict], *, emit_only: bool, vault: Vault | None
) -> int:
    """Print records as JSON Lines, or capture each through the engine."""
    if emit_only:
        for record in records:
            print(json.dumps(record))
        return 0
    assert vault is not None
    failures = 0
    for record in records:
        ok, output = capture_record(record, vault)
        if output:
            print(output)
        if not ok:
            failures += 1
    return 1 if failures else 0


def fetch_date_command(
    date_str: str, config: dict, *, emit_only: bool, vault: Vault | None
) -> int:
    """Fetch every transcript for a date, dedupe, and emit or capture records."""
    transcripts = list_for_date(date_str, config)
    chosen, ignored_short = dedup_transcripts(transcripts, config["email"])
    records: list[dict] = []
    skipped_empty = 0
    for target in chosen:
        detail = fetch_detail(target["id"], config)
        if detail is None:
            print(
                f"warning: transcript {target['id']} not found; skipping",
                file=sys.stderr,
            )
            continue
        record = build_record(detail, config["area"], config["name"])
        if record is None:
            skipped_empty += 1
            continue
        records.append(record)
    if ignored_short:
        print(
            f"Ignored {len(ignored_short)} short meeting(s): "
            + ", ".join(ignored_short),
            file=sys.stderr,
        )
    if skipped_empty:
        print(
            f"Skipped {skipped_empty} transcript(s) with no sentences.",
            file=sys.stderr,
        )
    return emit_or_capture(records, emit_only=emit_only, vault=vault)


def fetch_command(
    meeting_id: str, config: dict, *, emit_only: bool, vault: Vault | None
) -> int:
    """Fetch one transcript by ID and emit or capture its record."""
    detail = fetch_detail(meeting_id, config)
    if detail is None:
        print(f"Transcript not found: {meeting_id}", file=sys.stderr)
        return 1
    record = build_record(detail, config["area"], config["name"])
    if record is None:
        print(f"Transcript {meeting_id} has no sentences.", file=sys.stderr)
        return 1
    return emit_or_capture([record], emit_only=emit_only, vault=vault)
