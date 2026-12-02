"""``lexicon hidock``: ingest HiDock organizer output into the vault."""

from __future__ import annotations

from lexicon.plugins import hidock as plugin
from lexicon.vault import resolve_root


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "hidock", help="Ingest HiDock organizer output into the vault."
    )
    nested = parser.add_subparsers(dest="hidock_command", metavar="hidock-command")
    nested.required = True
    export_p = nested.add_parser(
        "export", help="Convert organizer Markdown to record JSON files."
    )
    export_p.add_argument(
        "--organizer-output", required=True,
        help="Organizer Markdown dir (outside the vault).",
    )
    export_p.add_argument("--out", required=True, help="Record JSON output dir.")
    export_p.set_defaults(func=run_export)
    cap_p = nested.add_parser("capture-dir", help="Capture every record file in DIR.")
    cap_p.add_argument("dir", help="Record JSON directory")
    cap_p.set_defaults(func=run_capture_dir)
    run_p = nested.add_parser("run", help="Run organizer, export, and capture.")
    run_p.add_argument(
        "--limit", type=int, default=None, help="Max files per phase (testing)"
    )
    run_p.set_defaults(func=run_run)


def run_export(args) -> tuple[dict, int]:
    written = plugin.export_records(args.organizer_output, args.out)
    return {"ok": True, "command": "export", "records": written}, 0


def run_capture_dir(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    code = plugin.capture_dir(args.dir, vault)
    return {"ok": code == 0, "command": "capture-dir"}, code


def run_run(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    code = plugin.run_pipeline(limit=args.limit, vault=vault)
    return {"ok": code == 0, "command": "run"}, code


def render(result: dict) -> str:
    # Outcomes are printed incrementally while the command runs
    # (export counts to stderr, per-note capture lines to stdout);
    # nothing remains to render.
    return ""
