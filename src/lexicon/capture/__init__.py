"""``lexicon capture`` engine: parse exports, redact, dedupe, and store notes."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone, tzinfo

from lexicon.capture import formats, meeting_archive
from lexicon.capture.areas import validate_area
from lexicon.capture.fireflies_names import PACIFIC, canonical_filename, meeting_start, scan_ids
from lexicon.capture.formats import ACCOUNT_RE, ORIGIN_RE
from lexicon.capture.sanitize import (
    compile_redactions,
    hash_chat,
    hash_transcript,
    normalize_text,
    redact_text,
)
from lexicon.capture.store import (
    hash_simple_note,
    local_date,
    note_dir,
    parse_frontmatter,
    quote,
    render_chat_body,
    render_note,
    render_simple_note,
    scan_simple_existing,
    simple_stem,
    unique_filename,
    validate_simple_frontmatter,
)
from lexicon.capture.store import safe_id as _safe_id
from lexicon.capture.store import scan_existing, tier_dir, transcript_dir
from lexicon.errors import LexiconError
from lexicon.vault import Vault
from lexicon.writes import write_session

__all__ = [
    "AUTO_FORMATS",
    "FORMATS",
    "ORIGIN_RE",
    "SIMPLE_KINDS",
    "capture",
    "parse_frontmatter",
    "quote",
    "resolve_format",
    "safe_id",
]

FORMATS = (
    "auto",
    "record",
    "claude-jsonl",
    "codex-rollout",
    "cursor-stream-json",
    "cursor-markdown",
)

AUTO_FORMATS = {
    "claude-code": "claude-jsonl",
    "codex": "codex-rollout",
    "codex-run": "record",
    "cursor-cli": "cursor-stream-json",
    "cursor-ide": "cursor-markdown",
}

#: Plain-text note kinds: template-filled, area-registered, origin-optional.
SIMPLE_KINDS = ("meeting", "idea", "clipping")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

#: Fireflies transcripts use one canonical name per account and vendor ID.
FIREFLIES_ORIGIN = "fireflies"
FIREFLIES_DEFAULT_ACCOUNT = "personal"


def safe_id(stable_id: str) -> str:
    return _safe_id(stable_id)


def resolve_format(kind: str, origin: str, fmt: str) -> str:
    """Resolve ``auto`` to a concrete format and check kind compatibility."""
    if fmt not in FORMATS:
        raise LexiconError("invalid_format", f"unknown format: {fmt}")
    if fmt == "auto":
        if kind == "transcript":
            return "record"
        return AUTO_FORMATS.get(origin, "record")
    if fmt != "record" and kind != "chat":
        raise LexiconError(
            "invalid_record", f"format {fmt} only supports --kind chat"
        )
    return fmt


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _one_line(value: str) -> str:
    return " ".join(value.split())


def _resolve_simple_date(
    kind: str, date: str | None, captured: str, zone: tzinfo = timezone.utc
) -> str:
    """Explicit ``--date``, else the capture instant's date in ``zone``.

    ``zone`` is the vault timezone, so an idea captured at 6:31 PM in
    Los Angeles on December 8 is dated ``2026-12-08`` even though the UTC
    timestamp already reads December 9.
    """
    if date is None:
        return local_date(captured, zone)
    candidate = date.strip()
    if not _DATE_RE.match(candidate):
        raise LexiconError(
            "invalid_params", f"invalid date: {date!r} (want YYYY-MM-DD)"
        )
    try:
        datetime.strptime(candidate, "%Y-%m-%d")
    except ValueError:
        raise LexiconError(
            "invalid_params", f"invalid date: {date!r} (want YYYY-MM-DD)"
        ) from None
    return candidate


def _capture_simple(
    vault: Vault,
    *,
    kind: str,
    origin: str | None,
    raw: str,
    fmt: str,
    stable_id_override: str | None,
    area: str | None,
    title: str | None,
    redact: list[str] | None,
    now: str | None,
    account: str | None,
    source: str | None,
    url: str | None,
    date: str | None,
) -> dict:
    """Capture a meeting, idea, or clipping note.

    The input is plain text or Markdown. ``--title`` and a registered
    ``--area`` are required; ``--origin`` is optional. The matching
    packaged template is filled, required frontmatter and area membership
    are validated before any mutation, and repeating unchanged content
    returns the existing path instead of writing.
    """
    if account is not None:
        raise LexiconError(
            "invalid_params", "--account only supports --kind transcript"
        )
    if fmt not in FORMATS:
        raise LexiconError("invalid_format", f"unknown format: {fmt}")
    if origin is None or (isinstance(origin, str) and not origin.strip()):
        final_origin = None
    elif not ORIGIN_RE.fullmatch(origin):
        raise LexiconError("invalid_origin", f"invalid origin: {origin!r}")
    else:
        final_origin = origin

    final_title = _one_line(title) if isinstance(title, str) else ""
    if not final_title:
        raise LexiconError(
            "invalid_params", f"--title is required for --kind {kind}"
        )
    if area is None or not (isinstance(area, str) and area.strip()):
        raise LexiconError(
            "invalid_params", f"--area is required for --kind {kind}"
        )
    final_area = validate_area(vault, area)

    final_source = _one_line(source) if isinstance(source, str) else ""
    final_url = _one_line(url) if isinstance(url, str) else ""
    if kind != "clipping" and (final_source or final_url):
        raise LexiconError(
            "invalid_params", "--source/--url only support --kind clipping"
        )

    extra = compile_redactions(redact)
    body_text = redact_text(normalize_text(raw), extra)
    if body_text.strip() == "":
        raise LexiconError("invalid_record", f"{kind} input is empty")

    captured = now or _utc_now_iso()
    final_date = _resolve_simple_date(kind, date, captured, vault.config.timezone)
    content_sha256 = hash_simple_note(
        kind,
        final_title,
        final_area,
        body_text,
        final_source or None,
        final_url or None,
    )

    if stable_id_override is not None:
        stem_input = stable_id_override.strip()
        if not stem_input:
            raise LexiconError("invalid_record", "--id must be non-empty")
        base = _safe_id(stem_input)
        stable_id = stem_input
    else:
        base = simple_stem(final_date, final_title)
        stable_id = base

    dir_rel = note_dir(kind, final_area)
    note = render_simple_note(
        kind=kind,
        title=final_title,
        date=final_date,
        area=final_area,
        body=body_text,
        content_sha256=content_sha256,
        captured=captured,
        origin=final_origin,
        source=final_source or None,
        url=final_url or None,
    )
    validate_simple_frontmatter(note, kind)

    # Scan, dedupe decision, filename allocation, and write all happen
    # inside one serialized write session so concurrent captures cannot
    # pick the same destination or lose a note.
    with write_session(
        vault, f"capture {kind} {final_area} {final_title[:60]}"
    ) as session:
        existing = scan_simple_existing(vault, dir_rel, include_archive=kind == "meeting")
        hit = None
        for item in existing:
            if item["content_sha256"] == content_sha256:
                hit = item
                break
        rel = None
        if hit is None:
            destination = dir_rel
            if kind == "meeting":
                destination = _retained_directory(vault, dir_rel, final_date)
            filename = unique_filename(vault, destination, base)
            rel = f"{destination}/{filename}"
            session.write_text(rel, note)
    assert session.result is not None
    if hit is not None:
        return {
            "ok": True,
            "path": hit["rel"],
            "created": False,
            "revision": 1,
            "revision_of": None,
            "origin": final_origin,
            "stable_id": stable_id,
            "content_sha256": content_sha256,
            "sync": session.result["sync"],
            "index": session.result["index"],
        }
    assert rel is not None
    return {
        "ok": True,
        "path": rel,
        "created": True,
        "revision": 1,
        "revision_of": None,
        "origin": final_origin,
        "stable_id": stable_id,
        "content_sha256": content_sha256,
        "sync": session.result["sync"],
        "index": session.result["index"],
    }


def _retained_directory(vault: Vault, directory: str, created: str) -> str:
    try:
        destination = meeting_archive.destination(
            directory, created, meeting_archive.retention_cutoff()
        )
    except ValueError as exc:
        raise LexiconError("invalid_record", f"Invalid meeting date: {created!r}") from exc
    if vault.resolve_path(destination) != vault.root.resolve() / destination:
        raise LexiconError("path_collision", f"Meeting destination is redirected: {destination}")
    return destination


def _capture_fireflies(
    vault: Vault,
    *,
    dir_rel: str,
    stable_id: str,
    title: str,
    created: str,
    captured: str,
    content_sha256: str,
    body: str,
    area: str | None,
    started_at: str | None,
    incomplete: bool = False,
) -> dict:
    """Store a Fireflies transcript at its one canonical path.

    Identity is the Fireflies ID within the account folder: any note that
    already holds the ID — canonical, bare-ID, legacy ``date_title_ID``,
    a ``.r<n>`` revision, or a nested slash-created path — is returned
    unchanged, so repeats and recaptures after migration never add a
    second file. Otherwise the note is written as
    ``YYYY-MM-DD_<Title>_<ID>.md``. The scan and the write happen inside
    one serialized write session.

    The one exception is a note marked ``incomplete: true`` (a sparse
    capture): when a later fetch returns different content for the ID, the
    note is rewritten in place at its existing path with the next
    ``revision`` number, so grown content replaces the sparse copy without
    a duplicate file. ``incomplete`` is dropped once the new capture is no
    longer sparse.
    """
    filename = canonical_filename(created, title, stable_id)
    with write_session(vault, f"capture transcript fireflies {stable_id}") as session:
        if vault.resolve_path(dir_rel) != vault.root.resolve() / dir_rel:
            raise LexiconError("invalid_account", f"Fireflies account is redirected: {dir_rel}")
        destination_dir = _retained_directory(vault, dir_rel, created)
        rel = f"{destination_dir}/{filename}"
        existing = scan_ids(vault, dir_rel, stable_id)
        hit = None
        updated = False
        revision = 1
        if existing:
            canonical = [item for item in existing if item["rel"] == rel]
            hit = canonical[0] if canonical else existing[-1]
            if hit["incomplete"] and hit["content_sha256"] != content_sha256:
                updated = True
                revision = (hit["revision"] or 1) + 1
                session.write_text(
                    hit["rel"],
                    render_note(
                        kind="transcript",
                        origin=FIREFLIES_ORIGIN,
                        stable_id=stable_id,
                        title=title,
                        created=created,
                        captured=captured,
                        content_sha256=content_sha256,
                        revision=revision,
                        body=body,
                        area=area,
                        started_at=started_at,
                        incomplete=incomplete,
                    ),
                )
        else:
            destination = vault.root / rel
            if destination.is_symlink() or destination.exists():
                raise LexiconError("path_collision", f"Fireflies target already exists: {rel}")
            note = render_note(
                kind="transcript",
                origin=FIREFLIES_ORIGIN,
                stable_id=stable_id,
                title=title,
                created=created,
                captured=captured,
                content_sha256=content_sha256,
                revision=1,
                body=body,
                area=area,
                started_at=started_at,
                incomplete=incomplete,
            )
            session.write_text(rel, note)
    assert session.result is not None
    if hit is not None and not updated:
        revision = hit["revision"]
        incomplete = hit["incomplete"]
    return {
        "ok": True,
        "path": hit["rel"] if hit is not None else rel,
        "created": hit is None,
        "updated": updated,
        "incomplete": incomplete,
        "revision": revision,
        "revision_of": None,
        "origin": FIREFLIES_ORIGIN,
        "stable_id": stable_id,
        "content_sha256": content_sha256,
        "sync": session.result["sync"],
        "index": session.result["index"],
    }


def capture(
    vault: Vault,
    *,
    kind: str,
    origin: str | None = None,
    raw: str,
    fmt: str = "auto",
    stable_id_override: str | None = None,
    area: str | None = None,
    title: str | None = None,
    redact: list[str] | None = None,
    now: str | None = None,
    account: str | None = None,
    source: str | None = None,
    url: str | None = None,
    date: str | None = None,
    dedupe: str = "content",
) -> dict:
    """Capture an export into the vault, deduplicating by content hash.

    ``dedupe="stable_id"`` is an opt-in for flows whose stable ID already
    identifies the content (audio transcription): any existing note with
    the same stable ID is returned as-is, even when the new bytes differ,
    so repeats never grow revisions. The default ``"content"`` keeps the
    standard content-hash dedupe and revision semantics for all existing
    callers.
    """
    if dedupe not in ("content", "stable_id"):
        raise LexiconError("invalid_params", f"unknown dedupe mode: {dedupe!r}")
    if kind in SIMPLE_KINDS:
        if dedupe != "content":
            raise LexiconError(
                "invalid_params",
                'dedupe="stable_id" only supports --kind chat|transcript',
            )
        return _capture_simple(
            vault,
            kind=kind,
            origin=origin,
            raw=raw,
            fmt=fmt,
            stable_id_override=stable_id_override,
            area=area,
            title=title,
            redact=redact,
            now=now,
            account=account,
            source=source,
            url=url,
            date=date,
        )
    if kind not in ("chat", "transcript"):
        raise LexiconError("invalid_kind", f"unknown kind: {kind}")
    if source is not None or url is not None or date is not None:
        raise LexiconError(
            "invalid_params",
            "--source/--url/--date only support --kind meeting|idea|clipping",
        )
    if origin is None:
        raise LexiconError(
            "invalid_params", "--origin is required for --kind chat|transcript"
        )
    if not ORIGIN_RE.fullmatch(origin):
        raise LexiconError("invalid_origin", f"invalid origin: {origin!r}")
    if account is not None:
        if kind == "chat":
            raise LexiconError(
                "invalid_params", "--account only supports --kind transcript"
            )
        if not isinstance(account, str) or not ACCOUNT_RE.fullmatch(account):
            raise LexiconError("invalid_params", f"invalid account: {account!r}")
    resolved = resolve_format(kind, origin, fmt)

    if resolved == "record":
        parsed = formats.parse_record(raw, kind)
    elif resolved == "claude-jsonl":
        parsed = formats.parse_claude_jsonl(raw)
    elif resolved == "codex-rollout":
        parsed = formats.parse_codex_rollout(raw)
    elif resolved == "cursor-stream-json":
        parsed = formats.parse_cursor_stream_json(raw)
    elif resolved == "cursor-markdown":
        parsed = formats.parse_cursor_markdown(raw)
    else:  # pragma: no cover - resolve_format guards this
        raise LexiconError("invalid_format", f"unknown format: {resolved}")

    if resolved == "record" and parsed.origin is not None and parsed.origin != origin:
        raise LexiconError(
            "invalid_record",
            f"record origin {parsed.origin!r} does not match --origin {origin!r}",
        )

    if stable_id_override is not None:
        stable_id = stable_id_override.strip()
        if not stable_id:
            raise LexiconError("invalid_record", "--id must be non-empty")
    elif parsed.stable_id is not None:
        stable_id = parsed.stable_id.strip()
        if not stable_id:
            raise LexiconError("invalid_record", "stable ID is empty")
    elif resolved == "cursor-markdown":
        stable_id = f"cap-{uuid.uuid4().hex}"
    else:
        raise LexiconError(
            "invalid_record", f"{resolved} export has no session ID (pass --id)"
        )

    if kind == "transcript" and origin == FIREFLIES_ORIGIN:
        final_title = title if title is not None else parsed.title
        if final_title is None:
            final_title = f"{origin} {stable_id}"
    elif title is not None and title.strip():
        final_title = title.strip()
    elif getattr(parsed, "title", None):
        final_title = parsed.title or ""
    else:
        final_title = f"{origin} {stable_id}"

    if area is not None:
        final_area = area.strip() or None
    else:
        final_area = getattr(parsed, "area", None)

    extra = compile_redactions(redact)

    if kind == "chat":
        assert isinstance(parsed, formats.ParsedChat)
        turns: list[tuple[str, str, str | None]] = []
        for turn in parsed.turns:
            text = redact_text(normalize_text(turn.text), extra)
            if text.strip() == "":
                continue
            turns.append((turn.speaker, text, turn.at))
        if not turns:
            raise LexiconError("invalid_record", "no turns left after normalization")
        content_sha256 = hash_chat([[speaker, text] for speaker, text, _ in turns])
        body = render_chat_body(turns)
    else:
        assert isinstance(parsed, formats.ParsedTranscript)
        body_text = redact_text(normalize_text(parsed.body), extra)
        if body_text.strip() == "":
            raise LexiconError("invalid_record", "transcript body is empty")
        content_sha256 = hash_transcript(body_text)
        body = body_text + "\n"

    if kind == "transcript" and origin == FIREFLIES_ORIGIN and not parsed.created:
        raise LexiconError("invalid_record", "Fireflies transcripts require a meeting date")
    captured = now or _utc_now_iso()
    created = parsed.created or captured[:10]

    safe = _safe_id(stable_id)
    if kind == "transcript":
        assert isinstance(parsed, formats.ParsedTranscript)
        final_account = account if account is not None else parsed.account
        if origin == FIREFLIES_ORIGIN and not final_account:
            # Fireflies notes always live under an account folder; records
            # without one belong to the default ``personal`` account, the
            # same default the fetch commands use.
            final_account = FIREFLIES_DEFAULT_ACCOUNT
        dir_rel = transcript_dir(origin, final_account)
    else:
        dir_rel = f"{tier_dir(kind)}/{origin}"

    # Scan, dedupe decision, revision allocation, and write all happen inside
    # one serialized write session so concurrent captures cannot pick the
    # same destination or lose a revision.
    start = meeting_start(parsed.timestamp) if kind == "transcript" else None
    local_date = start.astimezone(PACIFIC).date().isoformat() if start else created
    if kind == "transcript" and origin == FIREFLIES_ORIGIN:
        return _capture_fireflies(
            vault,
            started_at=start.isoformat() if start is not None else None,
            dir_rel=dir_rel,
            stable_id=stable_id,
            title=final_title,
            created=local_date,
            captured=captured,
            content_sha256=content_sha256,
            body=body,
            area=final_area,
            incomplete=parsed.incomplete,
        )

    with write_session(vault, f"capture {kind} {origin} {stable_id}") as session:
        existing = scan_existing(vault, dir_rel, safe, include_archive=kind == "transcript")
        hit = None
        if dedupe == "stable_id":
            # Opt-in identity dedupe at the serialized write boundary:
            # any note with this stable ID wins, whatever the new bytes
            # are, so concurrent repeats still store a single note.
            if existing:
                hit = existing[-1]
        else:
            for item in existing:
                if item["content_sha256"] == content_sha256:
                    hit = item
                    break
        if hit is None:
            if not existing:
                filename = f"{safe}.md"
                revision = 1
                previous = None
                revision_of = None
            else:
                prior = existing[-1]
                revision = prior["sort_revision"] + 1
                if revision < 2:
                    revision = 2
                filename = f"{safe}.r{revision}.md"
                previous = f"[[{prior['stem']}]]"
                revision_of = prior["rel"]
            destination = dir_rel
            if kind == "transcript":
                destination = _retained_directory(vault, dir_rel, local_date)
            rel = f"{destination}/{filename}"
            note = render_note(
                kind=kind,
                origin=origin,
                stable_id=stable_id,
                title=final_title,
                created=created,
                captured=captured,
                content_sha256=content_sha256,
                revision=revision,
                body=body,
                area=final_area,
                previous=previous,
                started_at=start.isoformat() if start else None,
            )
            session.write_text(rel, note)
    assert session.result is not None
    if hit is not None:
        return {
            "ok": True,
            "path": hit["rel"],
            "created": False,
            "revision": hit["revision"],
            "revision_of": None,
            "origin": origin,
            "stable_id": stable_id,
            "content_sha256": content_sha256,
            "sync": session.result["sync"],
            "index": session.result["index"],
        }
    return {
        "ok": True,
        "path": rel,
        "created": True,
        "revision": revision,
        "revision_of": revision_of,
        "origin": origin,
        "stable_id": stable_id,
        "content_sha256": content_sha256,
        "sync": session.result["sync"],
        "index": session.result["index"],
    }
