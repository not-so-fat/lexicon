"""``lexicon info``: show vault identity, cache dir, and approval policy."""

from __future__ import annotations

from lexicon.config import CHANGE_TYPES
from lexicon.vault import resolve_root


def register(subparsers) -> None:
    parser = subparsers.add_parser("info", help="Show vault identity and approval policy.")
    parser.set_defaults(func=run)


def run(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    result = {
        "ok": True,
        "root": str(vault.root),
        "vault_id": vault.vault_id,
        "schema_version": vault.config.schema_version,
        "cache_dir": str(vault.cache_dir),
        "approval": {name: vault.config.approval[name] for name in CHANGE_TYPES},
    }
    return result, 0


def render(result: dict) -> str:
    lines = [
        f"root: {result['root']}",
        f"vault_id: {result['vault_id']}",
        f"schema_version: {result['schema_version']}",
        f"cache_dir: {result['cache_dir']}",
        "approval:",
    ]
    lines.extend(f"  {name}: {policy}" for name, policy in result["approval"].items())
    return "\n".join(lines)
