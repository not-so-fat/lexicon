"""``lexicon capture`` engine: parse exports, redact, dedupe, and store notes."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from lexicon.capture import formats
from lexicon.capture.formats import ACCOUNT_RE, ORIGIN_RE
from lexicon.capture.sanitize import (
    compile_redactions,
    hash_chat,
    hash_transcript,
    normalize_text,
    redact_text,
)
from lexicon.capture.store import parse_frontmatter, quote, render_chat_body, render_note
from lexicon.capture.store import safe_id as _safe_id
from lexicon.capture.store import scan_existing, tier_dir, transcript_dir
from lexicon.errors import LexiconError
from lexicon.vault import Vault
from lexicon.writes import write_session

__all__ = [
    "AUTO_FORMATS",
    "FORMATS",
    "ORIGIN_RE",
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


def capture(
    vault: Vault,
    *,
    kind: str,
    origin: str,
    raw: str,
    fmt: str = "auto",
    stable_id_override: str | None = None,
    area: str | None = None,
    title: str | None = None,
    redact: list[str] | None = None,
    now: str | None = None,
    account: str | None = None,
) -> dict:
    """Capture an export into the vault, deduplicating by content hash."""
    if kind not in ("chat", "transcript"):
        raise LexiconError("invalid_kind", f"unknown kind: {kind}")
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

    if title is not None and title.strip():
        final_title = title.strip()
    elif getattr(parsed, "title", None):
        final_title = parsed.title or ""
    else:
        final_title = f"{origin} {stable_id}"
    if not final_title:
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

    captured = now or _utc_now_iso()
    created = parsed.created or captured[:10]

    safe = _safe_id(stable_id)
    if kind == "transcript":
        assert isinstance(parsed, formats.ParsedTranscript)
        final_account = account if account is not None else parsed.account
        dir_rel = transcript_dir(origin, final_account)
    else:
        dir_rel = f"{tier_dir(kind)}/{origin}"

    # Scan, dedupe decision, revision allocation, and write all happen inside
    # one serialized write session so concurrent captures cannot pick the
    # same destination or lose a revision.
    with write_session(vault, f"capture {kind} {origin} {stable_id}") as session:
        existing = scan_existing(vault, dir_rel, safe)
        hit = None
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
            rel = f"{dir_rel}/{filename}"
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
