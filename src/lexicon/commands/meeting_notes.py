"""``lexicon meeting-notes pending|run``: backfill linked meeting notes.

Both subcommands print one JSON object with ``pending``, ``created``
and ``errors`` arrays. ``pending`` is read-only on every host; ``run``
writes only as the VPS writer (Linux, ``LEXICON_MEETING_WRITER=vps``)
and exits 1 with partial results when any record failed, so a failed
gap stays pending and recovers on the next run.
"""

from __future__ import annotations

import argparse

from lexicon import meeting_notes
from lexicon.errors import LexiconError
from lexicon.vault import resolve_root


def _vault_or_error(args):
    """Resolve the vault, or return (None, error_result) for a clean exit-1."""
    try:
        return resolve_root(explicit=args.root), None
    except LexiconError as exc:
        result = {
            "pending": [],
            "created": [],
            "errors": [
                {"path": None, "code": exc.code, "message": exc.message}
            ],
        }
        return None, result


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "meeting-notes",
        help="List or backfill meeting notes for outstanding transcripts.",
    )
    sub = parser.add_subparsers(dest="meeting_notes_command", metavar="command")
    sub.required = True
    for name, help_text in (
        ("pending", "List transcripts with no meeting note (read-only)."),
        ("run", "Summarize pending transcripts and write meeting notes (VPS writer only)."),
    ):
        child = sub.add_parser(name, help=help_text)
        # Allow the trailing `--json` form used in the documented calls;
        # SUPPRESS keeps the global flag's value when it precedes the
        # subcommand and does not clobber it with a subparser default.
        child.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        if name == "run":
            child.add_argument(
                "--summarizer-cmd",
                default=None,
                help="Read-only summarizer command (default: "
                "$LEXICON_MEETING_SUMMARIZER_CMD or "
                "`codex exec --sandbox read-only -`).",
            )
    sub.choices["pending"].set_defaults(func=_pending)
    sub.choices["run"].set_defaults(func=_run)


def _pending(args) -> tuple[dict, int]:
    vault, error_result = _vault_or_error(args)
    if vault is None:
        return error_result, 1
    return meeting_notes.pending_notes(vault)


def _run(args) -> tuple[dict, int]:
    vault, error_result = _vault_or_error(args)
    if vault is None:
        return error_result, 1
    return meeting_notes.run_notes(
        vault, summarizer_cmd=getattr(args, "summarizer_cmd", None)
    )


def render(result: dict) -> str:
    lines: list[str] = []
    for path in result.get("created", []):
        lines.append(f"created {path}")
    for entry in result.get("pending", []):
        lines.append(
            "pending {path} origin={origin} account={account} "
            "area={area} landed_at={landed_at}".format(
                path=entry.get("path"),
                origin=entry.get("origin") or "-",
                account=entry.get("account") or "-",
                area=entry.get("area") or "-",
                landed_at=entry.get("landed_at") or "-",
            )
        )
    for diag in result.get("errors", []):
        where = f"{diag.get('path')}: " if diag.get("path") else ""
        lines.append(f"error [{diag.get('code')}]: {where}{diag.get('message')}")
    return "\n".join(lines)
