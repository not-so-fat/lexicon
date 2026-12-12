"""Verify quoted owner approvals against records written by chat channels.

Unlike signed bridge attestations, these sources are verified directly: Claude
Code transcripts are trusted only inside the harness transcript directory, and
Huddo messages are fetched from the authenticated server and checked against
the vault's configured owner ID.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from urllib import error, parse, request

from lexicon.errors import LexiconError
from lexicon.vault import Vault

CLAUDE_SOURCE_PREFIX = "claude-transcript:"
HUDDO_SOURCE_PREFIX = "huddo:"
CLAUDE_TRANSCRIPT_ROOT_ENV = "LEXICON_CLAUDE_TRANSCRIPT_ROOT"
HUDDO_API_URL_ENV = "LEXICON_HUDDO_API_URL"
HUDDO_API_TOKEN_ENV = "LEXICON_HUDDO_API_TOKEN"


@dataclass(frozen=True)
class VerifiedSourceEvidence:
    """A quote found in an authenticated, channel-written source record."""

    source_ref: str
    approver: str
    channel: str
    owner_quote: str

    def as_dict(self) -> dict[str, str]:
        return {
            "mode": "source",
            "evidence_id": self.source_ref,
            "source_ref": self.source_ref,
            "approver": self.approver,
            "channel": self.channel,
            "owner_quote": self.owner_quote,
        }


def _invalid(message: str, code: str = "invalid_owner_source") -> LexiconError:
    return LexiconError(code, message)


def claude_transcript_root() -> Path:
    """Return the harness-owned directory containing Claude JSONL sessions."""
    explicit = os.environ.get(CLAUDE_TRANSCRIPT_ROOT_ENV, "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    base = Path(config_dir).expanduser() if config_dir else Path.home() / ".claude"
    return (base / "projects").resolve()


def _resolve_transcript_path(value: str) -> Path:
    if not value:
        raise _invalid("Claude transcript source path must not be blank")
    root = claude_transcript_root()
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise _invalid("Claude transcript source must be inside the harness transcript root") from exc
    if not resolved.is_file():
        raise _invalid("Claude transcript source is not a file")
    return resolved


def _user_text(entry: object) -> str | None:
    """Extract real user-authored text, never assistant or tool content."""
    if not isinstance(entry, dict) or entry.get("type") != "user" or entry.get("isMeta") is True:
        return None
    message = entry.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    blocks = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
            blocks.append(block["text"])
    return "\n".join(blocks) if blocks else None


def _verify_claude(source_ref: str, owner_quote: str) -> VerifiedSourceEvidence:
    reference = source_ref.removeprefix(CLAUDE_SOURCE_PREFIX)
    try:
        path_text, message_uuid = reference.rsplit("#", 1)
    except ValueError as exc:
        raise _invalid("Claude transcript source must end in #<message-uuid>") from exc
    if not message_uuid:
        raise _invalid("Claude transcript message UUID must not be blank")
    path = _resolve_transcript_path(path_text)
    matches: list[object] = []
    try:
        with path.open(encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, start=1):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except ValueError as exc:
                    raise _invalid(
                        f"Claude transcript is not valid JSONL at line {line_number}"
                    ) from exc
                if isinstance(entry, dict) and entry.get("uuid") == message_uuid:
                    matches.append(entry)
    except OSError as exc:
        raise _invalid("cannot read Claude transcript source") from exc
    if len(matches) != 1:
        detail = "not found" if not matches else "not unique"
        raise _invalid(f"Claude transcript message UUID is {detail}")
    text = _user_text(matches[0])
    if text is None or owner_quote not in text:
        raise _invalid("owner quote is not present in the referenced user message")
    return VerifiedSourceEvidence(
        source_ref=source_ref,
        approver="owner",
        channel="claude-transcript",
        owner_quote=owner_quote,
    )


def _huddo_message_url(base_url: str, room: str, message_id: str) -> str:
    return (
        base_url.rstrip("/")
        + "/rooms/"
        + parse.quote(room, safe="")
        + "/messages/"
        + parse.quote(message_id, safe="")
    )


def _fetch_huddo_message(room: str, message_id: str) -> dict:
    base_url = os.environ.get(HUDDO_API_URL_ENV, "").strip()
    token = os.environ.get(HUDDO_API_TOKEN_ENV, "").strip()
    if not base_url or not token:
        raise _invalid(
            f"Huddo verification requires {HUDDO_API_URL_ENV} and {HUDDO_API_TOKEN_ENV}"
        )
    message_request = request.Request(
        _huddo_message_url(base_url, room, message_id),
        headers={"Accept": "application/json", "Authorization": f"Bearer {token}"},
        method="GET",
    )
    try:
        with request.urlopen(message_request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, error.HTTPError) as exc:
        raise _invalid("cannot fetch authenticated Huddo message") from exc
    if not isinstance(payload, dict):
        raise _invalid("Huddo message response must be a JSON object")
    return payload


def _verify_huddo(
    vault: Vault, source_ref: str, owner_quote: str
) -> VerifiedSourceEvidence:
    reference = source_ref.removeprefix(HUDDO_SOURCE_PREFIX)
    try:
        room, message_id = reference.rsplit("/", 1)
    except ValueError as exc:
        raise _invalid("Huddo source must be huddo:<room>/<message-id>") from exc
    if not room or not message_id:
        raise _invalid("Huddo room and message ID must not be blank")
    owner_id = vault.config.owner_id
    if owner_id is None:
        raise _invalid("Huddo verification requires [triage] owner_id")
    message = _fetch_huddo_message(room, message_id)
    if message.get("id") != message_id or message.get("room") != room:
        raise _invalid("Huddo response does not match the referenced message")
    sender_id = message.get("sender_id")
    if sender_id != owner_id:
        raise _invalid("Huddo message sender is not the configured owner")
    text = message.get("text")
    if not isinstance(text, str) or owner_quote not in text:
        raise _invalid("owner quote is not present in the referenced Huddo message")
    return VerifiedSourceEvidence(
        source_ref=source_ref,
        approver=owner_id,
        channel="huddo",
        owner_quote=owner_quote,
    )


def verify_source(
    vault: Vault, *, owner_quote: str, source_ref: str
) -> VerifiedSourceEvidence:
    """Verify ``owner_quote`` verbatim against one supported source record."""
    if not owner_quote.strip():
        raise _invalid("--owner-quote must not be blank", "owner_quote_required")
    if source_ref.startswith(CLAUDE_SOURCE_PREFIX):
        return _verify_claude(source_ref, owner_quote)
    if source_ref.startswith(HUDDO_SOURCE_PREFIX):
        return _verify_huddo(vault, source_ref, owner_quote)
    raise _invalid("--source must use claude-transcript: or huddo:")
