"""Workflow guides served from the engine package.

Three synthesized guides live in ``lexicon/templates/guides/`` and are
served on demand by ``lexicon guide``, the ``lexicon_guide`` MCP tool,
and MCP prompts (``prompts/list`` / ``prompts/get``). They are never
copied into a vault.
"""

from __future__ import annotations

from importlib import resources

from lexicon.errors import LexiconError

#: (name, description), sorted by name.
_GUIDES: tuple[tuple[str, str], ...] = (
    ("process_meeting",
     "Turn Fireflies/HiDock/manual transcripts into meeting notes and evidence"),
    ("triage_area",
     "Recap one area, rewrite its synthesis, and clean the Ideas queue"),
    ("weekly_review",
     "Review objectives and Direction across all areas"),
)

NAMES: tuple[str, ...] = tuple(name for name, _ in _GUIDES)

_BY_NAME = {name: desc for name, desc in _GUIDES}


def list_guides() -> list[dict]:
    """Describe every packaged workflow guide, sorted by name."""
    return [
        {"name": name, "description": desc}
        for name, desc in sorted(_GUIDES)
    ]


def get_guide(name: str) -> str:
    """Return the raw text of one packaged workflow guide."""
    if name not in _BY_NAME:
        valid = ", ".join(NAMES)
        raise LexiconError(
            "unknown_guide",
            f"unknown guide: {name!r} (expected one of: {valid})",
        )
    return (
        resources.files("lexicon") / "templates" / "guides" / f"{name}.md"
    ).read_text(encoding="utf-8")


def describe_guide(name: str) -> dict:
    """Return the name/description entry for one guide."""
    if name not in _BY_NAME:
        valid = ", ".join(NAMES)
        raise LexiconError(
            "unknown_guide",
            f"unknown guide: {name!r} (expected one of: {valid})",
        )
    return {"name": name, "description": _BY_NAME[name]}
