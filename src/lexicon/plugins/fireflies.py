"""Fireflies ingestion plugin for Lexicon (optional).

Fetches Fireflies transcripts over GraphQL and feeds them to the engine as
transcript capture records. The plugin owns credentials, the vendor format,
and the fetch/dedupe rules; the engine owns paths, validation, dedupe of
stored notes, and indexing.

Usage:
  lexicon fetch fireflies --account ACCOUNT [--since DATE | --day DATE]
      [--backfill-days N] [--emit-only]
  lexicon fireflies status --account ACCOUNT
  lexicon fireflies fetch-date YYYY-MM-DD --account ACCOUNT [--emit-only]
  lexicon fireflies fetch ID --account ACCOUNT [--emit-only]
  lexicon fireflies migrate [--account ACCOUNT] [--apply]

  --emit-only  Print records as JSON Lines instead of capturing them.
  The global --root selects the vault for capture (otherwise the engine
  resolves LEXICON_ROOT or walks up).

Credentials (per account) come from the environment, or from
`${XDG_CONFIG_HOME:-~/.config}/lexicon/plugins/fireflies.env`:

  FIREFLIES_API_KEY_<account>=...   # raw API key, sent as a bearer token
  AREA_<account>=...                # optional default area hint

``EMAIL_<account>`` is no longer required or read.

The plugin never reads credentials from the vault and never writes them
anywhere.

Fetch rules:
  * Listings dedupe by Fireflies ID only: distinct IDs always survive,
    even with the same title inside the same 15-minute window.
  * Meetings under 5 minutes are skipped.
  * ``fetch-date`` and ``lexicon fetch fireflies`` share one window fetch,
    so both store the same meeting at the same canonical path.
  * Without ``--since``/``--day``, ``lexicon fetch fireflies`` is the
    scheduled scan: it starts from the account's stored checkpoint (with
    overlap), backfills on first enablement and credential recovery, saves
    zero-sentence listings as pending (retried by ID even outside the
    overlap), and advances the checkpoint when no credential, detail-fetch,
    write, or pending-state error occurred (see
    ``lexicon.plugins.fireflies_checkpoint``).
  * Sparse transcripts are captured but flagged: when the sentence
    timestamps cover less than ``SPARSE_COVERAGE_THRESHOLD`` (1%) of the
    reported meeting length, the record carries ``"incomplete": true``, the
    note frontmatter gets ``incomplete: true``, and stderr prints one
    ``warning: Fireflies transcript <ID> looks incomplete ...`` line.

Each transcript becomes one record::

  {"kind": "transcript", "origin": "fireflies", "stable_id": <id>,
   "timestamp": <ISO UTC>, "title": <title>, "area": <area>?,
   "account": <account>, "body": <markdown>}

Without --emit-only, each record is captured in-process through the
engine capture path (the equivalent of ``lexicon capture --kind
transcript --origin fireflies --format record``). Notes land under
`Sources/Transcripts/Fireflies/<account>/YYYY-MM-DD_<Title>_<ID>.md`.

Stdlib only (``urllib.request`` for one GraphQL POST).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from lexicon.capture import capture as engine_capture
from lexicon.capture import fireflies_migrate
from lexicon.commands import capture as capture_cmd
from lexicon.errors import LexiconError
from lexicon.plugins import plugins_dir
from lexicon.vault import Vault

URL = "https://api.fireflies.ai/graphql"
ORIGIN = "fireflies"
MIN_DURATION_MIN = 5
GRAPHQL_TIMEOUT = 30
PACIFIC = ZoneInfo("America/Los_Angeles")

# Sparse-transcript rule (NOT-796). Units: Fireflies reports ``duration`` in
# minutes and sentence ``start_time``/``end_time`` in seconds from the start
# of the recording. Coverage = seconds covered by the union of sentence
# intervals / (reported duration minutes * 60). A meeting that passed the
# 5-minute listing filter but whose sentences cover under 1% of it (under
# 3 s of a 5-minute call, under 74 s of a 123-minute one) is not a quiet
# meeting: normal speech covers well over half of the recording, so 1%
# only trips when transcription stopped or never finished. The 123-minute
# meeting with one 5.5 s sentence that motivated this rule covers 0.07%.
SPARSE_COVERAGE_THRESHOLD = 0.01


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


def _raw_key(value: str) -> str:
    """The raw API key; a pasted ``Bearer `` prefix is dropped."""
    value = value.strip()
    if value[:7].lower() == "bearer ":
        value = value[7:].strip()
    return value


def get_config(account: str) -> dict:
    """Env: FIREFLIES_API_KEY_<account>; optional AREA_<account> (PROJECT_<account> fallback).

    The API key is the raw Fireflies key; it is sent as ``Bearer <key>``.
    """
    key = account.lower()
    area = (os.getenv(f"AREA_{key}") or os.getenv(f"PROJECT_{key}") or "").strip()
    return {
        "api_key": _raw_key(os.getenv(f"FIREFLIES_API_KEY_{key}") or ""),
        "area": area,
        "name": key,
    }


def validate_config(config: dict, account: str) -> None:
    """Raise when required variables are missing."""
    key = config["name"]
    missing = []
    if not config["api_key"]:
        missing.append(f"FIREFLIES_API_KEY_{key}")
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
    error = LexiconError("fireflies_api_error", message)
    error.status = status  # 401/403 mark a credential failure (checkpoint)
    return error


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


def _rate_limited(error: object) -> bool:
    if not isinstance(error, dict):
        return False
    extensions = error.get("extensions")
    values = [error.get("code"), error.get("message")]
    if isinstance(extensions, dict):
        values.append(extensions.get("code"))
    return any(
        isinstance(value, str) and value.lower().replace(" ", "_") == "too_many_requests"
        for value in values
    )


_NOT_FOUND_CODES = {"object_not_found", "not_found"}
_CREDENTIAL_CODES = {
    "invalid_api_key", "unauthenticated", "unauthorized", "forbidden",
    "auth_failed", "authentication_failed",
}


def _error_code(error: object) -> str:
    if not isinstance(error, dict):
        return ""
    extensions = error.get("extensions")
    code = extensions.get("code") if isinstance(extensions, dict) else None
    code = code or error.get("code") or ""
    return code.lower() if isinstance(code, str) else ""


def run_query(
    query: str, config: dict, variables: dict | None = None,
    timeout: int = GRAPHQL_TIMEOUT, allow_not_found: bool = False,
) -> dict:
    """Retry throttled requests before exposing a visible CLI failure.

    ``allow_not_found`` is only for lookups of specific transcript IDs, where a
    "not found" error means that detail is absent. Listings keep the default,
    so every GraphQL ``errors`` payload fails and cannot advance a checkpoint.
    """
    for delay in (5, 10, 20, 40):
        try:
            return _query_once(query, config, variables, timeout, allow_not_found)
        except LexiconError as exc:
            if exc.code != "fireflies_rate_limited":
                raise
            time.sleep(delay)
    return _query_once(query, config, variables, timeout, allow_not_found)


def _query_once(
    query: str, config: dict, variables: dict | None, timeout: int,
    allow_not_found: bool = False,
) -> dict:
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
    errors = body.get("errors")
    if isinstance(errors, list) and any(_rate_limited(error) for error in errors):
        raise LexiconError(
            "fireflies_rate_limited",
            f"Fireflies rate limit for {config['name']} (too_many_requests).",
        )
    if errors:
        # Fireflies reports most failures (bad key, server errors) as HTTP 200
        # with an ``errors`` payload. Only a transcript-ID lookup may treat
        # "not found" as a normal answer (the detail stays null); any other
        # error, and every error on a listing, must fail loudly so an empty
        # listing can never advance the scheduled checkpoint.
        items = errors if isinstance(errors, list) else [errors]
        codes = [_error_code(item) for item in items]
        if not (allow_not_found and all(code in _NOT_FOUND_CODES for code in codes)):
            credential = any(code in _CREDENTIAL_CODES for code in codes)
            raise _api_error(
                401 if credential else status, "GraphQL error", errors, config["name"]
            )
    return body.get("data") or {}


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
    min_duration_min: int = MIN_DURATION_MIN,
) -> tuple[list[dict], list[str]]:
    """Drop short meetings and repeated rows of the same Fireflies ID.

    Identity is the Fireflies ID only: recordings with distinct IDs are all
    kept, even with the same title inside the same 15-minute window.
    Returns (chosen_transcripts, ignored_short_descriptions) in listing
    order.
    """
    ignored = []
    chosen: list[dict] = []
    seen: set[str] = set()
    for item in transcripts:
        ident = item.get("id")
        if not ident or ident in seen:
            continue
        seen.add(ident)
        if item.get("duration") is not None and item["duration"] < min_duration_min:
            ignored.append(f"{item.get('title')} ({item['duration']} min)")
            continue
        chosen.append(item)
    return chosen, ignored


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def transcript_coverage(
    detail: dict, listed_duration: object = None
) -> dict | None:
    """Share of the reported meeting length covered by sentence timestamps.

    Returns ``{"duration_min", "covered_sec", "coverage", "sentences",
    "sparse"}`` or ``None`` when coverage cannot be judged: no positive
    duration (detail first, then the listing row), or no sentence carries
    usable ``start_time``/``end_time`` seconds. Overlapping sentence
    intervals count once.
    """
    duration_min = _number(detail.get("duration"))
    if duration_min is None or duration_min <= 0:
        duration_min = _number(listed_duration)
    if duration_min is None or duration_min <= 0:
        return None
    sentences = detail.get("sentences") or []
    intervals = []
    for sentence in sentences:
        start = _number(sentence.get("start_time"))
        end = _number(sentence.get("end_time"))
        if start is None or end is None or end < start:
            continue
        intervals.append((start, end))
    if not intervals:
        return None
    covered = 0.0
    cursor = None
    for start, end in sorted(intervals):
        if cursor is not None and start < cursor:
            start = cursor
        if end > start:
            covered += end - start
        cursor = end if cursor is None else max(cursor, end)
    coverage = covered / (duration_min * 60)
    return {
        "duration_min": duration_min,
        "covered_sec": covered,
        "coverage": coverage,
        "sentences": len(sentences),
        "sparse": coverage < SPARSE_COVERAGE_THRESHOLD,
    }


def pacific_label(ms: object) -> str:
    """Human-facing meeting start in PT, e.g. ``2026-12-08 21:25 PST``."""
    value = _number(ms)
    if value is None:
        return "unknown start"
    start = datetime.fromtimestamp(value / 1000, tz=timezone.utc).astimezone(PACIFIC)
    return start.strftime("%Y-%m-%d %H:%M %Z")


def sparse_warning(detail: dict, stats: dict) -> str:
    """One stderr line naming the transcript ID, PT start, and coverage."""
    return (
        f"warning: Fireflies transcript {detail.get('id')} looks incomplete: "
        f"{stats['sentences']} sentence(s) cover {stats['covered_sec']:.1f}s of "
        f"{stats['duration_min']:g} min ({stats['coverage']:.2%} < "
        f"{SPARSE_COVERAGE_THRESHOLD:.0%}); meeting {detail.get('title')!r} "
        f"started {pacific_label(detail.get('date'))}; captured with "
        "incomplete: true and will update in place when a later fetch "
        "returns more content."
    )


def build_record(
    detail: dict, area: str, account: str = "personal",
    listed_duration: object = None,
) -> dict | None:
    """Build a transcript capture record from a full transcript object.

    A materially sparse transcript (see ``transcript_coverage``) gets
    ``"incomplete": true``; the caller prints ``sparse_warning``.
    """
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
    stats = transcript_coverage(detail, listed_duration)
    if stats is not None and stats["sparse"]:
        record["incomplete"] = True
        print(sparse_warning(detail, stats), file=sys.stderr)
    return record


def fetch_detail(meeting_id: str, config: dict) -> dict | None:
    """Fetch one full transcript by Fireflies ID. Returns the detail or None."""
    query = """
    query GetTranscript($id: String!) {
      transcript(id: $id) {
        id, title, date, duration, participants, transcript_url
        sentences { speaker_name, text, start_time, end_time }
      }
    }
    """
    data = run_query(query, config, {"id": meeting_id}, allow_not_found=True)
    return data.get("transcript")


def lookup_meeting_starts(account: str, ids: list[str]) -> dict[str, datetime]:
    """Fetch only start times for historical notes, in bounded batches."""
    config = get_config(account)
    validate_config(config, account)
    starts = {}
    for offset in range(0, len(ids), 20):
        batch = ids[offset:offset + 20]
        variables = {f"id{i}": ident for i, ident in enumerate(batch)}
        definitions = ", ".join(f"${key}: String!" for key in variables)
        fields = "\n".join(f"{key}: transcript(id: ${key}) {{ date }}" for key in variables)
        data = run_query(
            f"query MeetingStarts({definitions}) {{ {fields} }}", config, variables,
            allow_not_found=True,
        )
        if not data:
            raise LexiconError("fireflies_api_error", f"No meeting date response for {account}.")
        for key, ident in variables.items():
            item = data.get(key)
            if item and isinstance(item.get("date"), (int, float)):
                starts[ident] = datetime.fromtimestamp(item["date"] / 1000, tz=timezone.utc)
    return starts


def iso_ms(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def day_window(date_str: str, zone=timezone.utc) -> tuple[datetime, datetime]:
    """UTC API bounds for one calendar day in the requested timezone."""
    start = parse_date(date_str).replace(tzinfo=zone)
    end = (start + timedelta(days=1)).astimezone(timezone.utc)
    return start.astimezone(timezone.utc), end - timedelta(milliseconds=1)


def since_window(
    date_str: str, now: datetime | None = None
) -> tuple[datetime, datetime]:
    """UTC window from the start of ``date_str`` through now."""
    start = parse_date(date_str).replace(tzinfo=timezone.utc)
    end = now or datetime.now(timezone.utc)
    if start > end:
        raise LexiconError(
            "invalid_params", f"--since {date_str} is in the future."
        )
    return start, end


def list_between(start: datetime, end: datetime, config: dict) -> list[dict]:
    """List transcript summaries in a UTC window (paginated past the 50-row cap)."""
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
                "fromDate": iso_ms(start),
                "toDate": iso_ms(end),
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


def list_for_date(date_str: str, config: dict) -> list[dict]:
    """List transcript summaries for one UTC date."""
    return list_between(*day_window(date_str), config)


def _capture_one(record: dict, vault: Vault) -> tuple[dict | None, str]:
    try:
        result = engine_capture(
            vault,
            kind="transcript",
            origin=ORIGIN,
            raw=json.dumps(record),
            fmt="record",
        )
    except LexiconError as exc:
        return None, f"error [{exc.code}]: {exc.message}"
    return result, capture_cmd.render(result)


def capture_record(record: dict, vault: Vault) -> tuple[bool, str]:
    """Capture one record through the engine (in-process). Returns (ok, output)."""
    result, output = _capture_one(record, vault)
    return result is not None, output


def emit_or_capture(
    records: list[dict], *, emit_only: bool, vault: Vault | None,
    stats: dict | None = None,
) -> int:
    """Print records as JSON Lines, or capture each through the engine.

    ``stats`` (optional) receives ``created``/``updated``/``exists`` and
    ``capture_failures`` counts.
    """
    stats = stats if stats is not None else {}
    if emit_only:
        for record in records:
            print(json.dumps(record))
        return 0
    assert vault is not None
    for key in ("created", "updated", "exists", "capture_failures"):
        stats.setdefault(key, 0)
    for record in records:
        result, output = _capture_one(record, vault)
        if output:
            print(output)
        if result is None:
            stats["capture_failures"] += 1
            continue
        if (result.get("sync") or {}).get("status") in ("conflict", "error"):
            stats["capture_failures"] += 1
        if result["created"]:
            stats["created"] += 1
        elif result.get("updated"):
            stats["updated"] += 1
        else:
            stats["exists"] += 1
    return 1 if stats["capture_failures"] else 0


def fetch_window_command(
    start: datetime,
    end: datetime,
    config: dict,
    *,
    emit_only: bool,
    vault: Vault | None,
    stats: dict | None = None,
    pending_ids: list[str] | None = None,
) -> int:
    """Fetch every transcript in a UTC window and emit or capture records.

    The single fetch path behind ``lexicon fireflies fetch-date`` and
    ``lexicon fetch fireflies``: list, dedupe by Fireflies ID, fetch each
    detail, and capture through the engine (canonical name, ID dedupe).
    Listing and detail errors propagate. ``stats`` (optional) receives
    ``listed``, ``chosen``, ``missing_details``, ``empty_transcripts``
    (listed but no sentences yet, so not captured) and the capture counts, so
    the scheduled fetch can tell whether the whole scan was captured.

    The scheduled scan also passes ``pending_ids``: Fireflies IDs that had
    zero sentences on earlier runs. Those outside the window are retried by
    ID so they are captured even after they fall outside the overlap; IDs
    already listed in this window are not fetched twice. ``stats`` then also
    receives ``empty_ids``, ``pending_retried``, ``pending_captured``, and
    ``pending_captured_ids`` for the checkpoint to persist and clear.
    ``--emit-only`` and on-demand windows never retry pending.
    """
    stats = stats if stats is not None else {}
    transcripts = list_between(start, end, config)
    chosen, ignored_short = dedup_transcripts(transcripts)
    stats.update(listed=len(transcripts), chosen=len(chosen), missing_details=0,
                 empty_transcripts=0, pending_retried=0, pending_captured=0,
                 empty_ids=[], pending_captured_ids=[])
    records: list[dict] = []
    skipped_empty = 0
    empty_ids: list[str] = []
    missing_ids: set[str] = set()
    chosen_ids: set[str] = set()
    for target in chosen:
        ident = target.get("id")
        if ident:
            chosen_ids.add(ident)
        detail = fetch_detail(target["id"], config)
        if detail is None:
            stats["missing_details"] += 1
            if ident:
                missing_ids.add(ident)
            print(
                f"warning: transcript {target['id']} not found; skipping",
                file=sys.stderr,
            )
            continue
        record = build_record(
            detail, config["area"], config["name"],
            listed_duration=target.get("duration"),
        )
        if record is None:
            skipped_empty += 1
            stats["empty_transcripts"] = skipped_empty
            if ident:
                empty_ids.append(ident)
            continue
        records.append(record)
    pending_captured_ids: list[str] = []
    if pending_ids and not emit_only and vault is not None:
        pending_before = sorted({pid for pid in pending_ids if isinstance(pid, str) and pid})
        window_captured = chosen_ids - set(empty_ids) - missing_ids
        for pid in pending_before:
            if pid in chosen_ids:
                if pid in window_captured:
                    pending_captured_ids.append(pid)
                continue
            stats["pending_retried"] += 1
            detail = fetch_detail(pid, config)
            if detail is None:
                stats["missing_details"] += 1
                print(
                    f"warning: pending transcript {pid} not found; skipping",
                    file=sys.stderr,
                )
                continue
            record = build_record(detail, config["area"], config["name"])
            if record is None:
                continue
            records.append(record)
            pending_captured_ids.append(pid)
        stats["pending_captured"] = len(pending_captured_ids)
        if stats["pending_retried"]:
            print(
                f"Retried {stats['pending_retried']} pending transcript(s) "
                "outside the window.",
                file=sys.stderr,
            )
    stats["empty_ids"] = sorted(set(empty_ids))
    stats["pending_captured_ids"] = sorted(set(pending_captured_ids))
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
    code = emit_or_capture(records, emit_only=emit_only, vault=vault, stats=stats)
    if code or emit_only:
        return code
    result = fireflies_migrate.apply(vault, archive_only=True, skip_conflicts=True)
    if result["groups"] or result["conflicts"]:
        print(fireflies_migrate.render(result), file=sys.stderr)
    return int(bool(result["conflicts"]) or
               (result.get("sync") or {}).get("status") in ("conflict", "error"))


def fetch_date_command(
    date_str: str, config: dict, *, emit_only: bool, vault: Vault | None
) -> int:
    """Fetch every transcript for one UTC date (same path as ``lexicon fetch``)."""
    start, end = day_window(date_str)
    return fetch_window_command(
        start, end, config, emit_only=emit_only, vault=vault
    )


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
