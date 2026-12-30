"""Vault lint: schema, provenance, and link checks for a note or vault.

The tier IS the directory, so every check routes by path:

  Sources/    — capture files have YAML frontmatter and a date.
  Evidence/   — append-only logs: every bullet dated, one line, each with a
                ``Source:`` link (provenance), no orphaned sub-bullets or
                undated prose blocks.
  Synthesis/  — area files carry ``synthesized:`` and fit the synthesis cap;
                decision and stance files (``decisions/`` and ``stances/``
                parents) carry ``decide-by:``, ``status:`` and a dated
                ``## Acceptance test``; people/partner reads keep a light
                contract.
  Synthesis/Direction/ — three sections only (Purpose / Principles /
                Standards), one-line ID'd dated items, direction cap; lenses
                carry their required sections and fit the lens cap.
  Synthesis/Objectives.md — cap, WIG, required fields, area link, and every
                ``Evidence:`` path exists.
  Synthesis/<area>/history.md — dated event headings and link checks.
  Synthesis/**/*.evidence.md — append-only evidence logs: link checks only,
                no area-summary or direction rules.

Plus, on every linted note: ``unresolved_link`` (a ``[[wikilink]]`` or
relative Markdown link that resolves to no file) and, on area synthesis
files, ``no_evidence_link`` (nothing linked under ``Evidence/`` or
``Sources/``). Content under retired top-level roots reports
``legacy_path``. ``unresolved_link`` is the one check skipped under
``Sources/Chats/``: chat transcripts are frozen and stay byte-identical,
so their links are never rewritten and never warn; every other check
still applies there.

Caps come from ``[lint]`` in ``.lexicon.toml`` only. ``README.md``,
``index.md`` and dotfiles are skipped, and ``Metadata/`` is never linted.

Public API: :func:`lint_paths` (vault or path sweep) and :func:`lint_text`
(the write gate: lint proposed content for a path without writing it).
"""

from __future__ import annotations

import posixpath
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

from lexicon.errors import LexiconError
from lexicon.vault import Vault

MAX_BULLET_CHARS = 240  # ~30 words of claim text; links/tags don't count (see _claim_text)

SKIP_NAMES = {"readme.md", "index.md"}
LEGACY_DIR_ROOTS = (
    "Direction",
    "Memory",
    "People",
    "Meetings",
    "Ideas",
    "Clippings",
    "Transcripts",
)
LEGACY_FILE_RELS = ("Objectives.md",)

ENGINE_DOC_NAMES = frozenset({"SETUP.md", "UPDATING.md", "MEMORY_MODEL.md", "OBJECTIVES.md", "DESIGN.md"})
ENGINE_CURSOR_DIRS = (".cursor/rules/", ".cursor/skills/", ".cursor/templates/")
ENGINE_ROOT_FILES = ("requirements.txt", ".env.example")

DIRECTION_ALLOWED_SECTIONS = ("purpose", "principles", "standards")
LENS_REQUIRED_SECTIONS = ("when to run this", "process", "failure-mode guards")
SYNTHESIS_ALLOWED_SECTIONS = (
    "people",
    "open decisions",
    "open hypotheses",
    "direction candidates",
)
DECISION_STATUSES = {"open", "committed", "killed", "held"}
OBJECTIVE_FIELD_LABELS = {
    "area": "Area",
    "by": "By",
    "done when": "Done when",
    "obstacle": "Obstacle",
    "evidence": "Evidence",
    "opened": "Opened",
}

FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---", re.DOTALL)
FILENAME_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
DATED_BULLET_RE = re.compile(r"^-\s*\d{4}-\d{2}-\d{2}\s*[—-]")
TOP_BULLET_RE = re.compile(r"^-\s+\S")
INDENTED_LINE_RE = re.compile(r"^\s+\S")
DIRECTION_ITEM_RE = re.compile(
    r"^-\s+[PS]\d+\s+—\s+.+\(adopted\s+\d{4}-\d{2}-\d{2}[^)]*\)\s*$"
)
FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
INLINE_CODE_RE = re.compile(r"`[^`]*`")

WIKILINK_RE = re.compile(r"\[\[[^\]]*\]\]")
WIKILINK_INNER_RE = re.compile(r"\[\[([^\]]*)\]\]")
TAG_RE = re.compile(r"(?:^|\s)#[\w/-]+")
SOURCE_SUFFIX_RE = re.compile(r"[—-]\s*Source:.*$", re.IGNORECASE)
SOURCE_KEY_RE = re.compile(r"Source:", re.IGNORECASE)
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")

OBJ_HEADING_RE = re.compile(r"^###\s+(?:(\[WIG\])\s+)?(.+?)\s*$")
FIELD_RE = re.compile(r"^\s*-\s+\*\*(?P<key>[^:*]+):\*\*\s*(?P<val>.*?)\s*$")
REQUIRED_FIELDS = ("area", "by", "done when", "obstacle", "evidence", "opened")


def _issue(level: str, rel: str, code: str, message: str, line: int | None = None) -> dict:
    return {"level": level, "path": rel, "line": line, "code": code, "message": message}


def _skippable_rel(rel: str) -> bool:
    parts = rel.split("/")
    if parts[0] == "Metadata":
        return True
    if any(part.startswith(".") for part in parts):
        return True
    return posixpath.basename(rel).lower() in SKIP_NAMES


def _is_legacy_rel(rel: str) -> bool:
    if rel in LEGACY_FILE_RELS:
        return True
    return rel.split("/", 1)[0] in LEGACY_DIR_ROOTS


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def frontmatter_block(text: str) -> str | None:
    m = FRONTMATTER_RE.match(text)
    return m.group(1) if m else None


def fm_date(fm_block: str | None, key: str) -> str:
    if not fm_block:
        return ""
    m = re.search(rf"^{key}:\s*(\d{{4}}-\d{{2}}-\d{{2}})", fm_block, re.MULTILINE)
    return m.group(1) if m else ""


def has_date(fm_block: str | None, fname: str) -> bool:
    if FILENAME_DATE_RE.match(fname):
        return True
    if not fm_block:
        return False
    return bool(re.search(r"^(date|created|published):\s*\S", fm_block, re.MULTILINE))


def normalize_date(val) -> str:
    if not val:
        return ""
    val = str(val).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(val, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def _unfenced_indexed(text: str) -> list[tuple[int, str]]:
    """``(lineno, line)`` pairs with fenced code blocks dropped (see ``unfenced_lines``)."""
    out: list[tuple[int, str]] = []
    fence_char: str | None = None
    fence_len = 0
    for lineno, line in enumerate(text.splitlines(), 1):
        m = FENCE_RE.match(line)
        if m:
            marker, trailing = m.group(1), m.group(2)
            if fence_char is None:
                # Opening a fence — an info string (e.g. ```python) is allowed.
                fence_char, fence_len = marker[0], len(marker)
            elif (
                marker[0] == fence_char
                and len(marker) >= fence_len
                and trailing.strip() == ""
            ):
                # Matching close: same char, >= opening length, and nothing but
                # whitespace after the marker — a marker line carrying an info
                # string (e.g. a nested worked example's own opening fence)
                # does not close us.
                fence_char, fence_len = None, 0
            continue
        if fence_char is not None:
            continue
        out.append((lineno, line))
    return out


def unfenced_lines(text: str) -> list[str]:
    """``text``'s lines with fenced code blocks (and their marker lines) removed.

    Line-by-line Markdown scanners must not treat fenced worked examples as
    live content. A fence opens on a marker line (```` ``` ```` or ``~~~``,
    up to 3 leading spaces, optional info string) and closes on a line with
    the same character, at least as long, followed by nothing but whitespace
    (CommonMark). An unterminated fence runs to EOF, matching how Markdown
    itself renders it.
    """
    return [line for _, line in _unfenced_indexed(text)]


def parse_objectives(text: str) -> list[dict]:
    """Objectives under ``## Active``. Everything after the next ``##`` is ignored.

    HTML comments (``<!-- ... -->``, single- or multi-line) are stripped first,
    so a commented-out example is never parsed as a live objective. Fenced code
    blocks are then dropped via ``unfenced_lines`` — a worked example copied
    verbatim must not parse as a live objective, and a fenced ``## `` line
    must not be mistaken for the end of ``## Active`` and silently truncate
    every objective after it.
    """
    text = HTML_COMMENT_RE.sub("", text)
    objectives: list[dict] = []
    current: dict | None = None
    in_active = False

    for line in unfenced_lines(text):
        stripped = line.strip()
        if stripped.lower() == "## active":
            in_active = True
            continue
        if in_active and stripped.startswith("## "):
            break
        if not in_active:
            continue

        heading = OBJ_HEADING_RE.match(line)
        if heading:
            current = {
                "title": heading.group(2).strip(),
                "wig": bool(heading.group(1)),
                "fields": {},
            }
            objectives.append(current)
            continue

        if current is None:
            continue
        field = FIELD_RE.match(line)
        if field:
            current["fields"][field.group("key").strip().lower()] = field.group("val").strip()

    for obj in objectives:
        fields = obj["fields"]
        obj["area"] = fields.get("area", "")
        obj["by"] = normalize_date(fields.get("by", ""))
        obj["opened"] = normalize_date(fields.get("opened", ""))
        obj["evidence"] = [p.strip() for p in fields.get("evidence", "").split(",") if p.strip()]
        obj["missing_fields"] = [k for k in REQUIRED_FIELDS if not fields.get(k)]
    return objectives


def _claim_text(line: str) -> str:
    """The part of an evidence bullet the length cap governs.

    Provenance is structural, not prose: the ``— Source: …`` suffix, wikilinks,
    and inline #tags are excluded, so a well-linked bullet is never penalized
    for citing its sources.
    """
    text = SOURCE_SUFFIX_RE.sub("", line)
    text = WIKILINK_RE.sub("", text)
    text = TAG_RE.sub(" ", text)
    return text.strip()


def _has_link(text: str) -> bool:
    return bool(WIKILINK_RE.search(text) or MD_LINK_RE.search(text))


# ------------------------------------------------------------------ links ---


def _wikilink_target(inner: str) -> str:
    """Normalize a ``[[...]]`` body: drop ``|alias`` and ``#heading``."""
    return inner.split("|", 1)[0].split("#", 1)[0].strip().strip("/")


def _md_target(raw: str) -> str | None:
    """Normalize a ``[...](...)`` target, or ``None`` when out of scope.

    Only relative links are checked: absolute URLs (any ``scheme:``),
    vault-absolute ``/...`` targets, and pure ``#anchor`` links are skipped.
    """
    target = raw.strip()
    if not target:
        return None
    if target.startswith("<"):
        end = target.find(">")
        if end == -1:
            return None
        target = target[1:end].strip()
    else:
        # A CommonMark title may follow the destination ("foo.md "title"").
        target = target.split()[0] if target.split() else ""
    if not target or target.startswith("#"):
        return None
    if target.startswith("/") or SCHEME_RE.match(target):
        return None
    target = target.split("#", 1)[0].split("?", 1)[0].strip()
    target = unquote(target)
    return target or None


def _iter_links(text: str):
    """Yield ``(lineno, kind, target, raw)`` for live links in ``text``.

    Fenced code blocks, HTML comments, and inline code spans are inert —
    an example link in any of those must not warn.
    """
    masked = HTML_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    lines = masked.splitlines()
    live = {lineno for lineno, _ in _unfenced_indexed(masked)}
    for lineno, line in enumerate(lines, 1):
        if lineno not in live:
            continue
        stripped = INLINE_CODE_RE.sub("", line)
        for match in WIKILINK_INNER_RE.finditer(stripped):
            target = _wikilink_target(match.group(1))
            if target:
                yield lineno, "wikilink", target, match.group(0)
        for match in MD_LINK_RE.finditer(stripped):
            target = _md_target(match.group(1))
            if target is not None:
                yield lineno, "link", target, match.group(0)


class _LinkIndex:
    """Vault file lookup for link resolution (Obsidian rules).

    A ``[[wikilink]]`` resolves to a vault-relative path when it contains
    ``/``, else to a matching basename anywhere in the vault (``#heading``
    and ``|alias`` already stripped by :func:`_wikilink_target`). A relative
    Markdown link resolves against its own file's directory first, then the
    vault root. A basename resolves only when it names exactly one file —
    zero matches, or several, warn.
    """

    def __init__(self, root: Path, extra_rel: str | None = None) -> None:
        self._root = root
        self._extra = posixpath.normpath(extra_rel) if extra_rel else None
        self._by_name: dict[str, list[str]] = {}
        for rel in _iter_vault_files(root):
            self._by_name.setdefault(posixpath.basename(rel), []).append(rel)
        if self._extra:
            # Proposed content counts as present, so lint-before-write agrees
            # with lint-after-write even for self-referential links.
            bucket = self._by_name.setdefault(posixpath.basename(self._extra), [])
            if self._extra not in bucket:
                bucket.append(self._extra)

    def _exists(self, rel: str) -> bool:
        if self._extra is not None and rel == self._extra:
            return True
        return (self._root / rel).is_file()

    def resolve_wikilink(self, target: str) -> list[str]:
        if "/" in target:
            candidates = [target]
            if "." not in posixpath.basename(target):
                candidates.append(target + ".md")
            for candidate in candidates:
                rel = posixpath.normpath(candidate)
                if rel == ".." or rel.startswith("../") or posixpath.isabs(rel):
                    continue
                if self._exists(rel):
                    return [rel]
            return []
        found = list(self._by_name.get(target, []))
        if "." not in target:
            found.extend(self._by_name.get(target + ".md", []))
        if len(found) == 1:
            return found
        return []

    def resolve_relative(self, from_rel: str, target: str) -> list[str]:
        from_dir = posixpath.dirname(from_rel)
        for candidate in (posixpath.join(from_dir, target), target):
            rel = posixpath.normpath(candidate)
            if rel == ".." or rel.startswith("../") or posixpath.isabs(rel):
                continue
            if self._exists(rel):
                return [rel]
            if "." not in posixpath.basename(rel) and self._exists(rel + ".md"):
                return [rel + ".md"]
        return []


def _iter_vault_files(root: Path):
    """Yield vault-relative posix paths of every live file (dotfiles/dirs skipped)."""
    stack = [root]
    while stack:
        base = stack.pop()
        try:
            entries = sorted(base.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if entry.is_dir() and not entry.is_symlink():
                stack.append(entry)
            elif entry.is_file():
                yield entry.relative_to(root).as_posix()


# Public names for link resolution outside this module (triage retirement
# rewriting in ``lexicon.triage.apply``); the underscore names above are
# the implementation lint itself uses.
LinkIndex = _LinkIndex
"""Vault file lookup for link resolution (Obsidian rules)."""

iter_vault_files = _iter_vault_files
"""Yield vault-relative posix paths of every live file (dotfiles/dirs skipped)."""

wikilink_target = _wikilink_target
"""Normalize a ``[[...]]`` body: drop ``|alias`` and ``#heading``."""

unfenced_indexed = _unfenced_indexed
"""``(lineno, line)`` pairs with fenced code blocks dropped."""


def _iter_md_files(root: Path, base: Path) -> list[str]:
    """Sorted vault-relative ``*.md`` paths under ``base`` (skips applied)."""
    out: list[str] = []
    stack = [base]
    while stack:
        current = stack.pop()
        try:
            entries = sorted(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                rel = entry.relative_to(root).as_posix()
            except ValueError:
                continue
            if _skippable_rel(rel):
                continue
            if entry.is_dir() and not entry.is_symlink():
                stack.append(entry)
            elif entry.is_file() and entry.suffix == ".md":
                out.append(rel)
    return sorted(out)


# ---------------------------------------------------------------- Sources ---


def _lint_source(rel: str, text: str) -> list[dict]:
    issues: list[dict] = []
    fm = frontmatter_block(text)
    if fm is None:
        issues.append(_issue("error", rel, "missing_frontmatter", "missing YAML frontmatter"))
    if not has_date(fm, posixpath.basename(rel)):
        issues.append(
            _issue(
                "error",
                rel,
                "missing_date",
                "no date (frontmatter date/created/published or YYYY-MM-DD filename prefix)",
            )
        )
    return issues


# --------------------------------------------------------------- Evidence ---


def _lint_evidence(rel: str, text: str) -> list[dict]:
    issues: list[dict] = []
    fm = frontmatter_block(text)
    offset = len(fm.splitlines()) + 2 if fm is not None else 0  # frontmatter is optional
    body = text.splitlines()[offset:]
    in_comment = False
    for lineno, ln in enumerate(body, offset + 1):
        stripped = ln.rstrip()
        if in_comment:
            if "-->" in stripped:
                in_comment = False
            continue
        if not stripped:
            continue
        if stripped.startswith("#"):
            continue
        if stripped.lstrip().startswith("<!--"):
            # HTML comments (e.g. migration markers, frozen legacy pointers) are inert
            if "-->" not in stripped:
                in_comment = True
            continue
        if TOP_BULLET_RE.match(stripped):
            dated = bool(DATED_BULLET_RE.match(stripped))
            if not dated:
                issues.append(
                    _issue(
                        "error",
                        rel,
                        "undated_bullet",
                        "evidence bullet not dated (`- YYYY-MM-DD — ...`)",
                        lineno,
                    )
                )
            claim_len = len(_claim_text(stripped))
            if claim_len > MAX_BULLET_CHARS:
                issues.append(
                    _issue(
                        "error",
                        rel,
                        "bullet_too_long",
                        f"evidence bullet claim {claim_len} chars "
                        f"(max {MAX_BULLET_CHARS}, ~30 words, links/tags excluded) — "
                        "detail belongs in the source note",
                        lineno,
                    )
                )
            if dated:
                source_at = SOURCE_KEY_RE.search(stripped)
                if source_at is None or not _has_link(stripped[source_at.end() :]):
                    issues.append(
                        _issue(
                            "error",
                            rel,
                            "missing_source",
                            "evidence bullet has no `Source:` link — every dated bullet must "
                            "cite a source (`— Source: [[...]]` or `[...](...)`)",
                            lineno,
                        )
                    )
        elif INDENTED_LINE_RE.match(ln):
            issues.append(
                _issue(
                    "error",
                    rel,
                    "orphaned_subbullet",
                    "orphaned sub-bullet / continuation — evidence bullets are one line",
                    lineno,
                )
            )
        else:
            issues.append(
                _issue(
                    "error",
                    rel,
                    "undated_block",
                    "undated block — evidence files hold only dated bullets and headings",
                    lineno,
                )
            )
    if text.strip() and "# evidence" not in text.lower():
        issues.append(
            _issue("warning", rel, "missing_evidence_heading", "missing `# Evidence (append-only)` heading")
        )
    return issues


def missing_source_linenos(text: str) -> set[int]:
    """1-based line numbers ``_lint_evidence`` reports ``missing_source`` for.

    This is the exact set of lines lint recognizes as uncited dated
    Evidence bullets: lines in YAML frontmatter are skipped (the body
    starts after the frontmatter block), and lines inside HTML comments
    are inert. Callers that repair a reported bullet (triage
    ``evidence_source_repair``) must match against this set, never
    against every raw line, so a dated-looking line lint never flagged
    can never be rewritten.
    """
    return {
        issue["line"]
        for issue in _lint_evidence("", text)
        if issue["code"] == "missing_source" and issue["line"] is not None
    }


# -------------------------------------------------------------- Synthesis ---


def _sections(text: str) -> list[str]:
    return [
        line[3:].strip().lower()
        for line in unfenced_lines(text)
        if line.startswith("## ")
    ]


def _lint_history(rel: str, text: str) -> list[dict]:
    """Append-only area history has dated events, with no summary cap or stamp."""
    issues = []
    for name in _sections(text):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2} · .+", name):
            issues.append(
                _issue(
                    "error",
                    rel,
                    "disallowed_section",
                    f"section `## {name}` must follow `## YYYY-MM-DD · Event`",
                )
            )
    return issues


def _lint_synthesis_area(vault: Vault, rel: str, text: str, resolved: list[str]) -> list[dict]:
    issues: list[dict] = []
    fm = frontmatter_block(text)
    if not fm_date(fm, "synthesized"):
        issues.append(
            _issue("error", rel, "missing_synthesized", "no `synthesized:` date — stamped on every triage rewrite")
        )
    cap = vault.config.lint["synthesis_cap"]
    n_lines = len(text.splitlines())
    if n_lines > cap:
        issues.append(
            _issue(
                "error",
                rel,
                "synthesis_over_cap",
                f"{n_lines} lines exceeds synthesis cap of {cap} "
                "([lint] synthesis_cap in .lexicon.toml) — the cap forces selectivity, "
                "not compaction of evidence",
            )
        )
    for name in _sections(text):
        if name not in SYNTHESIS_ALLOWED_SECTIONS:
            issues.append(
                _issue(
                    "error",
                    rel,
                    "disallowed_section",
                    f"section `## {name}` not allowed — only People, Open decisions, "
                    "Open hypotheses, Direction candidates",
                )
            )
    if not any(target.split("/", 1)[0] in ("Evidence", "Sources") for target in resolved):
        issues.append(
            _issue(
                "warning",
                rel,
                "no_evidence_link",
                "synthesis links to nothing under Evidence/ or Sources/ — "
                "synthesis claims point to evidence",
            )
        )
    return issues


def _lint_decision(rel: str, text: str) -> list[dict]:
    issues: list[dict] = []
    fm = frontmatter_block(text)
    if not fm_date(fm, "decide-by"):
        issues.append(
            _issue(
                "error",
                rel,
                "missing_decide_by",
                "decision file has no `decide-by:` date — undated forks are the failure mode",
            )
        )
    status = ""
    if fm:
        m = re.search(r"^status:\s*(\S+)", fm, re.MULTILINE)
        status = m.group(1).strip().lower() if m else ""
    if status not in DECISION_STATUSES:
        issues.append(
            _issue(
                "error",
                rel,
                "invalid_status",
                f"decision file needs `status:` one of {sorted(DECISION_STATUSES)}",
            )
        )
    accept = re.search(r"^##\s+acceptance test\s*$", text, re.IGNORECASE | re.MULTILINE)
    if not accept:
        issues.append(
            _issue("error", rel, "missing_acceptance_test", "decision file has no `## Acceptance test` section")
        )
    elif not re.search(
        r"^##\s+acceptance test\s*\n+(?:.*\n)*?-\s*\d{4}-\d{2}-\d{2}",
        text,
        re.IGNORECASE | re.MULTILINE,
    ):
        issues.append(
            _issue(
                "error",
                rel,
                "undated_acceptance_test",
                "`## Acceptance test` has no dated entry — it must be frozen with a date",
            )
        )
    return issues


# -------------------------------------------------------------- Direction ---


def _lint_direction(vault: Vault, rel: str, text: str) -> list[dict]:
    issues: list[dict] = []
    current = None
    for line in unfenced_lines(text):
        if line.startswith("## "):
            name = line[3:].strip()
            current = name.lower()
            if current not in DIRECTION_ALLOWED_SECTIONS:
                issues.append(
                    _issue(
                        "error",
                        rel,
                        "disallowed_section",
                        f"section `## {name}` not allowed — only Purpose, Principles and "
                        "Standards. Horizon-bound intent belongs in Synthesis/Objectives.md; "
                        "runnable protocols in Synthesis/Direction/Lenses/",
                    )
                )
            continue
        if current in ("principles", "standards") and TOP_BULLET_RE.match(line.strip()):
            if not DIRECTION_ITEM_RE.match(line.strip()):
                issues.append(
                    _issue(
                        "error",
                        rel,
                        "bad_direction_item",
                        f"item `{line.strip()[:60]}…` — principles/standards are one line, "
                        "ID'd and dated: `- P1 — <one line> (adopted YYYY-MM-DD — [[source]])`",
                    )
                )

    cap = vault.config.lint["direction_cap"]
    n_lines = len(text.splitlines())
    if n_lines > cap:
        issues.append(
            _issue(
                "error",
                rel,
                "direction_over_cap",
                f"{n_lines} lines exceeds direction cap of {cap} "
                "([lint] direction_cap in .lexicon.toml) — "
                "operational detail belongs in docs/ and rules; promoting at cap means retiring",
            )
        )
    if not fm_date(frontmatter_block(text), "direction_updated"):
        issues.append(
            _issue("warning", rel, "missing_direction_updated", "no `direction_updated:` date in frontmatter")
        )
    return issues


def _lint_lens(vault: Vault, rel: str, text: str) -> list[dict]:
    issues: list[dict] = []
    sections = set(_sections(text))
    for required in LENS_REQUIRED_SECTIONS:
        if required not in sections:
            issues.append(
                _issue("error", rel, "missing_section", f"lens missing required section `## {required.title()}`")
            )
    cap = vault.config.lint["lens_cap"]
    n_lines = len(text.splitlines())
    if n_lines > cap:
        issues.append(
            _issue(
                "error",
                rel,
                "lens_over_cap",
                f"{n_lines} lines exceeds lens cap of {cap} ([lint] lens_cap in .lexicon.toml)",
            )
        )
    return issues


# ------------------------------------------------------------- Objectives ---


def _known_direction_areas(vault: Vault) -> list[str]:
    direction = vault.root / "Synthesis" / "Direction"
    if not direction.is_dir():
        return []
    return sorted(
        p.stem for p in direction.glob("*.md") if p.stem.lower() not in ("readme", "index")
    )


def _lint_objectives(vault: Vault, rel: str, text: str) -> list[dict]:
    """Cap, WIG, required fields, area link, and Evidence-path existence."""
    issues: list[dict] = []
    objectives = parse_objectives(text)
    if not objectives:
        return issues
    cap = vault.config.lint["objectives_cap"]

    if len(objectives) > cap:
        issues.append(
            _issue(
                "error",
                rel,
                "objectives_over_cap",
                f"{len(objectives)} active objectives exceeds cap of {cap} — "
                "retire one before opening another",
            )
        )

    wigs = sum(1 for obj in objectives if obj["wig"])
    if wigs != 1:
        issues.append(
            _issue("error", rel, "wig_count", f"expected exactly one [WIG], found {wigs}")
        )

    areas = set(_known_direction_areas(vault))

    for obj in objectives:
        title = obj["title"]
        for key in obj["missing_fields"]:
            issues.append(
                _issue("error", rel, "missing_field", f"`{title}`: missing **{OBJECTIVE_FIELD_LABELS[key]}:**")
            )
        if obj["area"] and obj["area"] not in areas:
            issues.append(
                _issue(
                    "error",
                    rel,
                    "unknown_area",
                    f"`{title}`: area `{obj['area']}` has no Synthesis/Direction/{obj['area']}.md",
                )
            )
        for ev_path in obj["evidence"]:
            if not (vault.root / ev_path).exists():
                issues.append(
                    _issue(
                        "error",
                        rel,
                        "missing_evidence_path",
                        f"`{title}`: Evidence path `{ev_path}` does not exist — "
                        "a dead path makes the review's evidence step silently empty",
                    )
                )
    return issues


# ---------------------------------------------------------------- Routing ---


def _route(rel: str) -> str:
    parts = rel.split("/")
    top = parts[0] if parts else ""
    if top == "Sources":
        return "sources"
    if top == "Evidence":
        return "evidence"
    if top == "Synthesis":
        if rel.startswith("Synthesis/") and rel.endswith(".evidence.md"):
            # Append-only evidence logs (e.g. Synthesis/Objectives.evidence.md):
            # link checks only, no area-summary or direction rules.
            return "synthesis_evidence_log"
        if rel == "Synthesis/Objectives.md":
            return "objectives"
        if len(parts) > 1 and parts[1] == "Direction":
            if len(parts) > 2 and parts[2] == "Lenses":
                return "lens"
            return "direction"
        if len(parts) >= 2 and parts[-2] in ("people", "partners"):
            # Per-person / per-partner reads: synthesis-tier, refreshed at triage.
            # Light contract — no cap, no stamp; content shape is the session's call.
            return "light"
        if len(parts) >= 2 and parts[-2] in ("decisions", "stances"):
            return "decisions"
        if len(parts) == 3 and parts[2] == "history.md":
            return "history"
        return "area"
    return "other"


def _lint_content(vault: Vault, rel: str, text: str, index: _LinkIndex) -> list[dict]:
    if _skippable_rel(rel):
        return []
    issues: list[dict] = []
    resolved: list[str] = []
    for lineno, kind, target, raw in _iter_links(text):
        found = (
            index.resolve_wikilink(target)
            if kind == "wikilink"
            else index.resolve_relative(rel, target)
        )
        resolved.extend(found)
        if not found and not rel.startswith("Sources/Chats/"):
            issues.append(
                _issue(
                    "warning",
                    rel,
                    "unresolved_link",
                    f"unresolved {raw} — no such file in the vault",
                    lineno,
                )
            )

    route = _route(rel)
    if route == "sources":
        issues.extend(_lint_source(rel, text))
    elif route == "evidence":
        issues.extend(_lint_evidence(rel, text))
    elif route == "history":
        issues.extend(_lint_history(rel, text))
    elif route == "area":
        issues.extend(_lint_synthesis_area(vault, rel, text, resolved))
    elif route == "decisions":
        issues.extend(_lint_decision(rel, text))
    elif route == "direction":
        issues.extend(_lint_direction(vault, rel, text))
    elif route == "lens":
        issues.extend(_lint_lens(vault, rel, text))
    elif route == "objectives":
        issues.extend(_lint_objectives(vault, rel, text))
    # "light" (people/partners), "synthesis_evidence_log" and "other" carry
    # no schema rules — link and legacy checks above still apply.

    if _is_legacy_rel(rel):
        issues.append(
            _issue(
                "warning",
                rel,
                "legacy_path",
                f"legacy path `{rel}` still holds content — migrate to the tier "
                "directories (Sources/, Evidence/, Synthesis/)",
            )
        )
    return issues


def _sort_key(issue: dict) -> tuple:
    line = issue["line"] if issue["line"] is not None else -1
    return (issue["path"], line, issue["code"], issue["message"])


def _engine_artifact_message(rel: str) -> str:
    return (
        f"engine artefact `{rel}` — the engine lives in "
        "not-so-fat/lexicon; remove it from the vault (git history keeps it)"
    )


def _lint_engine_artifacts(vault: Vault) -> list[dict]:
    """One warning per engine artefact at the vault root (whole-vault lint only).

    A vault holds knowledge and vault config; the engine lives in
    ``not-so-fat/lexicon``. Pre-split copies of engine scripts, docs, Cursor
    rules/skills and scaffolding left in a vault warn here so drift stays
    visible. Lint only reports — it never deletes.
    """
    issues: list[dict] = []
    root = vault.root
    try:
        scripts = root / "scripts"
        if scripts.is_dir():
            try:
                has_py = any(
                    entry.is_file() and entry.suffix == ".py"
                    for entry in scripts.iterdir()
                )
            except OSError:
                has_py = False
            if has_py:
                issues.append(
                    _issue("warning", "scripts/", "engine_artifact_in_vault", _engine_artifact_message("scripts/"))
                )
    except OSError:
        pass
    for rel in ENGINE_CURSOR_DIRS:
        try:
            if (root / rel.rstrip("/")).is_dir():
                issues.append(
                    _issue("warning", rel, "engine_artifact_in_vault", _engine_artifact_message(rel))
                )
        except OSError:
            continue
    for rel in ENGINE_ROOT_FILES:
        try:
            if (root / rel).is_file():
                issues.append(
                    _issue("warning", rel, "engine_artifact_in_vault", _engine_artifact_message(rel))
                )
        except OSError:
            continue
    try:
        docs = root / "docs"
        if docs.is_dir():
            try:
                names = {entry.name for entry in docs.iterdir() if entry.is_file()}
            except OSError:
                names = set()
            if names & ENGINE_DOC_NAMES:
                issues.append(
                    _issue("warning", "docs/", "engine_artifact_in_vault", _engine_artifact_message("docs/"))
                )
    except OSError:
        pass
    return issues


# ------------------------------------------------------------------ API -----


def lint_text(vault: Vault, rel: str, text: str) -> list[dict]:
    """Lint proposed content for ``rel`` without writing it (the write gate).

    Returns the same issues linting the written file would report; the vault
    on disk is untouched (the proposed path counts as present for link
    resolution, so self-referential links agree either way).
    """
    rel = Vault.normalize_rel(rel)
    vault.resolve_path(rel)
    index = _LinkIndex(vault.root, extra_rel=rel)
    return sorted(_lint_content(vault, rel, text, index), key=_sort_key)


def lint_paths(vault: Vault, rels=None, area: str | None = None) -> dict:
    """Lint the vault (``rels=None``) or the given vault-relative paths.

    Every path goes through :meth:`Vault.resolve_path`; missing paths raise
    ``not_found``. Directories sweep their ``*.md`` subtree. ``area`` limits
    the sweep to one area slug (files outside any area always stay in).
    Returns ``{ok, errors, warnings, checked}`` with ``checked`` counting
    the linted files.
    """
    if rels is None:
        files = _iter_md_files(vault.root, vault.root)
    else:
        files = []
        for raw in rels:
            rel = Vault.normalize_rel(raw)
            path = vault.resolve_path(rel)
            if not path.exists():
                raise LexiconError("not_found", f"no such file: {rel}")
            if path.is_dir():
                files.extend(_iter_md_files(vault.root, path))
            elif (
                path.is_file()
                and path.suffix == ".md"
                and not _skippable_rel(rel)
            ):
                files.append(rel)
        files = sorted(set(files))

    if area is not None:
        wanted = area.lower()
        files = [
            rel
            for rel in files
            if (vault.source_area(rel) or "").lower() in ("", wanted)
        ]

    index = _LinkIndex(vault.root)
    errors: list[dict] = []
    warnings: list[dict] = []
    for rel in files:
        for found in _lint_content(vault, rel, read_text(vault.root / rel), index):
            (errors if found["level"] == "error" else warnings).append(found)
    if rels is None:
        warnings.extend(_lint_engine_artifacts(vault))
    errors.sort(key=_sort_key)
    warnings.sort(key=_sort_key)
    return {"ok": not errors, "errors": errors, "warnings": warnings, "checked": len(files)}
