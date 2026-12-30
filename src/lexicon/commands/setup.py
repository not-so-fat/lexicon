"""``lexicon setup``: idempotent one-command install and upgrade."""

from __future__ import annotations

from lexicon import setup as setup_mod


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "setup", help="Install or upgrade Lexicon on this machine."
    )
    parser.add_argument("--vault", default=None, help="Vault git URL to clone.")
    parser.add_argument("--path", default=None, help="Vault directory to clone or adopt.")
    parser.add_argument(
        "--fix-obsidian-git", action="store_true",
        help="Zero Obsidian Git auto-sync keys (with backup).",
    )
    parser.add_argument(
        "--fix-deny", action="store_true",
        help="Remove legacy triage deny rules (with backup); decisions are audited in git.",
    )
    parser.add_argument(
        "--no-timer", action="store_true", help="Skip the sync timer install."
    )
    parser.add_argument(
        "--no-index", action="store_true", help="Skip building the search index."
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Report what would change without writing.",
    )
    parser.add_argument(
        "--with", dest="with_plugins", action="append", default=None,
        choices=("fireflies", "hidock", "audio"), metavar="PLUGIN",
        help="Prepare an optional plugin (repeatable): fireflies, hidock, audio.",
    )
    parser.add_argument(
        "--agent", dest="agents", action="append", default=None,
        choices=("claude", "codex", "cursor"), metavar="AGENT",
        help="Register the MCP server with an agent client "
        "(repeatable): claude, codex, cursor.",
    )
    parser.set_defaults(func=run)


def run(args) -> tuple[dict, int]:
    path_arg = getattr(args, "path", None) or getattr(args, "root", None)
    result = setup_mod.run_setup(
        vault_url=getattr(args, "vault", None),
        path=path_arg,
        fix_obsidian_git=bool(getattr(args, "fix_obsidian_git", False)),
        fix_deny=bool(getattr(args, "fix_deny", False)),
        no_timer=bool(getattr(args, "no_timer", False)),
        no_index=bool(getattr(args, "no_index", False)),
        dry_run=bool(getattr(args, "dry_run", False)),
        with_plugins=getattr(args, "with_plugins", None),
        agents=getattr(args, "agents", None),
    )
    return result, 0 if result["ok"] else 1


def render(result: dict) -> str:
    lines: list[str] = []
    if result.get("dry_run"):
        lines.append("dry-run: no writes")
    for step in result.get("steps", []):
        status = step.get("status", "?")
        name = step.get("name", "?")
        detail = step.get("detail", "")
        lines.append(f"[{status}] {name} {detail}".rstrip())
        fix = step.get("fix")
        if fix and status in ("fail", "warn"):
            for fix_line in str(fix).splitlines():
                lines.append(f"  fix: {fix_line}")
    root = result.get("root")
    if root:
        lines.append(f"vault: {root}")
        if result.get("vault_id"):
            lines.append(f"vault_id: {result['vault_id']}")
    if result.get("version"):
        lines.append(f"lexicon: {result['version']}")
    if root:
        lines.append("next:")
        lines.append("  lexicon doctor")
        lines.append('  lexicon search "..."')
        lines.append(f'  lexicon setup --agent claude --path "{root}"')
        lines.append(
            f'  claude mcp add lexicon --scope user -- lexicon --root "{root}" mcp')
    return "\n".join(lines)
