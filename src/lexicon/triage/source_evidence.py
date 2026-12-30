"""Verify quoted owner approvals against records written by chat channels.

Unlike signed bridge attestations, these sources are verified directly: Claude
Code transcripts are trusted only inside the harness transcript directory, and
Huddo messages are fetched from the authenticated server and checked against
the vault's configured owner ID.
"""

from __future__ import annotations

import json
import ssl
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib import error, parse, request

from lexicon.errors import LexiconError
from lexicon.vault import Vault

CLAUDE_SOURCE_PREFIX = "claude-transcript:"
HUDDO_SOURCE_PREFIX = "huddo:"
SYSTEM_SOURCE_CONFIG_PATH = Path("/etc/lexicon/source-evidence.json")
SYSTEM_CA_BUNDLE_PATH = Path("/etc/ssl/certs/ca-certificates.crt")


@dataclass(frozen=True)
class SourceTrustConfig:
    """Administrator-pinned locations and credentials for source evidence."""

    claude_transcript_root: Path | None
    huddo_api_url: str | None
    huddo_api_token: str | None


@dataclass(frozen=True)
class VerifiedSourceEvidence:
    """A quote found in an authenticated, channel-written source record.

    ``source_ref`` keeps the caller's original spelling for the audit
    trail. ``source_key`` is the canonical identity of the verified
    message (for Claude transcripts: the resolved absolute transcript
    path plus message UUID), so equivalent spellings of one message —
    relative, absolute, dot-segment, or symlink aliases — share one
    replay identity. ``owner_time`` is the verified message's own
    timestamp normalized to UTC ISO-8601 (empty when the source record
    carries none), so approval can prove the reply came after the ask
    recorded on the proposal.
    """

    source_ref: str
    approver: str
    channel: str
    owner_quote: str
    source_key: str = ""
    owner_time: str = ""

    def as_dict(self) -> dict[str, str]:
        value = {
            "mode": "source",
            "evidence_id": self.source_ref,
            "source_ref": self.source_ref,
            "source_key": self.source_key or self.source_ref,
            "approver": self.approver,
            "channel": self.channel,
            "owner_quote": self.owner_quote,
        }
        if self.owner_time:
            value["owner_time"] = self.owner_time
        return value


def _invalid(message: str, code: str = "invalid_owner_source") -> LexiconError:
    return LexiconError(code, message)


def normalize_source_time(value: object) -> str:
    """Normalize a source record's timestamp to UTC ISO-8601, or ``""``.

    Accepts ISO-8601 strings (``Z`` or offset; naive values read as UTC)
    and epoch seconds/milliseconds. Anything else — including a missing
    timestamp — yields ``""`` so callers fail closed instead of guessing.
    """
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        seconds = float(value) / 1000 if abs(value) > 1e11 else float(value)
        try:
            moment = datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return ""
        return moment.isoformat()
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


def source_config_path() -> Path:
    """Return the environment-independent source-evidence trust anchor."""
    return SYSTEM_SOURCE_CONFIG_PATH


def system_ca_bundle_path() -> Path:
    """Return the environment-independent CA bundle used for Huddo TLS."""
    return SYSTEM_CA_BUNDLE_PATH


def _trusted_ca_bundle_path() -> Path:
    path = system_ca_bundle_path()
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise _invalid(f"cannot read trusted system CA bundle: {path}") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise _invalid(f"trusted system CA bundle must be a regular file: {path}")
    if metadata.st_uid != 0:
        raise _invalid(f"trusted system CA bundle is not root-owned: {path}")
    if metadata.st_mode & 0o022:
        raise _invalid(f"trusted system CA bundle is group/world writable: {path}")
    return path


def _huddo_ssl_context() -> ssl.SSLContext:
    """Build TLS trust without consulting caller-controlled CA environment."""
    path = _trusted_ca_bundle_path()
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=str(path))
    except OSError as exc:
        raise _invalid(f"cannot load trusted system CA bundle: {path}") from exc
    return context


def _trusted_source_config() -> SourceTrustConfig:
    path = source_config_path()
    try:
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise _invalid(f"trusted source-evidence config must be a regular file: {path}")
        if metadata.st_uid != 0:
            raise _invalid(f"trusted source-evidence config is not root-owned: {path}")
        if metadata.st_mode & 0o022:
            raise _invalid(
                f"trusted source-evidence config is group/world writable: {path}"
            )
        raw = json.loads(path.read_text(encoding="utf-8"))
    except LexiconError:
        raise
    except (OSError, ValueError) as exc:
        raise _invalid(f"cannot read trusted source-evidence config: {path}") from exc
    allowed = {
        "version",
        "claude_transcript_root",
        "huddo_api_url",
        "huddo_api_token",
    }
    if (
        not isinstance(raw, dict)
        or raw.get("version") != 1
        or not set(raw).issubset(allowed)
    ):
        raise _invalid("trusted source-evidence config has an unsupported format")

    transcript_value = raw.get("claude_transcript_root")
    if transcript_value is not None and (
        not isinstance(transcript_value, str) or not Path(transcript_value).is_absolute()
    ):
        raise _invalid("trusted Claude transcript root must be an absolute path")
    transcript_root = (
        Path(transcript_value).resolve() if isinstance(transcript_value, str) else None
    )

    huddo_api_url = raw.get("huddo_api_url")
    if huddo_api_url is not None:
        if not isinstance(huddo_api_url, str):
            raise _invalid("trusted Huddo API URL must be a string")
        parsed = parse.urlsplit(huddo_api_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise _invalid(
                "trusted Huddo API URL must be an HTTPS URL without credentials, "
                "query, or fragment"
            )
    huddo_api_token = raw.get("huddo_api_token")
    if huddo_api_token is not None and (
        not isinstance(huddo_api_token, str) or not huddo_api_token.strip()
    ):
        raise _invalid("trusted Huddo API token must be a non-blank string")
    return SourceTrustConfig(
        claude_transcript_root=transcript_root,
        huddo_api_url=huddo_api_url,
        huddo_api_token=(
            huddo_api_token.strip() if isinstance(huddo_api_token, str) else None
        ),
    )


def _resolve_transcript_path(value: str) -> Path:
    if not value:
        raise _invalid("Claude transcript source path must not be blank")
    root = _trusted_source_config().claude_transcript_root
    if root is None:
        raise _invalid("trusted source-evidence config has no Claude transcript root")
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise _invalid(
            "Claude transcript source must be inside the harness transcript root"
        ) from exc
    if not resolved.is_file():
        raise _invalid("Claude transcript source is not a file")
    return resolved


def _user_text(entry: object) -> str | None:
    """Extract real user-authored text, never assistant or tool content."""
    if (
        not isinstance(entry, dict)
        or entry.get("type") != "user"
        or entry.get("isMeta") is True
    ):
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
        if (
            isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ):
            blocks.append(block["text"])
    return "\n".join(blocks) if blocks else None


def _queued_command_text(entry: object) -> str | None:
    """Extract a mid-turn owner message stored as an attachment entry.

    When the owner writes while the leader is mid-turn, Claude Code stores
    the message as a ``queued_command`` attachment (prompt mode, human
    origin) instead of a user-role entry. Only that exact shape counts as
    owner-authored text; every other attachment stays rejected.
    """
    if not isinstance(entry, dict) or entry.get("type") != "attachment":
        return None
    attachment = entry.get("attachment")
    if not isinstance(attachment, dict):
        return None
    if attachment.get("type") != "queued_command":
        return None
    if attachment.get("commandMode") != "prompt":
        return None
    origin = attachment.get("origin")
    if not isinstance(origin, dict) or origin.get("kind") != "human":
        return None
    prompt = attachment.get("prompt")
    if not isinstance(prompt, str):
        return None
    return prompt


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
    if text is None:
        text = _queued_command_text(matches[0])
    if text is None or owner_quote not in text:
        raise _invalid("owner quote is not present in the referenced user message")
    return VerifiedSourceEvidence(
        source_ref=source_ref,
        approver="owner",
        channel="claude-transcript",
        owner_quote=owner_quote,
        source_key=f"{CLAUDE_SOURCE_PREFIX}{path}#{message_uuid}",
        owner_time=normalize_source_time(
            matches[0].get("timestamp") if isinstance(matches[0], dict) else None
        ),
    )


def _huddo_message_url(base_url: str, room: str, message_id: str) -> str:
    return (
        base_url.rstrip("/")
        + "/rooms/"
        + parse.quote(room, safe="")
        + "/messages/"
        + parse.quote(message_id, safe="")
    )


def _url_origin(value: str) -> tuple[str, str, int]:
    parsed = parse.urlsplit(value)
    if parsed.scheme != "https" or parsed.hostname is None:
        raise _invalid("Huddo redirects must use authenticated HTTPS transport")
    return parsed.scheme, parsed.hostname.lower(), parsed.port or 443


class _SameOriginRedirectHandler(request.HTTPRedirectHandler):
    """Follow only redirects that preserve the pinned authenticated origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _url_origin(req.full_url) != _url_origin(newurl):
            raise error.HTTPError(
                newurl, code, "cross-origin Huddo redirect rejected", headers, fp
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_huddo_message(room: str, message_id: str) -> dict:
    config = _trusted_source_config()
    base_url = config.huddo_api_url
    token = config.huddo_api_token
    if not base_url or not token:
        raise _invalid(
            "trusted source-evidence config requires a Huddo API URL and token"
        )
    message_request = request.Request(
        _huddo_message_url(base_url, room, message_id),
        headers={"Accept": "application/json", "Authorization": f"Bearer {token}"},
        method="GET",
    )
    try:
        opener = request.build_opener(
            request.ProxyHandler({}),
            request.HTTPSHandler(context=_huddo_ssl_context()),
            _SameOriginRedirectHandler(),
        )
        with opener.open(message_request, timeout=15) as response:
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
    owner_time_value = next(
        (
            message.get(key)
            for key in ("created_at", "timestamp", "sent_at", "createdAt", "time", "ts")
            if message.get(key) is not None
        ),
        None,
    )
    return VerifiedSourceEvidence(
        source_ref=source_ref,
        approver=owner_id,
        channel="huddo",
        owner_quote=owner_quote,
        source_key=f"{HUDDO_SOURCE_PREFIX}{message.get('room')}/{message.get('id')}",
        owner_time=normalize_source_time(owner_time_value),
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
