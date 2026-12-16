"""Verify one-time owner decisions delivered by an authenticated chat bridge.

The bridge places a signed JSON envelope in ``LEXICON_OWNER_ATTESTATION``.
Lexicon verifies the SSH signature against an owner-controlled keyring outside
the vault.  The signed payload binds the decision to the vault, item, action,
quote, channel, and a short validity window; a ``supersede`` payload also
binds the exact ``replacement_id`` it authorizes, so evidence issued for one
applied replacement cannot retire a duplicate by another.  Quote text by
itself is never authority.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from lexicon.errors import LexiconError
from lexicon.triage.records import load_records
from lexicon.vault import Vault

ATTESTATION_ENV = "LEXICON_OWNER_ATTESTATION"
SYSTEM_KEYRING_PATH = Path("/etc/lexicon/owner-attestation-keys.json")
SYSTEM_SSH_KEYGEN_PATHS = (Path("/usr/bin/ssh-keygen"), Path("/bin/ssh-keygen"))
NAMESPACE = "lexicon-owner-attestation-v1"
CHANNELS = ("leader-chat", "huddo")
MAX_LIFETIME_SECONDS = 600
FUTURE_SKEW_SECONDS = 60


@dataclass(frozen=True)
class VerifiedAttestation:
    evidence_id: str
    approver: str
    channel: str
    owner_quote: str
    owner_time: str
    key_id: str
    # The applied replacement a supersede decision was authorized for;
    # ``None`` for approve/reject, whose payloads carry no replacement.
    replacement_id: str | None = None

    def as_dict(self) -> dict[str, str]:
        value = {
            "evidence_id": self.evidence_id,
            "approver": self.approver,
            "channel": self.channel,
            "owner_quote": self.owner_quote,
            "owner_time": self.owner_time,
            "key_id": self.key_id,
        }
        if self.replacement_id is not None:
            value["replacement_id"] = self.replacement_id
        return value


def keyring_path() -> Path:
    """Return the environment-independent, administrator-owned trust anchor."""
    return SYSTEM_KEYRING_PATH


def _ssh_keygen_path() -> Path:
    """Select a verifier only from system paths the caller cannot redirect."""
    for candidate in SYSTEM_SSH_KEYGEN_PATHS:
        try:
            metadata = candidate.stat()
        except OSError:
            continue
        if (
            stat.S_ISREG(metadata.st_mode)
            and metadata.st_uid != os.geteuid()
            and not metadata.st_mode & 0o022
        ):
            return candidate
    raise _invalid("trusted system ssh-keygen is required to verify owner attestation")


def _invalid(message: str, code: str = "invalid_owner_attestation") -> LexiconError:
    return LexiconError(code, message)


def _parse_time(value: object, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise _invalid(f"owner attestation {field} must be an ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise _invalid(f"owner attestation {field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise _invalid(f"owner attestation {field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _load_key(key_id: str, channel: str, path: Path) -> tuple[str, str]:
    try:
        stat = path.stat()
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _invalid(f"cannot read trusted owner attestation keyring: {path}") from exc
    if stat.st_mode & 0o022:
        raise _invalid(f"trusted owner attestation keyring is group/world writable: {path}")
    keys = raw.get("keys") if isinstance(raw, dict) else None
    if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(keys, list):
        raise _invalid("trusted owner attestation keyring has an unsupported format")
    for entry in keys:
        if not isinstance(entry, dict) or entry.get("key_id") != key_id:
            continue
        if entry.get("channel") != channel:
            raise _invalid("owner attestation key is not trusted for this channel")
        approver = entry.get("approver")
        public_key = entry.get("public_key")
        if (
            not isinstance(approver, str)
            or not approver.strip()
            or any(char.isspace() for char in approver)
        ):
            break
        if (
            not isinstance(public_key, str)
            or "\n" in public_key
            or "\r" in public_key
            or not public_key.startswith(("ssh-", "ecdsa-", "sk-"))
        ):
            break
        return approver, public_key
    raise _invalid("owner attestation signing key is not trusted")


def _canonical(payload: dict) -> bytes:
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _verify_signature(payload: dict, signature: str, approver: str, public_key: str) -> None:
    ssh_keygen = _ssh_keygen_path()
    try:
        with tempfile.TemporaryDirectory(prefix="lexicon-attestation-") as tmp:
            temp = Path(tmp)
            allowed = temp / "allowed_signers"
            sig = temp / "signature"
            allowed.write_text(f"{approver} {public_key}\n", encoding="utf-8")
            sig.write_text(signature, encoding="utf-8")
            argv = [
                str(ssh_keygen),
                "-Y",
                "verify",
                "-q",
                "-f",
                str(allowed),
                "-I",
                approver,
                "-n",
                NAMESPACE,
                "-s",
                str(sig),
            ]
            proc = subprocess.run(
                argv,
                input=_canonical(payload),
                capture_output=True,
                env={"LANG": "C", "LC_ALL": "C", "PATH": "/usr/bin:/bin"},
            )
    except OSError as exc:
        raise _invalid("owner attestation signature verification failed") from exc
    if proc.returncode != 0:
        raise _invalid("owner attestation signature is invalid")


def verify_from_environment(
    vault: Vault,
    *,
    item_id: str,
    action: str,
    owner_quote: str,
    channel: str,
    replacement_id: str | None = None,
    now: datetime | None = None,
    trusted_keys: Path | None = None,
) -> VerifiedAttestation:
    """Verify and consume the process-provided attestation envelope.

    A ``supersede`` action must name the selected ``replacement_id``: the
    signed payload has to carry that exact field, so evidence issued for
    one applied replacement cannot authorize supersession by another.
    Approve/reject payloads carry no replacement and must not smuggle one.
    """
    if not owner_quote.strip():
        raise _invalid("--owner-quote must not be blank", "owner_quote_required")
    if channel not in CHANNELS:
        raise _invalid(f"--channel must be one of: {', '.join(CHANNELS)}")
    if action == "supersede":
        if not isinstance(replacement_id, str) or not replacement_id.strip():
            raise _invalid("owner attestation replacement_id is required for supersede")
    elif replacement_id is not None:
        raise _invalid("owner attestation replacement_id is only valid for supersede")
    envelope_text = os.environ.pop(ATTESTATION_ENV, "")
    if not envelope_text:
        raise _invalid(f"authenticated owner evidence is missing ({ATTESTATION_ENV})")
    try:
        envelope = json.loads(envelope_text)
    except ValueError as exc:
        raise _invalid("owner attestation is not valid JSON") from exc
    if not isinstance(envelope, dict):
        raise _invalid("owner attestation must be a JSON object")
    payload = envelope.get("payload")
    signature = envelope.get("signature")
    if not isinstance(payload, dict) or not isinstance(signature, str) or not signature:
        raise _invalid("owner attestation must contain payload and signature")
    required = {
        "version", "evidence_id", "vault_id", "item_id", "action", "quote",
        "channel", "issued_at", "expires_at", "key_id",
    }
    if set(payload) not in (required, required | {"replacement_id"}) or (
        payload.get("version") != 1
    ):
        raise _invalid("owner attestation payload has an unsupported format")
    expected = {
        "vault_id": vault.config.vault_id,
        "item_id": item_id,
        "action": action,
        "quote": owner_quote,
        "channel": channel,
    }
    for field, value in expected.items():
        if payload.get(field) != value:
            raise _invalid(f"owner attestation does not match {field}")
    if action == "supersede":
        if payload.get("replacement_id") != replacement_id:
            raise _invalid("owner attestation does not match replacement_id")
    elif "replacement_id" in payload:
        raise _invalid("owner attestation must not contain replacement_id for this action")
    evidence_id = payload.get("evidence_id")
    key_id = payload.get("key_id")
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        raise _invalid("owner attestation evidence_id must not be blank")
    if not isinstance(key_id, str) or not key_id.strip():
        raise _invalid("owner attestation key_id must not be blank")
    issued = _parse_time(payload.get("issued_at"), "issued_at")
    expires = _parse_time(payload.get("expires_at"), "expires_at")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    lifetime = (expires - issued).total_seconds()
    if lifetime <= 0 or lifetime > MAX_LIFETIME_SECONDS:
        raise _invalid("owner attestation validity window is invalid")
    if issued.timestamp() > current.timestamp() + FUTURE_SKEW_SECONDS:
        raise _invalid("owner attestation was issued in the future")
    if current >= expires:
        raise _invalid("owner attestation has expired")
    for record in load_records(vault):
        prior = (record.get("decision") or {}).get("attestation") or {}
        if prior.get("evidence_id") == evidence_id:
            raise _invalid(
                "owner attestation evidence has already been used",
                "owner_attestation_replayed",
            )
    approver, public_key = _load_key(key_id, channel, trusted_keys or keyring_path())
    _verify_signature(payload, signature, approver, public_key)
    return VerifiedAttestation(
        evidence_id=evidence_id,
        approver=approver,
        channel=channel,
        owner_quote=owner_quote,
        owner_time=str(payload["issued_at"]),
        key_id=key_id,
        replacement_id=replacement_id if action == "supersede" else None,
    )
