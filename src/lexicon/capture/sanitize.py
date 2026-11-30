"""Normalization, redaction, and content hashing for captures."""

from __future__ import annotations

import hashlib
import json
import re

REDACTED = "[REDACTED]"

_BUILTIN_PATTERNS = [
    # PEM private key blocks (DOTALL, non-greedy).
    re.compile(
        r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?-----END [^-]*PRIVATE KEY-----"
    ),
    # OpenAI-style keys. The lookbehind keeps ordinary hyphenated words
    # like "task-management" from matching the "sk-" suffix.
    re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{8,}"),
    # GitHub tokens.
    re.compile(r"ghp_[A-Za-z0-9]{8,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{8,}"),
    # AWS access key IDs.
    re.compile(r"AKIA[0-9A-Z]{16}"),
    # Slack tokens.
    re.compile(r"xox[abp]-[A-Za-z0-9-]{8,}"),
]


def normalize_text(text: str) -> str:
    """Normalize line endings and trailing whitespace.

    ``\\r\\n``/``\\r`` become ``\\n``, trailing spaces/tabs are stripped per
    line, and leading/trailing blank lines are removed. Interior indentation
    is preserved.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip(" \t") for line in text.split("\n")]
    # Strip leading/trailing blank lines without touching indentation.
    start = 0
    while start < len(lines) and lines[start] == "":
        start += 1
    end = len(lines)
    while end > start and lines[end - 1] == "":
        end -= 1
    return "\n".join(lines[start:end])


def compile_redactions(patterns: list[str] | None) -> list[re.Pattern]:
    from lexicon.errors import LexiconError

    compiled = []
    for raw in patterns or []:
        try:
            compiled.append(re.compile(raw))
        except re.error as exc:
            raise LexiconError("invalid_regex", f"bad --redact pattern {raw!r}: {exc}")
    return compiled


def redact_text(text: str, extra: list[re.Pattern] | None = None) -> str:
    """Replace built-in secrets and extra patterns with ``[REDACTED]``."""
    for pattern in _BUILTIN_PATTERNS:
        text = pattern.sub(REDACTED, text)
    for pattern in extra or []:
        text = pattern.sub(REDACTED, text)
    return text


def hash_chat(pairs: list[list[str]]) -> str:
    """Hash canonical JSON of ``[[speaker, text], ...]``."""
    canonical = json.dumps(pairs, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def hash_transcript(body: str) -> str:
    """Hash the normalized redacted transcript body."""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()
