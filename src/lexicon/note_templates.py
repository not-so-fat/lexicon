"""Note templates served from the engine package.

Seven starter templates live in ``lexicon/templates/notes/`` and are served
on demand by ``lexicon template`` and the ``lexicon_template_*`` MCP tools.
They are never copied into a vault.
"""

from __future__ import annotations

from importlib import resources

from lexicon.errors import LexiconError

#: (kind, suggested_path, description), sorted by kind.
_TEMPLATES: tuple[tuple[str, str, str], ...] = (
    ("clipping", "Sources/Clippings/",
     "Saved web page awaiting triage"),
    ("decision", "Synthesis/<area>/decisions/<slug>.md",
     "Open decision with frame and acceptance test"),
    ("idea", "Sources/Ideas/<area>/",
     "Idea draft awaiting triage"),
    ("lens", "Synthesis/Direction/Lenses/<name>.md",
     "Runnable protocol behind a direction standard"),
    ("meeting", "Sources/Meetings/<area>/",
     "Meeting note with summary and action items"),
    ("resources", "Synthesis/<area>/resources.md",
     "Area asset pointers and access routes"),
    ("synthesis", "Synthesis/<area>.md",
     "Area synthesis rewritten each triage"),
)

KINDS: tuple[str, ...] = tuple(kind for kind, _, _ in _TEMPLATES)

_BY_KIND = {kind: (path, desc) for kind, path, desc in _TEMPLATES}


def list_templates() -> list[dict]:
    """Describe every packaged note template, sorted by kind."""
    return [
        {"kind": kind, "description": desc, "suggested_path": path}
        for kind, path, desc in sorted(_TEMPLATES)
    ]


def get_template(kind: str) -> str:
    """Return the raw text of one packaged note template."""
    if kind not in _BY_KIND:
        valid = ", ".join(KINDS)
        raise LexiconError(
            "unknown_template",
            f"unknown template: {kind!r} (expected one of: {valid})",
        )
    return (
        resources.files("lexicon") / "templates" / "notes" / f"{kind}.md"
    ).read_text(encoding="utf-8")
