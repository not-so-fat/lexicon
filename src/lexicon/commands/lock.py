"""``lexicon lock``: run one command while holding the vault write lock.

Lexicon serializes every engine writer (capture, triage submit, sync,
Fireflies fetches) on one per-vault lock and assumes nothing else touches
the worktree between its ``git add``, commit and ``pull --rebase``. A tool
outside the engine that writes or commits in the vault takes the same lock
through this command instead of copying the lock file's location:

    lexicon --root ~/vault lock --timeout 900 -- ./write-and-commit.sh

The command runs with inherited stdin, stdout, stderr and environment, and
the lock is released when it exits. The exit code is the command's own
(128 + N when signal N ended it). SIGTERM sent to ``lexicon`` is
forwarded to the command; SIGINT and SIGHUP, which a terminal already sends
to the whole process group, are ignored by ``lexicon`` itself. Either way
the command is waited for, so the lock is never released while it runs.
A lock wait that times out exits 2 with ``lock_timeout`` and never starts
the command; a command that cannot be started exits 2 with
``command_not_found``.

The child must not run Lexicon writes on the same vault: the lock is held
by this process, so a nested engine write waits for it and times out.
"""

from __future__ import annotations

import argparse
import signal
import subprocess

from lexicon.errors import LexiconError
from lexicon.vault import resolve_root
from lexicon.writes import vault_lock

DEFAULT_TIMEOUT = 60.0
_FORWARDED = (signal.SIGTERM,)
_IGNORED = (signal.SIGINT, signal.SIGHUP)


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "lock",
        help="Run a command while holding the vault write lock.",
        description=(
            "Wait for the vault write lock, run COMMAND with it held, and release it "
            "when COMMAND exits. Exits with COMMAND's exit code."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        metavar="SECONDS",
        help=f"Seconds to wait for the lock (default {DEFAULT_TIMEOUT:g}).",
    )
    parser.add_argument(
        "argv",
        nargs=argparse.REMAINDER,
        metavar="-- COMMAND [ARG ...]",
        help="The command to run under the lock.",
    )
    parser.set_defaults(func=run)


def _command(args) -> list[str]:
    argv = list(args.argv)
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        raise LexiconError("invalid_args", "lexicon lock needs a command after --")
    if args.timeout < 0:
        raise LexiconError("invalid_args", "--timeout must be zero or more seconds")
    return argv


def run_locked(vault, argv: list[str], timeout: float = DEFAULT_TIMEOUT) -> int:
    """Run ``argv`` under the vault write lock and return its exit code."""
    with vault_lock(vault, timeout=timeout):
        try:
            child = subprocess.Popen(argv)
        except OSError as exc:
            raise LexiconError(
                "command_not_found", f"could not start {argv[0]!r}: {exc.strerror or exc}"
            ) from exc
        previous = {}

        def forward(signum, _frame):
            if child.poll() is None:
                child.send_signal(signum)

        try:
            for signum in _FORWARDED:
                previous[signum] = signal.signal(signum, forward)
            for signum in _IGNORED:
                previous[signum] = signal.signal(signum, signal.SIG_IGN)
        except ValueError:
            pass  # not the main thread: no forwarding, still wait below
        try:
            code = child.wait()
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
    return 128 - code if code < 0 else code


def run(args) -> tuple[dict, int]:
    argv = _command(args)
    vault = resolve_root(explicit=args.root)
    code = run_locked(vault, argv, timeout=args.timeout)
    return {"ok": code == 0, "exit_code": code}, code


def render(result: dict) -> str:
    # The command owns stdout; nothing is added after it.
    return ""
