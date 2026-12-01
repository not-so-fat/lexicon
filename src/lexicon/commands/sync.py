"""``lexicon sync``: commit, pull with rebase, push; timer install/uninstall."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

from lexicon import sync as sync_engine
from lexicon.vault import resolve_root
from lexicon.writes import vault_lock

PLATFORMS = ("auto", "systemd", "launchd")


def _exit_code(status: str) -> int:
    return 1 if status in ("conflict", "error") else 0


def run_sync(vault) -> tuple[dict, int]:
    """Run a serialized vault sync. Shared by the CLI and the MCP server."""
    with vault_lock(vault):
        result = sync_engine.sync_vault(vault)
    return result, _exit_code(result["status"])


def run(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    return run_sync(vault)


def render(result: dict) -> str:
    if "platform" in result:
        return _render_timer(result)
    lines = [
        f"status: {result.get('status')}",
        f"committed: {result.get('committed')}",
        f"commit: {result.get('commit')}",
        f"pulled: {result.get('pulled')}",
        f"pushed: {result.get('pushed')}",
        f"conflicts: {result.get('conflicts')}",
        f"message: {result.get('message')}",
    ]
    return "\n".join(lines)


# Timer installers


def resolve_platform(platform: str) -> str:
    """Map ``auto`` to the current OS; explicit names pass through."""
    if platform != "auto":
        return platform
    return "launchd" if sys.platform == "darwin" else "systemd"


def lexicon_argv(vault) -> list[str]:
    """Absolute argv invoking ``lexicon --root <root> sync`` for this vault."""
    exe = shutil.which("lexicon")
    if exe:
        base = [os.path.abspath(exe)]
    else:
        base = [os.path.abspath(sys.executable), "-m", "lexicon"]
    return [*base, "--root", str(vault.root), "sync"]


def timer_path(home: Path | str, argv: list[str] | None = None) -> str:
    """Build the PATH recorded in timer units at install time.

    Order: the parent directory of the ``lexicon`` executable (the path
    used in ``argv``, not symlink-resolved; for the ``python -m lexicon``
    fallback the directory of ``sys.executable``), then the parent
    directories of ``qmd`` and ``node`` when found, followed by the
    default ``$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin``
    with ``$HOME`` expanded to the absolute home directory. Duplicates are
    removed (first occurrence wins) and empty entries are dropped. Missing
    ``qmd``/``node`` is not an error.
    """
    home_abs = os.path.abspath(os.fspath(home))
    parts: list[str] = []
    if argv:
        first = argv[0] if argv else ""
        if first:
            directory = os.path.dirname(first)
            if directory:
                if not os.path.isabs(directory):
                    directory = os.path.abspath(directory)
                parts.append(directory)
    else:
        exe = shutil.which("lexicon")
        if exe:
            directory = os.path.dirname(os.path.abspath(exe))
        else:
            directory = os.path.dirname(os.path.abspath(sys.executable))
        if directory:
            parts.append(directory)
    for name in ("qmd", "node"):
        found = shutil.which(name)
        if found:
            directory = os.path.dirname(os.path.abspath(found))
            if directory:
                parts.append(directory)
    parts.extend(
        [
            os.path.join(home_abs, ".local", "bin"),
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
        ]
    )
    seen: set[str] = set()
    ordered: list[str] = []
    for part in parts:
        if not part or part in seen:
            continue
        seen.add(part)
        ordered.append(part)
    return ":".join(ordered)


def _systemd_path_line(path: str) -> str:
    """Render ``Environment=PATH=...``, quoting only when needed."""
    if any(ch in path for ch in (" ", "\t", "\n", '"', "'", "\\")):
        escaped = path.replace("\\", "\\\\").replace('"', '\\"')
        return f'Environment="PATH={escaped}"'
    return f"Environment=PATH={path}"


def systemd_unit_name(vault_id: str) -> str:
    return f"lexicon-sync-{vault_id}"


def systemd_paths(home: Path, vault_id: str) -> tuple[Path, Path]:
    directory = home / ".config" / "systemd" / "user"
    unit = systemd_unit_name(vault_id)
    return directory / f"{unit}.service", directory / f"{unit}.timer"


def render_systemd_service(
    vault, argv: list[str], path: str | None = None
) -> str:
    if path is None:
        path = timer_path(Path.home(), argv)
    return (
        "[Unit]\n"
        f"Description=Lexicon vault sync ({vault.vault_id})\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"{_systemd_path_line(path)}\n"
        f"ExecStart={shlex.join(argv)}\n"
    )


def render_systemd_timer(vault) -> str:
    minutes = vault.config.sync_interval_minutes
    return (
        "[Unit]\n"
        f"Description=Lexicon vault sync timer ({vault.vault_id})\n"
        "\n"
        "[Timer]\n"
        "OnBootSec=1min\n"
        f"OnUnitActiveSec={minutes}min\n"
        "Persistent=true\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def launchd_label(vault_id: str) -> str:
    return f"com.lexicon.sync.{vault_id}"


def launchd_path(home: Path, vault_id: str) -> Path:
    return home / "Library" / "LaunchAgents" / f"{launchd_label(vault_id)}.plist"


def render_launchd_plist(
    vault, argv: list[str], path: str | None = None
) -> str:
    if path is None:
        path = timer_path(Path.home(), argv)
    seconds = vault.config.sync_interval_minutes * 60
    log = _xml_escape(str(vault.cache_dir / "sync.log"))
    args_xml = "\n".join(f"        <string>{_xml_escape(arg)}</string>" for arg in argv)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"'
        ' "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        "    <key>Label</key>\n"
        f"    <string>{_xml_escape(launchd_label(vault.vault_id))}</string>\n"
        "    <key>ProgramArguments</key>\n"
        "    <array>\n"
        f"{args_xml}\n"
        "    </array>\n"
        "    <key>EnvironmentVariables</key>\n"
        "    <dict>\n"
        "        <key>PATH</key>\n"
        f"        <string>{_xml_escape(path)}</string>\n"
        "    </dict>\n"
        "    <key>StartInterval</key>\n"
        f"    <integer>{seconds}</integer>\n"
        "    <key>RunAtLoad</key>\n"
        "    <true/>\n"
        "    <key>StandardOutPath</key>\n"
        f"    <string>{log}</string>\n"
        "    <key>StandardErrorPath</key>\n"
        f"    <string>{log}</string>\n"
        "</dict>\n"
        "</plist>\n"
    )


def _timer_files(vault, platform: str) -> dict[str, str]:
    """Return ``{path: content}`` for every file the platform manages."""
    home = Path.home()
    argv = lexicon_argv(vault)
    path = timer_path(home, argv)
    if platform == "systemd":
        service_path, timer = systemd_paths(home, vault.vault_id)
        return {
            str(service_path): render_systemd_service(vault, argv, path),
            str(timer): render_systemd_timer(vault),
        }
    plist = launchd_path(home, vault.vault_id)
    return {str(plist): render_launchd_plist(vault, argv, path)}


def _run_step(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True)


def install_timer(vault, platform: str, dry_run: bool, enable: bool) -> dict:
    """Write timer files and, unless ``enable`` is false, enable them."""
    resolved = resolve_platform(platform)
    contents = _timer_files(vault, resolved)
    files = sorted(contents)
    if dry_run:
        return {
            "ok": True,
            "platform": resolved,
            "files": files,
            "enabled": False,
            "dry_run": True,
            "contents": contents,
            "message": f"would write {len(files)} file(s); nothing written",
        }
    for path, text in contents.items():
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    if resolved == "launchd":
        # The plist redirects stdout/stderr to <cache_dir>/sync.log; the
        # directory must exist before launchd starts the job.
        vault.cache_dir.mkdir(parents=True, exist_ok=True)
    if not enable:
        return {
            "ok": True,
            "platform": resolved,
            "files": files,
            "enabled": False,
            "message": f"wrote {len(files)} file(s); not enabled",
        }
    if resolved == "systemd":
        unit = f"{systemd_unit_name(vault.vault_id)}.timer"
        reload = _run_step(["systemctl", "--user", "daemon-reload"])
        if reload.returncode != 0:
            detail = reload.stderr.strip() or reload.stdout.strip()
            return {
                "ok": False,
                "platform": resolved,
                "files": files,
                "enabled": False,
                "message": f"systemctl daemon-reload failed: {detail}",
            }
        active = _run_step(["systemctl", "--user", "enable", "--now", unit])
        if active.returncode != 0:
            detail = active.stderr.strip() or active.stdout.strip()
            return {
                "ok": False,
                "platform": resolved,
                "files": files,
                "enabled": False,
                "message": f"systemctl enable --now {unit} failed: {detail}",
            }
    else:
        (plist,) = files
        # Unload any existing job so re-install is idempotent; ignore failure
        # when nothing is loaded.
        _run_step(["launchctl", "bootout", f"gui/{os.getuid()}", plist])
        boot = _run_step(["launchctl", "bootstrap", f"gui/{os.getuid()}", plist])
        if boot.returncode != 0:
            detail = boot.stderr.strip() or boot.stdout.strip()
            return {
                "ok": False,
                "platform": resolved,
                "files": files,
                "enabled": False,
                "message": f"launchctl bootstrap failed: {detail}",
            }
    return {
        "ok": True,
        "platform": resolved,
        "files": files,
        "enabled": True,
        "message": f"installed and enabled {resolved} timer",
    }


def uninstall_timer(vault, platform: str, dry_run: bool, unload: bool) -> dict:
    """Remove timer files and, unless ``unload`` is false, unload them first."""
    resolved = resolve_platform(platform)
    managed = sorted(_timer_files(vault, resolved))
    if dry_run:
        present = [path for path in managed if Path(path).exists()]
        return {
            "ok": True,
            "platform": resolved,
            "files": present,
            "enabled": False,
            "dry_run": True,
            "message": f"would remove {len(present)} file(s); nothing removed",
        }
    if unload:
        if resolved == "systemd":
            unit = f"{systemd_unit_name(vault.vault_id)}.timer"
            stopped = _run_step(["systemctl", "--user", "disable", "--now", unit])
            if stopped.returncode != 0:
                detail = stopped.stderr.strip() or stopped.stdout.strip()
                return {
                    "ok": False,
                    "platform": resolved,
                    "files": [],
                    "enabled": False,
                    "message": f"systemctl disable --now {unit} failed: {detail}",
                }
        else:
            (plist,) = managed
            out = _run_step(
                ["launchctl", "bootout", f"gui/{os.getuid()}", plist]
            )
            if out.returncode != 0:
                detail = out.stderr.strip() or out.stdout.strip()
                return {
                    "ok": False,
                    "platform": resolved,
                    "files": [],
                    "enabled": False,
                    "message": f"launchctl bootout failed: {detail}",
                }
    removed = []
    for path in managed:
        target = Path(path)
        if target.exists():
            target.unlink()
            removed.append(path)
    if unload and resolved == "systemd":
        reload = _run_step(["systemctl", "--user", "daemon-reload"])
        if reload.returncode != 0:
            detail = reload.stderr.strip() or reload.stdout.strip()
            return {
                "ok": False,
                "platform": resolved,
                "files": removed,
                "enabled": False,
                "message": f"systemctl daemon-reload failed: {detail}",
            }
    if not removed:
        return {
            "ok": True,
            "platform": resolved,
            "files": [],
            "enabled": False,
            "message": "nothing to remove",
        }
    return {
        "ok": True,
        "platform": resolved,
        "files": removed,
        "enabled": False,
        "message": f"removed {len(removed)} file(s)",
    }


def run_timer(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    enable = not args.no_enable
    if args.sync_action == "install-timer":
        result = install_timer(vault, args.platform, args.dry_run, enable)
    else:
        result = uninstall_timer(vault, args.platform, args.dry_run, enable)
    return result, 0 if result["ok"] else 1


def _render_timer(result: dict) -> str:
    lines = [f"platform: {result.get('platform')}", f"enabled: {result.get('enabled')}"]
    files = result.get("files", [])
    if result.get("dry_run") and "contents" in result:
        for path in files:
            lines.append(f"--- {path} ---")
            lines.append(result["contents"][path].rstrip("\n"))
    elif files:
        lines.append("files:")
        lines.extend(f"  {path}" for path in files)
    else:
        lines.append("files: none")
    if result.get("message"):
        lines.append(f"message: {result['message']}")
    return "\n".join(lines)


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "sync", help="Commit vault changes, pull with rebase, and push."
    )
    sub = parser.add_subparsers(dest="sync_action", metavar="action")
    for name, help_text in (
        ("install-timer", "Install a periodic sync timer for this vault."),
        ("uninstall-timer", "Remove the periodic sync timer for this vault."),
    ):
        child = sub.add_parser(name, help=help_text)
        child.add_argument(
            "--platform",
            choices=PLATFORMS,
            default="auto",
            help="Timer platform (default: auto).",
        )
        child.add_argument(
            "--dry-run",
            action="store_true",
            help="Print file paths and contents without writing.",
        )
        child.add_argument(
            "--no-enable",
            action="store_true",
            help="Write or remove files without enabling or unloading.",
        )
        child.set_defaults(func=run_timer)
    parser.set_defaults(func=run)
