"""``lexicon init``: create the vault layout and marker."""

from __future__ import annotations

import os
import re
import secrets
from importlib import resources
from pathlib import Path

from lexicon.config import MARKER_NAME, VAULT_ID_RE, load_config
from lexicon.errors import LexiconError

LAYOUT_DIRS = (
    "Sources/Chats",
    "Sources/Ideas",
    "Sources/Meetings",
    "Sources/Transcripts",
    "Sources/Clippings",
    "Evidence",
    "Synthesis/Direction/Lenses",
    "Metadata/pending",
    "Metadata/recap",
    "Metadata/review",
)

TEMPLATE_FILES = {
    "sources_README.md": "Sources/README.md",
    "evidence_README.md": "Evidence/README.md",
    "synthesis_README.md": "Synthesis/README.md",
    "metadata_README.md": "Metadata/README.md",
    "area_registry.md": "Metadata/area_registry.md",
    "objectives.md": "Synthesis/Objectives.md",
}

GITIGNORE_TEMPLATE = "gitignore"
GITIGNORE_REL = ".gitignore"

#: Per-device entries every vault `.gitignore` must carry. Shared `.obsidian/`
#: config stays tracked; only these paths are ignored.
GITIGNORE_ENTRIES = (
    ".obsidian/workspace.json",
    ".obsidian/workspace-mobile.json",
    ".obsidian/workspaces.json",
    ".obsidian/cache/",
    ".obsidian/plugins/*/cache/",
    ".trash/",
    ".tmp/",
    ".DS_Store",
)


def default_vault_id(target: Path) -> str:
    """Derive ``<dir-name-slug>-<6 hex>`` for a fresh vault."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", target.name.lower()).strip(".-_")
    if not slug:
        slug = "vault"
    slug = slug[:57]
    return f"{slug}-{secrets.token_hex(3)}"


def _template_text(name: str) -> str:
    return (resources.files("lexicon") / "templates" / "vault" / name).read_text(encoding="utf-8")


def _marker_text(vault_id: str) -> str:
    return (
        f'vault_id = "{vault_id}"\n'
        "schema_version = 1\n"
        "\n"
        "[triage.approval]\n"
        'new_evidence = "auto_approve"\n'
        'evidence_source_repair = "require_approval"\n'
        'synthesis_edit = "require_approval"\n'
        'idea_create = "auto_approve"\n'
        'idea_status = "require_approval"\n'
        'note_retire = "require_approval"\n'
        'direction_edit = "require_approval"\n'
        'objectives_edit = "require_approval"\n'
        "\n"
        "[triage.self_retire]\n"
        "enabled = true\n"
        "window_hours = 24\n"
        "\n"
        "[sync]\n"
        "interval_minutes = 3\n"
    )


def init_vault(target: str | Path, vault_id: str | None = None) -> dict:
    """Create missing vault paths under ``target`` without overwriting."""
    root = Path(os.path.abspath(target))
    root.mkdir(parents=True, exist_ok=True)
    created: list[str] = []

    marker = root / MARKER_NAME
    if marker.is_file():
        effective_id = load_config(root).vault_id
    else:
        effective_id = vault_id or default_vault_id(root)
        if not VAULT_ID_RE.fullmatch(effective_id):
            raise LexiconError("invalid_marker", f"invalid vault_id: {effective_id!r}")
        marker.write_text(_marker_text(effective_id), encoding="utf-8")
        created.append(MARKER_NAME)

    for rel in LAYOUT_DIRS:
        path = root / rel
        if not path.exists():
            path.mkdir(parents=True, exist_ok=True)
            created.append(rel)

    for template_name, rel in TEMPLATE_FILES.items():
        path = root / rel
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(_template_text(template_name), encoding="utf-8")
            created.append(rel)

    gitignore = root / GITIGNORE_REL
    if not gitignore.exists():
        gitignore.write_text(_template_text(GITIGNORE_TEMPLATE), encoding="utf-8")
        created.append(GITIGNORE_REL)
    else:
        text = gitignore.read_text(encoding="utf-8")
        present = {line.strip() for line in text.splitlines()}
        missing = [entry for entry in GITIGNORE_ENTRIES if entry not in present]
        if missing:
            prefix = "" if text.endswith("\n") or not text else "\n"
            with gitignore.open("a", encoding="utf-8") as fh:
                fh.write(prefix + "".join(f"{entry}\n" for entry in missing))
            created.append(GITIGNORE_REL)

    return {
        "ok": True,
        "root": str(root),
        "vault_id": effective_id,
        "created": sorted(created),
    }


def register(subparsers) -> None:
    parser = subparsers.add_parser("init", help="Initialize a vault in PATH (default: cwd).")
    parser.add_argument("path", nargs="?", default=None, help="Vault directory to create.")
    parser.add_argument("--vault-id", default=None, help="Vault id (default: derived).")
    parser.set_defaults(func=run)


def run(args) -> tuple[dict, int]:
    result = init_vault(args.path or os.getcwd(), args.vault_id)
    return result, 0


def render(result: dict) -> str:
    lines = [f"initialized {result['root']}", f"vault_id: {result['vault_id']}"]
    created = result.get("created", [])
    if created:
        lines.append("created:")
        lines.extend(f"  {rel}" for rel in created)
    else:
        lines.append("created: nothing new")
    return "\n".join(lines)
