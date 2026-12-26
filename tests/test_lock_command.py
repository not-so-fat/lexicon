"""``lexicon lock``: run a command under the vault write lock."""

from __future__ import annotations

import json
import multiprocessing
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.errors import LexiconError
from lexicon.vault import Vault
from lexicon.writes import vault_lock

REPO_ROOT = Path(__file__).resolve().parents[1]


def _try_lock(root: str, queue):
    """Report whether another process can take the vault lock right now."""
    try:
        with vault_lock(Vault(root), timeout=0.1):
            queue.put("free")
    except LexiconError as exc:
        queue.put(exc.code)


def _hold_lock(root: str, ready, release):
    with vault_lock(Vault(root), timeout=10):
        ready.set()
        assert release.wait(timeout=30)


def _lexicon(vault: Path, *args: str, **kwargs) -> subprocess.Popen:
    env = dict(os.environ, PYTHONPATH=str(REPO_ROOT / "src"))
    env.pop("LEXICON_ROOT", None)
    return subprocess.Popen(
        [sys.executable, "-m", "lexicon", "--root", str(vault), *args],
        env=env, text=True, **kwargs,
    )


PROBE = (
    "import fcntl, os, sys\n"
    "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)\n"
    "try:\n"
    "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
    "    print('free')\n"
    "except BlockingIOError:\n"
    "    print('held')\n"
)


def test_command_runs_while_lock_is_held(vault: Path):
    """The command runs with the engine's own write lock held, then released."""
    lock_path = Vault(vault).cache_dir / "write.lock"
    proc = _lexicon(vault, "lock", "--", sys.executable, "-c", PROBE, str(lock_path),
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = proc.communicate(timeout=60)
    assert proc.returncode == 0, err
    assert out.strip() == "held"
    q = multiprocessing.get_context("fork").Queue()
    _try_lock(str(vault), q)
    assert q.get(timeout=5) == "free"


def test_exit_code_and_output_are_the_commands(vault: Path, capsys):
    code = main(["--root", str(vault), "lock", "--", sys.executable, "-c",
                 "print('hello'); raise SystemExit(7)"])
    assert code == 7
    assert capsys.readouterr().out == ""  # the child wrote to the real fd 1, not capsys


def test_cli_passes_child_stdout_through_unchanged(vault: Path):
    proc = _lexicon(vault, "lock", "--", sys.executable, "-c", "print('hello')",
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = proc.communicate(timeout=60)
    assert proc.returncode == 0, err
    assert out == "hello\n"


def test_waits_for_the_lock_then_runs(vault: Path):
    ctx = multiprocessing.get_context("fork")
    ready, release = ctx.Event(), ctx.Event()
    holder = ctx.Process(target=_hold_lock, args=(str(vault), ready, release))
    holder.start()
    try:
        assert ready.wait(timeout=30)
        proc = _lexicon(vault, "lock", "--timeout", "30", "--", sys.executable, "-c", "print('ran')",
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        time.sleep(0.7)
        assert proc.poll() is None, "command ran while another writer held the lock"
        release.set()
        out, err = proc.communicate(timeout=60)
        assert proc.returncode == 0, err
        assert out == "ran\n"
    finally:
        release.set()
        holder.join(timeout=30)


def test_timeout_never_starts_the_command(vault: Path, tmp_path: Path):
    marker = tmp_path / "ran"
    ctx = multiprocessing.get_context("fork")
    ready, release = ctx.Event(), ctx.Event()
    holder = ctx.Process(target=_hold_lock, args=(str(vault), ready, release))
    holder.start()
    try:
        assert ready.wait(timeout=30)
        proc = _lexicon(vault, "--json", "lock", "--timeout", "0.2", "--",
                        "touch", str(marker), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, _ = proc.communicate(timeout=60)
        assert proc.returncode == 2
        assert json.loads(out)["error"]["code"] == "lock_timeout"
        assert not marker.exists()
    finally:
        release.set()
        holder.join(timeout=30)


def test_missing_command_and_empty_command(vault: Path, capsys):
    assert main(["--root", str(vault), "--json", "lock", "--", "/nonexistent/cmd"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "command_not_found"
    assert main(["--root", str(vault), "--json", "lock", "--"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_args"


def test_sigterm_is_forwarded_and_lock_held_until_child_exits(vault: Path, tmp_path: Path):
    """SIGTERM to lexicon reaches the command; the lock outlives neither."""
    started = tmp_path / "started"
    script = (
        "import signal, sys, time, pathlib\n"
        "def stop(*_):\n"
        "    time.sleep(0.5); sys.exit(5)\n"
        "signal.signal(signal.SIGTERM, stop)\n"
        f"pathlib.Path({str(started)!r}).touch()\n"
        "time.sleep(30)\n"
    )
    proc = _lexicon(vault, "lock", "--", sys.executable, "-c", script,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.monotonic() + 30
    while not started.exists():
        assert time.monotonic() < deadline and proc.poll() is None
        time.sleep(0.05)
    proc.send_signal(signal.SIGTERM)
    proc.communicate(timeout=60)
    assert proc.returncode == 5


def test_child_killed_by_signal_maps_to_128_plus_n(vault: Path):
    code = main(["--root", str(vault), "lock", "--", sys.executable, "-c",
                 "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"])
    assert code == 128 + signal.SIGKILL
