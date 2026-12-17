"""Export-format parsers. Every parser treats input as data only."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from lexicon.errors import LexiconError

ORIGIN_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
ACCOUNT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
ACTOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")

ACTOR_ENV_VAR = "LEXICON_ACTOR"


def resolve_actor(explicit: str | None = None) -> str | None:
    """Resolve the caller actor: explicit value wins, else ``LEXICON_ACTOR``.

    ``None`` (no explicit value and no usable environment value) means no
    actor was supplied. A supplied value that fails :data:`ACTOR_RE`
    raises ``invalid_actor`` instead of falling back.
    """
    raw: object = explicit
    if raw is None:
        raw = os.environ.get(ACTOR_ENV_VAR)
        if raw is None:
            return None
        raw = raw.strip() if isinstance(raw, str) else raw
        if raw == "":
            return None
    if not isinstance(raw, str):
        raise LexiconError("invalid_actor", f"invalid actor: {raw!r}")
    value = raw.strip()
    if not value:
        raise LexiconError("invalid_actor", f"invalid actor: {raw!r}")
    if not ACTOR_RE.fullmatch(value):
        raise LexiconError("invalid_actor", f"invalid actor: {raw!r}")
    return value


@dataclass
class Turn:
    speaker: str
    text: str
    at: str | None = None


@dataclass
class ParsedChat:
    turns: list[Turn] = field(default_factory=list)
    stable_id: str | None = None
    title: str | None = None
    area: str | None = None
    created: str | None = None
    origin: str | None = None


@dataclass
class ParsedTranscript:
    body: str = ""
    stable_id: str | None = None
    title: str | None = None
    area: str | None = None
    created: str | None = None
    origin: str | None = None
    account: str | None = None
    timestamp: str | None = None
    incomplete: bool = False


def _invalid(message: str) -> LexiconError:
    return LexiconError("invalid_record", message)


def _date_of(value: object) -> str | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    prefix = value[:10]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", prefix):
        return prefix
    return None


def _opt_str(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _invalid("optional field must be a string")
    stripped = value.strip()
    return stripped if stripped else None


def _json_lines(raw: str, label: str) -> list[dict]:
    lines = []
    for number, line in enumerate(raw.splitlines(), start=1):
        if line.strip() == "":
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise _invalid(f"{label} line {number} is not valid JSON: {exc}") from exc
        if not isinstance(obj, dict):
            raise _invalid(f"{label} line {number} must be a JSON object")
        lines.append(obj)
    if not lines:
        raise _invalid(f"{label} input is empty")
    return lines


# ---------------------------------------------------------------------------
# record (JSON, single object)
# ---------------------------------------------------------------------------


def parse_record(raw: str, expected_kind: str) -> ParsedChat | ParsedTranscript:
    try:
        data = json.loads(raw.strip() or "null")
    except json.JSONDecodeError as exc:
        raise _invalid(f"record is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise _invalid("record must be a JSON object")

    kind = data.get("kind")
    if kind != expected_kind:
        raise _invalid(f"record kind {kind!r} does not match --kind {expected_kind!r}")

    origin = data.get("origin")
    if not isinstance(origin, str) or not origin.strip():
        raise _invalid("record field 'origin' is required")
    if not ORIGIN_RE.fullmatch(origin.strip()):
        raise _invalid(f"record origin {origin!r} is invalid")
    record_origin = origin.strip()

    stable_id = data.get("stable_id")
    if not isinstance(stable_id, str) or not stable_id.strip():
        raise _invalid("record field 'stable_id' is required")

    raw_title = data.get("title")
    if expected_kind == "transcript" and record_origin == "fireflies" and isinstance(raw_title, str):
        title = raw_title
    else:
        title = _opt_str(raw_title)
    area = _opt_str(data.get("area"))

    if expected_kind == "chat":
        if data.get("account") is not None:
            raise _invalid("record field 'account' only supports --kind transcript")
        turns_raw = data.get("turns")
        if not isinstance(turns_raw, list) or not turns_raw:
            raise _invalid("record field 'turns' must be a non-empty list")
        turns: list[Turn] = []
        for index, item in enumerate(turns_raw):
            if not isinstance(item, dict):
                raise _invalid(f"record turns[{index}] must be an object")
            speaker = item.get("speaker")
            text = item.get("text")
            if not isinstance(speaker, str) or not speaker.strip():
                raise _invalid(f"record turns[{index}].speaker is required")
            if not isinstance(text, str):
                raise _invalid(f"record turns[{index}].text is required")
            at = item.get("at")
            if at is not None and not isinstance(at, str):
                raise _invalid(f"record turns[{index}].at must be a string")
            turns.append(Turn(speaker=speaker.strip(), text=text, at=at))
        created = None
        for turn in turns:
            created = _date_of(turn.at)
            if created:
                break
        if created is None:
            created = _date_of(data.get("started_at"))
        return ParsedChat(
            turns=turns,
            stable_id=stable_id,
            title=title,
            area=area,
            created=created,
            origin=record_origin,
        )

    body = data.get("body")
    if not isinstance(body, str) or not body.strip():
        raise _invalid("record field 'body' is required")
    created = _date_of(data.get("timestamp"))
    raw_account = data.get("account")
    if raw_account is None:
        account = None
    elif not isinstance(raw_account, str) or not ACCOUNT_RE.fullmatch(raw_account):
        raise _invalid(f"record field 'account' is invalid: {raw_account!r}")
    else:
        account = raw_account
    incomplete = data.get("incomplete", False)
    if not isinstance(incomplete, bool):
        raise _invalid("record field 'incomplete' must be a boolean")
    return ParsedTranscript(
        body=body,
        stable_id=stable_id,
        title=title,
        area=area,
        created=created,
        origin=record_origin,
        account=account,
        timestamp=data.get("timestamp") if created else None,
        incomplete=incomplete,
    )


# ---------------------------------------------------------------------------
# claude-jsonl
# ---------------------------------------------------------------------------


def _claude_text(content: object) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if (
                isinstance(block, dict)
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
            ):
                parts.append(block["text"])
        if not parts:
            return None
        return "\n\n".join(parts)
    return None


def parse_claude_jsonl(raw: str) -> ParsedChat:
    lines = _json_lines(raw, "claude-jsonl")
    stable_id: str | None = None
    turns: list[Turn] = []
    for obj in lines:
        candidate = obj.get("sessionId")
        if stable_id is None and isinstance(candidate, str) and candidate:
            stable_id = candidate
        if obj.get("isMeta") is True:
            continue
        msg_type = obj.get("type")
        if msg_type not in ("user", "assistant"):
            continue
        message = obj.get("message")
        content = None
        if isinstance(message, dict):
            content = message.get("content")
        if content is None:
            content = obj.get("content")
        text = _claude_text(content)
        if text is None or text.strip() == "":
            continue
        at = obj.get("timestamp")
        turns.append(
            Turn(
                speaker=str(msg_type),
                text=text,
                at=at if isinstance(at, str) else None,
            )
        )
    if not turns:
        raise _invalid("claude-jsonl has no user/assistant text turns")
    created = None
    for turn in turns:
        created = _date_of(turn.at)
        if created:
            break
    return ParsedChat(turns=turns, stable_id=stable_id, created=created)


# ---------------------------------------------------------------------------
# codex-rollout
# ---------------------------------------------------------------------------


def _codex_text(content: object) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if (
                isinstance(part, dict)
                and part.get("type") in ("input_text", "output_text")
                and isinstance(part.get("text"), str)
            ):
                parts.append(part["text"])
        if not parts:
            return None
        return "\n\n".join(parts)
    return None


def parse_codex_rollout(raw: str) -> ParsedChat:
    lines = _json_lines(raw, "codex-rollout")
    stable_id: str | None = None
    turns: list[Turn] = []
    for obj in lines:
        line_type = obj.get("type")
        payload = obj.get("payload")
        if not isinstance(payload, dict):
            continue
        if line_type == "session_meta":
            candidate = payload.get("id")
            if stable_id is None and isinstance(candidate, str) and candidate:
                stable_id = candidate
            continue
        if line_type != "response_item":
            continue
        if payload.get("type") != "message":
            continue
        role = payload.get("role")
        if role not in ("user", "assistant"):
            continue
        text = _codex_text(payload.get("content"))
        if text is None or text.strip() == "":
            continue
        at = obj.get("timestamp")
        turns.append(
            Turn(
                speaker=str(role),
                text=text,
                at=at if isinstance(at, str) else None,
            )
        )
    if not turns:
        raise _invalid("codex-rollout has no user/assistant turns")
    created = None
    for turn in turns:
        created = _date_of(turn.at)
        if created:
            break
    return ParsedChat(turns=turns, stable_id=stable_id, created=created)


# ---------------------------------------------------------------------------
# cursor-stream-json
# ---------------------------------------------------------------------------


def _stream_text(obj: object) -> str | None:
    if isinstance(obj, str):
        return obj
    if isinstance(obj, list):
        parts = []
        for item in obj:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
                else:
                    content = item.get("content")
                    if isinstance(content, str):
                        parts.append(content)
            if parts and parts[-1] == "":
                parts.pop()
        parts = [p for p in parts if p != ""]
        if not parts:
            return None
        return "\n\n".join(parts)
    if isinstance(obj, dict):
        for key in ("text", "content"):
            value = obj.get(key)
            found = _stream_text(value)
            if found is not None:
                return found
        return None
    return None


def parse_cursor_stream_json(raw: str) -> ParsedChat:
    lines = _json_lines(raw, "cursor-stream-json")
    stable_id: str | None = None
    turns: list[Turn] = []
    for obj in lines:
        if obj.get("type") == "system" and obj.get("subtype") == "init":
            candidate = obj.get("session_id")
            if stable_id is None and isinstance(candidate, str) and candidate:
                stable_id = candidate
        event = obj.get("type")
        if event not in ("user", "assistant"):
            continue
        message = obj.get("message")
        text = _stream_text(message) if message is not None else None
        if text is None:
            text = _stream_text(obj.get("content"))
        if text is None:
            text = _stream_text(obj.get("text"))
        if text is None or text.strip() == "":
            continue
        at = obj.get("timestamp")
        turns.append(
            Turn(
                speaker=str(event),
                text=text,
                at=at if isinstance(at, str) else None,
            )
        )
    if not turns:
        raise _invalid("cursor-stream-json has no user/assistant turns")
    created = None
    for turn in turns:
        created = _date_of(turn.at)
        if created:
            break
    return ParsedChat(turns=turns, stable_id=stable_id, created=created)


# ---------------------------------------------------------------------------
# cursor-markdown
# ---------------------------------------------------------------------------

_SPEAKER_RE = re.compile(
    r"^#{2,6}\s*(user|assistant|you|human|ai|cursor|agent)\s*:?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_TITLE_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)

_USER_WORDS = {"user", "you", "human"}
_ASSISTANT_WORDS = {"assistant", "ai", "cursor", "agent"}


def parse_cursor_markdown(raw: str) -> ParsedChat:
    matches = list(_SPEAKER_RE.finditer(raw))
    if not matches:
        raise _invalid("cursor-markdown has no user/assistant headings")
    preamble = raw[: matches[0].start()]
    title_match = _TITLE_RE.search(preamble)
    title = title_match.group(1).strip() if title_match else None
    turns: list[Turn] = []
    for index, match in enumerate(matches):
        word = match.group(1).lower()
        speaker = "user" if word in _USER_WORDS else "assistant"
        start = match.end()
        # Content starts after the heading line break.
        newline = raw.find("\n", start)
        content_start = newline + 1 if newline != -1 else len(raw)
        end = matches[index + 1].start() if index + 1 < len(matches) else len(raw)
        text = raw[content_start:end]
        if text.strip() == "":
            continue
        turns.append(Turn(speaker=speaker, text=text, at=None))
    if not turns:
        raise _invalid("cursor-markdown has no non-empty turns")
    return ParsedChat(turns=turns, stable_id=None, title=title or None)
