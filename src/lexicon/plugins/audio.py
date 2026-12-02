"""Audio transcription plugin for Lexicon (optional).

Transcribes a phone video or exported audio recording into the Manual
transcript tree through the ``audio-transcribe`` processor (NOT-741):

  lexicon audio transcribe FILE --title TITLE --area AREA [--language CODE]

Flow: the vault is resolved and inputs are validated before any remote
work. ``audio-transcribe FILE --id-only`` runs first (a local stable ID,
no upload); when that ID is already captured the existing note is
returned without a second upload. Otherwise ``audio-transcribe FILE --format json``
(with ``--language CODE`` when given) is run and its JSON response is
validated — record shape plus identity match against the ``--id-only``
result — then mapped into the existing transcript record model (kind
``transcript``, origin ``manual``) and captured with opt-in stable-ID-only
dedupe, so a repeat — renamed media, changed title/area/language — yields
the existing note instead of a revision, and concurrent transcribes of the
same audio still store one note. Sync and indexing stay on the normal
capture path.

The processor owns credentials, the vendor format, and the network. The
engine owns destination paths, validation, dedupe of stored notes, and
indexing.

Stdlib only. Subprocess argv lists only, never shell.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

from lexicon.capture import capture as engine_capture
from lexicon.capture.store import safe_id, scan_existing, transcript_dir
from lexicon.errors import LexiconError
from lexicon.vault import Vault
from lexicon.writes import write_session

ORIGIN = "manual"

EXECUTABLE = "audio-transcribe"

#: Override for the processor binary (a headless box install outside PATH).
EXECUTABLE_ENV_VAR = "AUDIO_TRANSCRIBE_BIN"

#: API key the processor reads (see docs/plugins/audio.md).
KEY_ENV_VAR = "ASSEMBLYAI_API_KEY"

#: Pinned processor install: the NOT-741 merge commit of the organizer repo.
PROCESSOR_PACKAGE = "audio-transcribe"
PROCESSOR_GIT_URL = "https://github.com/not-so-fat/hinotes_organizer.git"
PROCESSOR_SUBDIRECTORY = "audio_processor"
PROCESSOR_PIN = "2a466a38f602ec497df9d07344ff614b126ad1af"

#: Local probes stay quick; transcription itself is long-running and unbounded.
ID_ONLY_TIMEOUT = 120
PROBE_TIMEOUT = 10

LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,8}(-[A-Za-z0-9]{2,8})?$")

#: The processor's own leading YAML block (title/date/timestamp/source/
#: stable_id above its ``# Raw Transcript`` body). Capture renders
#: Lexicon's frontmatter separately, so this block must not reach the note.
_PROCESSOR_FRONTMATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL
)
_YAML_KEY_RE = re.compile(r"(?m)^[A-Za-z0-9_-]+:")


def processor_spec() -> str:
    """Return the pinned uv Git subdirectory spec for the processor."""
    return (
        f"{PROCESSOR_PACKAGE} @ git+{PROCESSOR_GIT_URL}"
        f"@{PROCESSOR_PIN}#subdirectory={PROCESSOR_SUBDIRECTORY}"
    )


def processor_install_argv() -> list[str]:
    """Return the exact processor install command (``uv`` on PATH)."""
    return ["uv", "tool", "install", processor_spec()]


def resolve_executable() -> str | None:
    """Return the processor binary, or None when it is not installed.

    ``AUDIO_TRANSCRIBE_BIN`` wins over PATH; an override pointing at a
    missing or non-executable file resolves to None.
    """
    override = (os.environ.get(EXECUTABLE_ENV_VAR) or "").strip()
    if override:
        candidate = os.path.expanduser(override)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
        return None
    return shutil.which(EXECUTABLE)


def _require_executable() -> str:
    exe = resolve_executable()
    if exe is not None:
        return exe
    override = (os.environ.get(EXECUTABLE_ENV_VAR) or "").strip()
    if override:
        detail = (
            f"{EXECUTABLE_ENV_VAR} {override!r} is not an executable file"
            " (need the audio-transcribe processor)"
        )
    else:
        detail = (
            f"{EXECUTABLE} not found"
            " (need the audio-transcribe processor;"
            " run `lexicon setup --with audio`)"
        )
    raise LexiconError("audio_unavailable", detail)


def _tail(text: str, limit: int = 500) -> str:
    stripped = (text or "").strip()
    if len(stripped) <= limit:
        return stripped
    return stripped[-limit:]


def _run(argv: list[str], timeout: int | None) -> subprocess.CompletedProcess:
    """Run the processor without a shell, mapping transport errors."""
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout
        )
    except FileNotFoundError as exc:
        raise LexiconError(
            "audio_unavailable", f"{argv[0]} not found: {exc}"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise LexiconError(
            "audio_failed", f"{argv[0]} timed out after {timeout}s"
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise LexiconError("audio_failed", f"{argv[0]} failed: {exc}") from exc


def stable_id_for(executable: str, media: str) -> str:
    """Return the processor's local stable ID for MEDIA (no upload)."""
    proc = _run([executable, media, "--id-only"], timeout=ID_ONLY_TIMEOUT)
    if proc.returncode != 0:
        detail = _tail(proc.stderr or proc.stdout) or "processor failed"
        raise LexiconError(
            "audio_failed", f"audio-transcribe --id-only failed: {detail}"
        )
    lines = [line for line in (proc.stdout or "").splitlines() if line.strip()]
    if len(lines) != 1:
        raise LexiconError(
            "audio_failed",
            "audio-transcribe --id-only must print one stable ID line",
        )
    return lines[0].strip()


def transcribe_response(
    executable: str, media: str, language: str | None
) -> dict:
    """Run the transcription request and return its parsed JSON response.

    Always requests ``--format json`` explicitly: the processor also
    speaks raw Markdown, which would fail JSON parsing after an upload.
    """
    argv = [executable, media, "--format", "json"]
    if language is not None:
        argv.extend(["--language", language])
    proc = _run(argv, timeout=None)
    if proc.returncode != 0:
        detail = _tail(proc.stderr or proc.stdout) or "processor failed"
        raise LexiconError(
            "audio_failed", f"audio-transcribe failed: {detail}"
        )
    try:
        response = json.loads((proc.stdout or "").strip() or "null")
    except json.JSONDecodeError as exc:
        raise LexiconError(
            "audio_failed", f"audio-transcribe response is not valid JSON: {exc}"
        ) from exc
    if not isinstance(response, dict):
        raise LexiconError(
            "audio_failed", "audio-transcribe response must be a JSON object"
        )
    return response


def strip_processor_frontmatter(body: str) -> str:
    """Remove the processor's leading YAML block, keep transcript Markdown.

    Only a leading ``---`` block containing a ``key:`` line is stripped;
    anything else (plain Markdown, a stray ``---`` rule) passes through.
    """
    match = _PROCESSOR_FRONTMATTER_RE.match(body)
    if match is None or not _YAML_KEY_RE.search(match.group(1)):
        return body
    return body[match.end():].lstrip("\n")


def build_record(
    response: dict,
    *,
    stable_id: str,
    title: str,
    area: str,
) -> dict:
    """Map a processor response into a transcript capture record.

    Validates the record shape and the identity: the response stable ID
    must match the ``--id-only`` result. CLI title and area always win.
    The processor's leading YAML block is stripped — capture renders
    Lexicon's own frontmatter — while its timestamp is retained.
    """
    raw_id = response.get("stable_id", response.get("id"))
    if not isinstance(raw_id, str) or not raw_id.strip():
        raise LexiconError(
            "invalid_record", "transcription response has no stable_id"
        )
    if raw_id.strip() != stable_id:
        raise LexiconError(
            "invalid_record",
            "transcription identity mismatch:"
            f" --id-only gave {stable_id!r}, response gave {raw_id.strip()!r}",
        )
    body = response.get("markdown")
    if not (isinstance(body, str) and body.strip()):
        body = response.get("body")
    if not (isinstance(body, str) and body.strip()):
        raise LexiconError(
            "invalid_record", "transcription response has no transcript markdown"
        )
    assert isinstance(body, str)
    body = strip_processor_frontmatter(body)
    if not body.strip():
        raise LexiconError(
            "invalid_record", "transcription response has no transcript markdown"
        )
    record: dict = {
        "kind": "transcript",
        "origin": ORIGIN,
        "stable_id": stable_id,
        "title": title,
        "body": body,
    }
    if area:
        record["area"] = area
    for key in ("timestamp", "created_at", "created", "recorded_at"):
        timestamp = response.get(key)
        if isinstance(timestamp, str) and timestamp.strip():
            record["timestamp"] = timestamp.strip()
            break
    return record


def validate_language(language: str | None) -> str | None:
    """Return the stripped language hint, or None when omitted."""
    if language is None:
        return None
    candidate = language.strip()
    if not candidate or not LANGUAGE_RE.fullmatch(candidate):
        raise LexiconError(
            "invalid_params", f"invalid language: {language!r} (want e.g. en)"
        )
    return candidate


def validate_inputs(
    media: str, title: str | None, area: str | None, language: str | None
) -> tuple[str, str, str, str | None]:
    """Validate CLI inputs before any remote work. Returns normalized values."""
    if not isinstance(media, str) or not media.strip():
        raise LexiconError("invalid_params", "media file is required")
    if not os.path.isfile(media):
        if not os.path.exists(media):
            raise LexiconError("not_found", f"no such media file: {media}")
        raise LexiconError("invalid_params", f"not a media file: {media}")
    final_title = title.strip() if isinstance(title, str) else ""
    if not final_title:
        raise LexiconError("invalid_params", "--title is required")
    final_area = area.strip() if isinstance(area, str) else ""
    if not final_area:
        raise LexiconError("invalid_params", "--area is required")
    return media, final_title, final_area, validate_language(language)


def transcribe_command(
    media: str,
    *,
    title: str,
    area: str,
    language: str | None,
    vault: Vault,
) -> dict:
    """Transcribe MEDIA into ``Sources/Transcripts/Manual/``.

    The caller resolves the vault first. Inputs are validated and the
    ``--id-only`` stable ID is resolved before any transcription request;
    a repeated stable ID yields the existing note with no second upload.
    """
    media, final_title, final_area, final_language = validate_inputs(
        media, title, area, language
    )
    executable = _require_executable()
    stable_id = stable_id_for(executable, media)

    # Fast path inside a serialized session: Hit returns the existing note
    # with normal sync/index results and no transcription request. A miss
    # releases the lock before the long network call; capture() then
    # re-checks by stable ID inside its own write session, so concurrent
    # transcribes of the same audio still store one note.
    with write_session(
        vault, f"audio transcribe {stable_id}"
    ) as session:
        existing = scan_existing(
            vault, transcript_dir(ORIGIN), safe_id(stable_id)
        )
        hit = existing[-1] if existing else None
    assert session.result is not None
    if hit is not None:
        return {
            "ok": True,
            "path": hit["rel"],
            "created": False,
            "revision": hit["revision"],
            "revision_of": None,
            "origin": ORIGIN,
            "stable_id": stable_id,
            "content_sha256": hit["content_sha256"],
            "sync": session.result["sync"],
            "index": session.result["index"],
        }

    response = transcribe_response(executable, media, final_language)
    record = build_record(
        response, stable_id=stable_id, title=final_title, area=final_area
    )
    return engine_capture(
        vault,
        kind="transcript",
        origin=ORIGIN,
        raw=json.dumps(record),
        fmt="record",
        dedupe="stable_id",
    )
