"""``lexicon doctor``: one health report for the install and its vault."""

from __future__ import annotations

import argparse

from lexicon import doctor as doctor_mod


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "doctor", help="Check install and vault health."
    )
    # Accept the global flag after the subcommand too
    # (``lexicon --root <vault> doctor --json``); SUPPRESS keeps the
    # global ``--json`` when the trailing one is absent.
    parser.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS,
        help="Print the machine-readable result.",
    )
    parser.set_defaults(func=run)


def run(args) -> tuple[dict, int]:
    result = doctor_mod.run_doctor(explicit_root=args.root)
    return result, 0 if result["ok"] else 1


_STATUS_TAG = {"ok": "ok", "warn": "warn", "fail": "FAIL", "skip": "skip"}


def render(result: dict) -> str:
    lines: list[str] = []
    for check in result.get("checks", []):
        status = check.get("status", "?")
        tag = _STATUS_TAG.get(status, status)
        lines.append(f"[{tag}] {check.get('id', '?')} {check.get('detail', '')}".rstrip())
        fix = check.get("fix")
        if fix and status in ("fail", "warn"):
            for fix_line in str(fix).splitlines():
                lines.append(f"  fix: {fix_line}")
    counts = {"ok": 0, "warn": 0, "fail": 0}
    for check in result.get("checks", []):
        if check.get("status") in counts:
            counts[check["status"]] += 1
    lines.append(f"doctor: {counts['ok']} ok, {counts['warn']} warn, {counts['fail']} fail")
    return "\n".join(lines)
