"""Command-line entry point: global flags, subcommand discovery, output."""

from __future__ import annotations

import argparse
import importlib
import json
import pkgutil
import sys

import lexicon.commands
from lexicon import __version__
from lexicon.errors import LexiconError


def _discover(subparsers) -> dict:
    """Import every module in ``lexicon.commands`` and register its subcommand."""
    modules = {}
    for info in pkgutil.iter_modules(lexicon.commands.__path__):
        module = importlib.import_module(f"lexicon.commands.{info.name}")
        register = getattr(module, "register", None)
        if register is None:
            continue
        register(subparsers)
        modules[info.name] = module
    return modules


def build_parser() -> tuple[argparse.ArgumentParser, dict]:
    parser = argparse.ArgumentParser(
        prog="lexicon", description="Lexicon engine: local Markdown knowledge base."
    )
    parser.add_argument("--root", metavar="PATH", default=None, help="Vault root (explicit).")
    parser.add_argument("--json", action="store_true", help="Print the machine-readable result.")
    parser.add_argument(
        "--version", action="version", version=f"lexicon {__version__}"
    )
    subparsers = parser.add_subparsers(dest="command", metavar="command")
    subparsers.required = True
    modules = _discover(subparsers)
    return parser, modules


def _default_render(result: dict) -> str:
    if isinstance(result, dict):
        return "\n".join(f"{key}: {value}" for key, value in result.items())
    return str(result)


def main(argv: list[str] | None = None) -> int:
    parser, modules = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, "func", None)
    module = modules.get(args.command)
    try:
        result, exit_code = handler(args)
    except LexiconError as exc:
        payload = {"ok": False, "error": exc.to_dict()}
        if args.json:
            print(json.dumps(payload))
        else:
            print(f"error [{exc.code}]: {exc.message}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result))
        return exit_code
    render = getattr(module, "render", None)
    text = render(result) if render is not None else _default_render(result)
    if text:
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")
    return exit_code
