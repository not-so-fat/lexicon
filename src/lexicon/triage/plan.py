"""Plan validation and per-operation evaluation.

A plan is validated structurally first (malformed plans raise
``invalid_plan``), then each operation is evaluated in dependency order
against the vault state as earlier operations in the same plan stage it.
Evaluation never writes — it produces evaluated operations with statuses,
records-to-write, and staged file content for the submit step.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from lexicon import lint as lint_mod
from lexicon.capture.store import parse_frontmatter, parse_instant
from lexicon.errors import LexiconError
from lexicon.triage import policy as policy_mod
from lexicon.triage.apply import (
    EVIDENCE_SOURCE_REPAIR,
    check_repair_canonical,
    compute_proposal,
    is_evidence_repair,
    is_retirement,
    normalize_repairs,
    proposed_diff,
    retire_blocked_reason,
    source_link_error,
)
from lexicon.triage.records import payload_matches
from lexicon.vault import Vault

OP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,80}$")
PLAN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,80}$")
AREA_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

CHANGE_TYPES = (
    "new_evidence",
    EVIDENCE_SOURCE_REPAIR,
    "synthesis_edit",
    "idea_create",
    "idea_status",
    "direction_edit",
    "objectives_edit",
    "note_retire",
)
OP_TYPES = CHANGE_TYPES + ("decline",)

KINDS = ("triage", "review")

_MISSING = object()


def _err(code: str, message: str) -> dict:
    return {"code": code, "message": message}


def _invalid_plan(message: str) -> LexiconError:
    return LexiconError("invalid_plan", message)


# ------------------------------------------------------------ plan shape ---


def parse_plan(raw: str) -> dict:
    """Parse plan JSON text, raising ``invalid_plan`` when it is not an object."""
    try:
        plan = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise _invalid_plan(f"plan is not valid JSON: {exc}") from exc
    if not isinstance(plan, dict):
        raise _invalid_plan("plan must be a JSON object")
    return plan


def normalize_plan(vault: Vault, plan: dict) -> dict:
    """Validate the plan envelope; per-operation faults stay on the operation."""
    if not isinstance(plan, dict):
        raise _invalid_plan("plan must be a JSON object")
    plan_id = plan.get("plan_id")
    if not isinstance(plan_id, str) or not PLAN_ID_RE.match(plan_id):
        raise _invalid_plan("plan_id must match ^[a-z0-9][a-z0-9._-]{2,80}$")
    area = plan.get("area")
    if not isinstance(area, str) or not AREA_RE.match(area):
        raise _invalid_plan("area must be a non-empty slug ([A-Za-z0-9][A-Za-z0-9._-]* )")
    kind = plan.get("kind")
    if kind not in KINDS:
        raise _invalid_plan('kind must be "triage" or "review"')
    raw_sources = plan.get("sources", [])
    if not isinstance(raw_sources, list):
        raise _invalid_plan("sources must be a list of {path, revision}")
    sources: list[dict] = []
    for entry in raw_sources:
        if not isinstance(entry, dict):
            raise _invalid_plan("each plan source must be {path, revision}")
        path = entry.get("path")
        revision = entry.get("revision")
        if not isinstance(path, str) or not path:
            raise _invalid_plan("each plan source needs a path string")
        if revision is not None and not isinstance(revision, str):
            raise _invalid_plan("each plan source revision must be a string or null")
        rel = Vault.normalize_rel(path)
        try:
            vault.resolve_path(rel)
        except LexiconError as exc:
            raise _invalid_plan(f"plan source escapes the vault: {path}") from exc
        sources.append({"path": rel, "revision": revision})
    operations = plan.get("operations", [])
    if not isinstance(operations, list):
        raise _invalid_plan("operations must be a list")
    for op in operations:
        if not isinstance(op, dict):
            raise _invalid_plan("each operation must be an object")
    unresolved = plan.get("unresolved", [])
    if not isinstance(unresolved, list) or any(not isinstance(u, str) for u in unresolved):
        raise _invalid_plan("unresolved must be a list of strings")
    return {
        "plan_id": plan_id,
        "area": area,
        "kind": kind,
        "sources": sources,
        "operations": operations,
        "unresolved": list(unresolved),
    }


# ------------------------------------------------------------------ state ---


class _FileState:
    """Evolving file content within one submit (disk + staged applies)."""

    def __init__(self, vault: Vault) -> None:
        self._vault = vault
        self._cache: dict[str, str | None] = {}

    def current(self, rel: str) -> str | None:
        if rel not in self._cache:
            path = self._vault.resolve_path(rel)
            self._cache[rel] = path.read_text(encoding="utf-8") if path.is_file() else None
        return self._cache[rel]

    def revision_of(self, rel: str) -> str | None:
        text = self.current(rel)
        if text is None:
            return None
        return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()

    def stage(self, rel: str, text: str) -> str:
        self._cache[rel] = text
        return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()

    def stage_delete(self, rel: str) -> None:
        self._cache[rel] = None


@dataclass
class EvaluatedOp:
    """One operation after evaluation."""

    op_id: str
    change_type: str | None
    target: str | None
    summary: str
    sources: list[str] = field(default_factory=list)
    prerequisites: list[str] = field(default_factory=list)
    expected_revision: str | None = None
    targets: list[str] = field(default_factory=list)
    expected_revisions: list[str | None] = field(default_factory=list)
    canonical_targets: list[str] = field(default_factory=list)
    payload: dict = field(default_factory=dict)
    proposed_text: str | None = None
    diff: str = ""
    status: str = "invalid"
    errors: list[dict] = field(default_factory=list)
    result: dict | None = None
    lint_issues: list[dict] = field(default_factory=list)
    existing_record: dict | None = None
    keep_existing_record: bool = False
    superseded_by: str | None = None
    submitted_by: str | None = None
    self_retire_note: str | None = None
    self_retire_applied: bool = False
    base_content: str | None = None
    decision: dict | None = None

    @property
    def is_resubmission(self) -> bool:
        return self.existing_record is not None


# -------------------------------------------------------------- evaluation ---


def _check_target_root(area: str, change_type: str, target: str) -> str | None:
    """Return an error message when the target is outside the type's root."""
    if change_type == "note_retire":
        # Retirement-only: any eligible Markdown note anywhere in the
        # vault. Eligibility is the protected-set check in
        # ``_check_retire_fields``, not a root restriction.
        return None
    if change_type in ("new_evidence", EVIDENCE_SOURCE_REPAIR):
        if not target.startswith(f"Evidence/{area}/"):
            return f"target {target} is outside Evidence/{area}/"
    elif change_type in ("idea_create", "idea_status"):
        if not target.startswith(f"Sources/Ideas/{area}/"):
            return f"target {target} is outside Sources/Ideas/{area}/"
    elif change_type == "synthesis_edit":
        if (
            not target.startswith("Synthesis/")
            or target.startswith("Synthesis/Direction/")
            or target in ("Synthesis/Objectives.md", "Synthesis/Objectives.evidence.md")
        ):
            return f"target {target} is not a general Synthesis note"
    elif change_type == "direction_edit":
        if not target.startswith("Synthesis/Direction/"):
            return f"target {target} is outside Synthesis/Direction/"
    elif change_type == "objectives_edit":
        if target not in ("Synthesis/Objectives.md", "Synthesis/Objectives.evidence.md"):
            return f"target {target} is not Synthesis/Objectives.md or its evidence log"
    return None


def _classify_by_path(target: str) -> str | None:
    """The edit type a Synthesis target path implies, or ``None``."""
    if target in ("Synthesis/Objectives.md", "Synthesis/Objectives.evidence.md"):
        return "objectives_edit"
    if target.startswith("Synthesis/Direction/"):
        return "direction_edit"
    if target.startswith("Synthesis/"):
        return "synthesis_edit"
    return None


def _lint_new_errors(vault: Vault, target: str, before: str | None, after: str) -> list[dict]:
    """Error-level lint issues the proposal adds over the current content."""
    proposed = [i for i in lint_mod.lint_text(vault, target, after) if i["level"] == "error"]
    if not proposed:
        return []
    baseline = {
        (i["level"], i["path"], i["line"], i["code"], i["message"])
        for i in lint_mod.lint_text(vault, target, before or "")
        if i["level"] == "error"
    }
    return [
        i
        for i in proposed
        if (i["level"], i["path"], i["line"], i["code"], i["message"]) not in baseline
    ]


def _check_common(vault: Vault, op: dict, assessed: EvaluatedOp) -> bool:
    """Structural checks shared by every operation. True when invalid."""
    op_id = op.get("id")
    if not isinstance(op_id, str) or not OP_ID_RE.match(op_id):
        if isinstance(op_id, str) and op_id:
            assessed.op_id = op_id  # kept for reporting; never written as a record
        assessed.errors.append(_err("bad_op_id", "id must match ^[a-z0-9][a-z0-9._-]{2,80}$"))
        assessed.status = "invalid"
        return True
    assessed.op_id = op_id
    change_type = op.get("type")
    if change_type not in OP_TYPES:
        assessed.errors.append(_err("unknown_type", f"unknown operation type: {change_type!r}"))
        assessed.status = "invalid"
        return True
    assessed.change_type = change_type
    summary = op.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        assessed.errors.append(_err("missing_field", "summary must be a non-empty string"))
        assessed.status = "invalid"
        return True
    assessed.summary = summary
    raw_sources = op.get("sources", [])
    if not isinstance(raw_sources, list) or any(not isinstance(s, str) for s in raw_sources):
        assessed.errors.append(_err("missing_field", "sources must be a list of vault paths"))
        assessed.status = "invalid"
        return True
    for source in raw_sources:
        rel = Vault.normalize_rel(source)
        try:
            vault.resolve_path(rel)
        except LexiconError:
            assessed.errors.append(_err("path_outside_vault", f"source escapes the vault: {source}"))
            assessed.status = "invalid"
            return True
        assessed.sources.append(rel)
    depends = op.get("depends_on", [])
    if not isinstance(depends, list) or any(not isinstance(d, str) for d in depends):
        assessed.errors.append(_err("missing_field", "depends_on must be a list of operation IDs"))
        assessed.status = "invalid"
        return True
    assessed.prerequisites = list(depends)
    return False


def _retire_items(op: dict) -> list[tuple[object, object]] | None:
    """Raw ``(path, revision)`` pairs from a ``note_retire`` operation.

    Accepted spellings (all normalized to the same stored payload):
    single ``target`` + ``expected_revision``; batch ``targets`` list of
    path strings + aligned ``expected_revisions`` list; batch ``targets``
    list of ``{path, revision}`` objects. Returns ``None`` when the
    target/revision fields are structurally unusable.
    """
    raw_targets = op.get("targets", _MISSING)
    if raw_targets is _MISSING:
        target = op.get("target", _MISSING)
        if target is _MISSING:
            return None
        return [(target, op.get("expected_revision", _MISSING))]
    if not isinstance(raw_targets, list) or not raw_targets:
        return None
    raw_revisions = op.get("expected_revisions", _MISSING)
    items: list[tuple[object, object]] = []
    for index, entry in enumerate(raw_targets):
        if isinstance(entry, dict):
            revision = entry.get("revision", _MISSING)
            if revision is _MISSING and isinstance(raw_revisions, list) and index < len(raw_revisions):
                revision = raw_revisions[index]
            if revision is _MISSING and len(raw_targets) == 1:
                revision = op.get("expected_revision", _MISSING)
            items.append((entry.get("path", _MISSING), revision))
        else:
            if isinstance(raw_revisions, list):
                if index >= len(raw_revisions):
                    return None
                revision = raw_revisions[index]
            elif len(raw_targets) == 1:
                revision = op.get("expected_revision", _MISSING)
            else:
                return None
            items.append((entry, revision))
    if isinstance(raw_revisions, list) and len(raw_revisions) != len(raw_targets):
        return None
    return items


def _check_retire_fields(vault: Vault, op: dict, assessed: EvaluatedOp) -> bool:
    """Validate a ``note_retire`` target set. True when invalid.

    Every member must be an existing-shaped Markdown path inside the
    vault, outside the protected set (checked lexically and through
    the canonical path, so symlink aliases of protected notes fail),
    with no duplicates — a mixed batch with one bad member is invalid
    as a whole and retires nothing.
    """
    items = _retire_items(op)
    if items is None:
        assessed.errors.append(
            _err(
                "missing_field",
                "note_retire needs target(s) with matching expected revision(s)",
            )
        )
        assessed.status = "invalid"
        return True
    targets: list[str] = []
    revisions: list[str | None] = []
    canonicals: list[str] = []
    seen: set[str] = set()
    seen_canonical: set[str] = set()
    for raw_path, raw_revision in items:
        if not isinstance(raw_path, str) or not raw_path.strip():
            assessed.errors.append(_err("missing_field", "note_retire targets must be non-empty paths"))
            assessed.status = "invalid"
            return True
        rel = Vault.normalize_rel(raw_path)
        try:
            vault.resolve_path(rel)
        except LexiconError:
            assessed.errors.append(_err("path_outside_vault", f"target escapes the vault: {raw_path}"))
            assessed.status = "invalid"
            return True
        if not rel.endswith(".md"):
            assessed.errors.append(_err("bad_target", f"target must be a Markdown file: {raw_path}"))
            assessed.status = "invalid"
            return True
        blocked = retire_blocked_reason(vault, rel)
        if blocked is not None:
            assessed.errors.append(_err("protected_target", blocked))
            assessed.status = "invalid"
            return True
        if raw_revision is _MISSING:
            assessed.errors.append(_err("missing_field", "expected_revision is required for every note_retire target"))
            assessed.status = "invalid"
            return True
        if raw_revision is not None and not isinstance(raw_revision, str):
            assessed.errors.append(
                _err("bad_expected_revision", "expected_revision must be a string or null")
            )
            assessed.status = "invalid"
            return True
        try:
            canonical = vault.canonical_rel(rel)
        except LexiconError:
            canonical = rel
        if rel in seen or (canonical and canonical in seen_canonical):
            assessed.errors.append(_err("bad_target", f"duplicate note_retire target: {rel}"))
            assessed.status = "invalid"
            return True
        seen.add(rel)
        if canonical:
            seen_canonical.add(canonical)
        targets.append(rel)
        revisions.append(raw_revision)
        # Bind the reviewed canonical (symlink-free) location: approval
        # rechecks it under the write lock, so swapping a member for a
        # symlink to an identical-content unlisted note between
        # submission and approval retires nothing.
        canonicals.append(canonical or rel)
    assessed.target = targets[0]
    assessed.targets = list(targets)
    assessed.expected_revision = revisions[0]
    assessed.expected_revisions = list(revisions)
    assessed.canonical_targets = list(canonicals)
    assessed.payload = {"targets": list(targets), "expected_revisions": list(revisions)}
    return False


def _check_type_fields(vault: Vault, op: dict, area: str, assessed: EvaluatedOp) -> bool:
    """Type-specific field checks; sets target/payload. True when invalid."""
    change_type = assessed.change_type
    if change_type == "note_retire":
        return _check_retire_fields(vault, op, assessed)
    if change_type == "decline":
        reason = op.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            assessed.errors.append(_err("missing_field", "decline needs a non-empty reason"))
            assessed.status = "invalid"
            return True
        assessed.payload = {"reason": reason}
        return False
    target = op.get("target")
    if not isinstance(target, str) or not target.strip():
        assessed.errors.append(_err("missing_field", "target must be a non-empty vault path"))
        assessed.status = "invalid"
        return True
    rel = Vault.normalize_rel(target)
    try:
        vault.resolve_path(rel)
    except LexiconError:
        assessed.errors.append(_err("path_outside_vault", f"target escapes the vault: {target}"))
        assessed.status = "invalid"
        return True
    if not rel.endswith(".md"):
        assessed.errors.append(_err("bad_target", f"target must be a Markdown file: {target}"))
        assessed.status = "invalid"
        return True
    mismatch = _check_target_root(area, str(change_type), rel)
    implied = _classify_by_path(rel)
    if mismatch is not None:
        assessed.target = rel
        assessed.errors.append(_err("type_mismatch", mismatch))
        assessed.status = "invalid"
        return True
    if implied is not None and implied != change_type:
        assessed.target = rel
        assessed.errors.append(
            _err("type_mismatch", f"target {rel} implies {implied}, declared {change_type}")
        )
        assessed.status = "invalid"
        return True
    assessed.target = rel
    if change_type == EVIDENCE_SOURCE_REPAIR:
        # Bind the reviewed canonical (symlink-free) Evidence location:
        # the lexical Evidence/<area>/ check above is not enough, since
        # an in-vault symlink at that path can resolve to a file outside
        # the area. Approval rechecks this binding under the write lock,
        # so a post-review symlink swap (even to identical bytes)
        # repairs nothing.
        try:
            canonical = check_repair_canonical(vault, rel, "", area)
        except LexiconError as exc:
            assessed.errors.append(_err(exc.code, exc.message))
            assessed.status = "invalid"
            return True
        assessed.canonical_targets = [canonical]
    else:
        try:
            assessed.canonical_targets = [vault.canonical_rel(rel)]
        except LexiconError:
            assessed.canonical_targets = [rel]
    expected = op.get("expected_revision", _MISSING)
    if expected is _MISSING:
        assessed.errors.append(_err("missing_field", "expected_revision is required"))
        assessed.status = "invalid"
        return True
    if expected is not None and not isinstance(expected, str):
        assessed.errors.append(
            _err("bad_expected_revision", "expected_revision must be a string or null")
        )
        assessed.status = "invalid"
        return True
    assessed.expected_revision = expected
    if change_type == EVIDENCE_SOURCE_REPAIR:
        raw_repairs = op.get("repairs", _MISSING)
        if raw_repairs is _MISSING:
            # Single-repair shorthand: match/source_link at operation level.
            shorthand = {
                key: op[key]
                for key in (
                    "match", "existing", "line", "source_link", "source",
                    "link", "repaired", "replacement",
                )
                if key in op
            }
            raw_repairs = [shorthand] if shorthand else _MISSING
        try:
            repairs = normalize_repairs(raw_repairs)
        except LexiconError as exc:
            assessed.errors.append(_err(exc.code, exc.message))
            assessed.status = "invalid"
            return True
        for repair in repairs:
            problem = source_link_error(
                vault, rel, repair["source_link"], assessed.sources
            )
            if problem is not None:
                assessed.errors.append(_err("bad_source_link", problem))
                assessed.status = "invalid"
                return True
        assessed.payload = {"repairs": repairs}
    elif change_type == "new_evidence":
        append = op.get("append", _MISSING)
        if not isinstance(append, list) or not append:
            assessed.errors.append(
                _err("missing_field", "append must be a non-empty list of bullet lines")
            )
            assessed.status = "invalid"
            return True
        for line in append:
            if not isinstance(line, str) or not line.strip() or "\n" in line or "\r" in line:
                assessed.errors.append(
                    _err("bad_bullet", "each append line must be one non-empty line")
                )
                assessed.status = "invalid"
                return True
        assessed.payload = {"append": list(append)}
    elif change_type == "idea_create":
        if expected is not None:
            assessed.errors.append(
                _err("bad_expected_revision", "idea_create needs expected_revision: null")
            )
            assessed.status = "invalid"
            return True
        content = op.get("content", _MISSING)
        if not isinstance(content, str) or not content.strip():
            assessed.errors.append(_err("missing_field", "idea_create needs non-empty content"))
            assessed.status = "invalid"
            return True
        assessed.payload = {"content": content}
    elif change_type == "idea_status":
        status = op.get("status", _MISSING)
        if (
            not isinstance(status, str)
            or not status.strip()
            or "\n" in status
            or "\r" in status
        ):
            assessed.errors.append(_err("missing_field", "idea_status needs a one-line status"))
            assessed.status = "invalid"
            return True
        assessed.payload = {"status": status.strip()}
    else:  # synthesis_edit, direction_edit, objectives_edit
        content = op.get("content", _MISSING)
        if not isinstance(content, str):
            assessed.errors.append(
                _err("missing_field", f"{change_type} needs content (the full new file)")
            )
            assessed.status = "invalid"
            return True
        assessed.payload = {"content": content}
    return False


def _record_named_paths(record: dict) -> set[str]:
    """Vault paths a record names in target/targets/sources/plan_sources."""
    named: set[str] = set()

    def add(value: object) -> None:
        if isinstance(value, dict):
            value = value.get("path")
        if isinstance(value, str) and value.strip():
            named.add(Vault.normalize_rel(value))

    add(record.get("target"))
    for key in ("targets", "sources"):
        raw = record.get(key)
        if isinstance(raw, list):
            for entry in raw:
                add(entry)
    payload = record.get("payload") or {}
    if isinstance(payload, dict):
        raw = payload.get("targets")
        if isinstance(raw, list):
            for entry in raw:
                add(entry)
    plan_sources = record.get("plan_sources")
    if isinstance(plan_sources, list):
        for entry in plan_sources:
            add(entry)
    return named


def _prior_decided_record(
    vault: Vault,
    existing_records: list[dict],
    spellings: set[str],
    canonical: str,
    exclude_id: str,
) -> bool:
    """Whether another decided/applied/declined record already names the note."""
    for record in existing_records:
        if str(record.get("id", "")) == exclude_id:
            continue
        if record.get("decision") is None and record.get("status") not in (
            "applied",
            "declined",
        ):
            continue
        named = _record_named_paths(record)
        expanded = set(named)
        for path in named:
            try:
                expanded.add(vault.canonical_rel(path))
            except LexiconError:
                continue
        if expanded & spellings or canonical in expanded:
            return True
    return False


def _linked_from_tier(
    vault: Vault,
    state: _FileState,
    index,
    rel: str,
    canonical: str,
    prefix: str,
) -> bool:
    """Whether any file under ``prefix`` resolving-links to the target note."""
    spellings = {rel, canonical}
    for from_rel in lint_mod.iter_vault_files(vault.root):
        if not from_rel.startswith(prefix):
            continue
        text = state.current(from_rel)
        if text is None:
            continue
        for _lineno, kind, target, _raw in lint_mod._iter_links(text):
            if kind == "wikilink":
                resolved = index.resolve_wikilink(target)
            else:
                resolved = index.resolve_relative(from_rel, target)
            if len(resolved) != 1:
                continue
            hit = resolved[0]
            if hit in spellings:
                return True
            try:
                if vault.canonical_rel(hit) == canonical:
                    return True
            except LexiconError:
                continue
    return False


def _self_retire_failure(
    vault: Vault,
    assessed: EvaluatedOp,
    actor: str | None,
    eval_now: datetime,
    state: _FileState,
    existing_records: list[dict],
) -> tuple[str, str] | None:
    """First ``(path, check)`` failing the own-capture retire rule, if any.

    Checks run per target in order (a) Sources/ canonical location,
    (b) capture provenance and actor match, (c) Synthesis/Evidence links
    and prior decided records, (d) capture-age window. ``None`` means
    every target passes.
    """
    window_hours = vault.config.self_retire_window_hours
    index = None
    for rel, canonical in zip(
        assessed.targets, assessed.canonical_targets, strict=True
    ):
        if not (canonical == "Sources" or canonical.startswith("Sources/")):
            return rel, "outside_sources"
        front = parse_frontmatter(state.current(rel) or "")
        captured_raw = front.get("captured")
        if not isinstance(captured_raw, str) or not captured_raw.strip():
            return rel, "missing_captured"
        if not actor:
            return rel, "missing_submitted_by"
        captured_by = front.get("captured_by")
        if not isinstance(captured_by, str) or captured_by == "":
            return rel, "missing_captured_by"
        if captured_by != actor:
            return rel, "actor_mismatch"
        if index is None:
            index = lint_mod.LinkIndex(vault.root)
        if _linked_from_tier(vault, state, index, rel, canonical, "Synthesis/"):
            return rel, "linked_from_synthesis"
        if _linked_from_tier(vault, state, index, rel, canonical, "Evidence/"):
            return rel, "linked_from_evidence"
        if _prior_decided_record(
            vault, existing_records, {rel, canonical}, canonical, assessed.op_id
        ):
            return rel, "prior_decided_record"
        instant = parse_instant(captured_raw)
        if instant is None:
            return rel, "unparsable_captured"
        delta_seconds = (eval_now - instant).total_seconds()
        if delta_seconds < 0:
            return rel, "future_captured"
        if delta_seconds > window_hours * 3600:
            return rel, "capture_outside_window"
    return None


def _evaluate_one(
    vault: Vault,
    op: dict,
    area: str,
    state: _FileState,
    existing: dict[str, dict],
    by_id: dict[str, EvaluatedOp],
    known_ids: set[str],
    actor: str | None = None,
    eval_now: datetime | None = None,
    existing_records: list[dict] | None = None,
) -> EvaluatedOp:
    assessed = EvaluatedOp(op_id="", change_type=None, target=None, summary="")
    assessed.submitted_by = actor
    if _check_common(vault, op, assessed):
        return assessed
    if _check_type_fields(vault, op, area, assessed):
        return assessed
    assert assessed.change_type is not None

    prior = existing.get(assessed.op_id)
    if prior is not None:
        if payload_matches(prior, assessed.change_type, assessed.target, assessed.payload):
            assessed.existing_record = prior
            assessed.status = str(prior.get("status", "invalid"))
            prior_successor = prior.get("superseded_by")
            if isinstance(prior_successor, str) and prior_successor:
                assessed.superseded_by = prior_successor
            return assessed
        assessed.errors.append(
            _err("op_id_conflict", f"id {assessed.op_id} already exists with a different payload")
        )
        assessed.status = "invalid"
        assessed.keep_existing_record = True
        return assessed

    unknown = sorted({d for d in assessed.prerequisites if d not in known_ids})
    if unknown:
        assessed.errors.append(
            _err("unknown_dependency", f"unknown operation in depends_on: {', '.join(unknown)}")
        )
        assessed.status = "invalid"
        return assessed

    if assessed.change_type == "decline":
        assessed.status = "declined"
        return assessed

    assert assessed.target is not None
    target = assessed.target
    if not any(state.current(s) is not None for s in assessed.sources):
        assessed.errors.append(
            _err("missing_provenance", "at least one source path must exist in the vault")
        )
        assessed.status = "invalid"
        return assessed

    current = state.current(target)
    assessed.base_content = current
    if assessed.change_type == "idea_create" and current is not None:
        assessed.errors.append(_err("target_exists", f"target already exists: {target}"))
        assessed.status = "invalid"
        return assessed
    if assessed.change_type in ("idea_status", EVIDENCE_SOURCE_REPAIR) and current is None:
        assessed.errors.append(_err("missing_target", f"target does not exist: {target}"))
        assessed.status = "invalid"
        return assessed
    if assessed.change_type == "note_retire":
        missing = [t for t in assessed.targets if state.current(t) is None]
        if missing:
            assessed.errors.append(
                _err("missing_target", f"target does not exist: {missing[0]}")
            )
            assessed.status = "invalid"
            return assessed
        mismatched = [
            (t, expected, state.revision_of(t))
            for t, expected in zip(assessed.targets, assessed.expected_revisions, strict=True)
            if expected != state.revision_of(t)
        ]
        if mismatched:
            for t, expected, found in mismatched:
                assessed.errors.append(
                    _err("stale", f"{t}: expected revision {expected}, found {found}")
                )
            assessed.status = "stale"
            assessed.proposed_text = ""
            assessed.diff = "".join(
                proposed_diff(t, state.current(t), "") for t in assessed.targets
            )
            return assessed

    if assessed.change_type != "note_retire" and assessed.expected_revision != state.revision_of(target):
        assessed.errors.append(
            _err(
                "stale",
                f"expected revision {assessed.expected_revision}, found {state.revision_of(target)}",
            )
        )
        assessed.status = "stale"
        try:
            assessed.proposed_text = compute_proposal(
                str(assessed.change_type), assessed.payload, current, target
            )
            assessed.diff = proposed_diff(target, current, assessed.proposed_text)
        except LexiconError as exc:
            assessed.errors.append(_err(exc.code, exc.message))
        return assessed

    if assessed.change_type == "new_evidence":
        remaining = [
            line
            for line in assessed.payload["append"]
            if line not in set((current or "").splitlines())
        ]
        if not remaining:
            assessed.status = "duplicate"
            assessed.diff = ""
            return assessed

    try:
        proposed = compute_proposal(str(assessed.change_type), assessed.payload, current, target)
    except LexiconError as exc:
        assessed.errors.append(_err(exc.code, exc.message))
        assessed.status = "invalid"
        return assessed
    if assessed.change_type == "note_retire":
        # Deletion proposes no content, so there is nothing to lint and
        # no lint finding can block the proposal; the diff shows every
        # member leaving the vault.
        problems = []
    elif assessed.change_type in ("new_evidence", EVIDENCE_SOURCE_REPAIR):
        problems = _lint_new_errors(vault, target, current, proposed)
    else:
        problems = [
            i for i in lint_mod.lint_text(vault, target, proposed) if i["level"] == "error"
        ]
    if problems:
        assessed.lint_issues = problems
        for issue in problems:
            where = issue["path"] + (f":{issue['line']}" if issue["line"] is not None else "")
            assessed.errors.append(
                _err("lint_failed", f"{issue['code']} {where} — {issue['message']}")
            )
        assessed.status = "invalid"
        return assessed
    assessed.proposed_text = proposed
    if assessed.change_type == "note_retire":
        assessed.diff = "".join(
            proposed_diff(t, state.current(t), "") for t in assessed.targets
        )
    else:
        assessed.diff = proposed_diff(target, current, proposed)

    dep_statuses = {dep: by_id[dep].status for dep in assessed.prerequisites}
    if all(status == "applied" for status in dep_statuses.values()):
        if (
            policy_mod.policy_for(vault.config, str(assessed.change_type))
            == policy_mod.AUTO_APPROVE
            and not is_retirement(assessed.change_type, assessed.payload)
            and not is_evidence_repair(assessed.change_type)
        ):
            assessed.status = "applied"
            result_revision = state.stage(target, proposed)
            assessed.result = {"applied_paths": [target], "result_revision": result_revision}
        elif (
            assessed.change_type == "note_retire"
            and vault.config.self_retire_enabled
        ):
            moment = eval_now or datetime.now(timezone.utc)
            failure = _self_retire_failure(
                vault,
                assessed,
                actor,
                moment,
                state,
                list(existing_records) if existing_records is not None else list(existing.values()),
            )
            if failure is None:
                assessed.status = "applied"
                assessed.self_retire_applied = True
                assessed.decision = {
                    "action": "auto_applied",
                    "decision": "auto_applied",
                    "by": "policy:self_retire",
                    "actor": actor,
                    "at": moment.isoformat(),
                    "note": None,
                }
                for rel in assessed.targets:
                    state.stage_delete(rel)
                assessed.result = {
                    "applied_paths": list(assessed.targets),
                    "result_revision": None,
                }
            else:
                assessed.status = "pending"
                assessed.self_retire_note = (
                    f"self_retire_deferred: {failure[0]}: {failure[1]}"
                )
        else:
            assessed.status = "pending"
    elif any(
        status in ("invalid", "stale", "rejected", "cancelled", "superseded")
        for status in dep_statuses.values()
    ):
        bad = sorted(
            d
            for d, s in dep_statuses.items()
            if s in ("invalid", "stale", "rejected", "cancelled", "superseded")
        )
        assessed.errors.append(
            _err("cancelled", f"prerequisite {', '.join(bad)} cannot be satisfied")
        )
        assessed.status = "cancelled"
    else:
        assessed.status = "waiting"
    return assessed


def evaluate_plan(
    vault: Vault,
    plan: dict,
    existing: dict[str, dict],
    actor: str | None = None,
    eval_now: datetime | None = None,
) -> list[EvaluatedOp]:
    """Evaluate every operation in dependency order (writes nothing).

    Returns one :class:`EvaluatedOp` per plan operation, in plan order.
    ``actor`` is the already-resolved submitter identity (``None`` means
    no actor); ``eval_now`` is the aware instant the own-capture retire
    window is measured against.
    """
    moment = eval_now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    existing_records = list(existing.values())
    ops: list[dict] = plan["operations"]
    area: str = plan["area"]
    state = _FileState(vault)
    firsts: dict[str, dict] = {}
    for op in ops:
        raw_id = op.get("id")
        if isinstance(raw_id, str) and raw_id not in firsts:
            firsts[raw_id] = op
    known_ids = set(firsts)
    by_id: dict[str, EvaluatedOp] = {}
    visiting: set[str] = set()

    def visit(op: dict) -> EvaluatedOp:
        raw_id = op.get("id")
        key = raw_id if isinstance(raw_id, str) else f"#{id(op)}"
        if key in by_id:
            return by_id[key]
        if key in visiting:
            assessed = EvaluatedOp(op_id="", change_type=None, target=None, summary="")
            if not _check_common(vault, op, assessed):
                _check_type_fields(vault, op, area, assessed)
            assessed.errors.append(
                _err("dependency_cycle", "operations depend on each other in a cycle")
            )
            assessed.status = "invalid"
            by_id[key] = assessed
            return assessed
        visiting.add(key)
        depends = op.get("depends_on", [])
        if isinstance(depends, list):
            for dep in depends:
                if isinstance(dep, str) and dep in firsts:
                    visit(firsts[dep])
        visiting.discard(key)
        if key in by_id:  # resolved as part of a cycle above
            return by_id[key]
        assessed = _evaluate_one(
            vault,
            op,
            area,
            state,
            existing,
            by_id,
            known_ids,
            actor=actor,
            eval_now=moment,
            existing_records=existing_records,
        )
        by_id[key] = assessed
        return assessed

    results: list[EvaluatedOp] = []
    seen: set[str] = set()
    for op in ops:
        raw_id = op.get("id")
        if isinstance(raw_id, str) and raw_id in seen:
            dup = EvaluatedOp(op_id="", change_type=None, target=None, summary="")
            dup.submitted_by = actor
            if not _check_common(vault, op, dup):
                _check_type_fields(vault, op, area, dup)
            dup.errors.append(
                _err("duplicate_op_id", f"id {raw_id} appears twice in this plan")
            )
            dup.status = "invalid"
            results.append(dup)
            continue
        if isinstance(raw_id, str):
            seen.add(raw_id)
        results.append(visit(op))
    return results
