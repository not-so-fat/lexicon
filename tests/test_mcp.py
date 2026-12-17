"""MCP stdio server: protocol conformance and CLI/MCP parity.

Drives ``lexicon mcp`` as a subprocess over newline-delimited JSON-RPC.
Parity tests run each tool and the equivalent
``python3 -m lexicon --json ...`` and compare result dicts after removing
volatile keys. Generic fixture data only; no person is ever named.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lexicon import __version__
from lexicon.vault import Vault

REPO_ROOT = Path(__file__).resolve().parent.parent
FAKE_QMD = Path(__file__).parent / "fixtures" / "fake_qmd.py"
CAPTURE_FIXTURES = Path(__file__).parent / "fixtures" / "capture"

EXPECTED_TOOLS = (
    "lexicon_search",
    "lexicon_read",
    "lexicon_capture",
    "lexicon_lint",
    "lexicon_sync",
    "lexicon_index",
    "lexicon_triage_queue",
    "lexicon_triage_submit",
    "lexicon_triage_withdraw",
    "lexicon_triage_pending",
    "lexicon_template_list",
    "lexicon_template_get",
    "lexicon_guide",
)

EXPECTED_PROMPTS = (
    "process_meeting",
    "triage_area",
    "weekly_review",
)

VOLATILE_KEYS = frozenset({
    "indexed_at", "duration_ms", "captured",
    "created_at", "updated_at", "commit",
})

VAULT_ID = "mcp-parity-vault"


@pytest.fixture
def mcp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Isolated HOME/cache, hermetic git identity, and the fake QMD."""
    home = tmp_path / "home"
    home.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    os.chmod(FAKE_QMD, 0o755)
    canned = tmp_path / "qmd-canned.json"
    canned.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Lexicon Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "lexicon-test@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Lexicon Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "lexicon-test@example.com")
    monkeypatch.setenv("LEXICON_QMD_BIN", str(FAKE_QMD))
    monkeypatch.setenv("FAKE_QMD_CANNED", str(canned))
    monkeypatch.setenv("FAKE_QMD_LOG", str(tmp_path / "qmd-log.jsonl"))
    monkeypatch.delenv("FAKE_QMD_FAIL", raising=False)
    return {"tmp": tmp_path, "cache": cache, "canned": canned}


def _env() -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    return env


def _init_vault(path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "lexicon", "init", str(path),
         "--vault-id", VAULT_ID],
        capture_output=True, text=True, env=_env(),
    )
    assert proc.returncode == 0, proc.stderr


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _git(*args: str, cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, env=_env())
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc.stdout.strip()


def run_cli(root: Path, *argv: str) -> tuple[dict, int]:
    """Run ``lexicon --root <root> --json ...`` and parse its stdout."""
    proc = subprocess.run(
        [sys.executable, "-m", "lexicon", "--root", str(root), "--json",
         *argv],
        capture_output=True, text=True, env=_env(),
    )
    assert proc.stdout.strip(), (
        f"no JSON stdout (rc={proc.returncode}): {proc.stderr}")
    return json.loads(proc.stdout), proc.returncode


class McpClient:
    """A minimal MCP client speaking NDJSON JSON-RPC to a live server."""

    def __init__(self, root: Path, cwd: Path | None = None) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "lexicon", "--root", str(root), "mcp"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, bufsize=1, env=_env(),
            cwd=str(cwd) if cwd is not None else None,
        )
        self._next_id = 0

    def request(self, method: str, params: dict | None = None) -> dict:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self._next_id += 1
        message: dict = {"jsonrpc": "2.0", "id": self._next_id,
                         "method": method}
        if params is not None:
            message["params"] = params
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        assert line, "server closed stdout unexpectedly"
        return json.loads(line)

    def notify(self, method: str, params: dict | None = None) -> None:
        assert self.proc.stdin is not None
        message: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def initialize(self, protocol_version: str = "2025-06-18") -> dict:
        response = self.request("initialize", {
            "protocolVersion": protocol_version,
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0"},
        })
        assert "result" in response, response
        self.notify("notifications/initialized")
        return response["result"]

    def call(self, name: str, arguments: dict | None = None) -> dict:
        response = self.request(
            "tools/call", {"name": name, "arguments": arguments or {}})
        assert "result" in response, response
        return response["result"]

    def close(self) -> str:
        """Close stdin, wait for exit, and return the server's stderr."""
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        code = self.proc.wait(timeout=30)
        err = self.proc.stderr.read() if self.proc.stderr else ""
        assert code == 0, f"server exited {code}: {err}"
        return err


def _strip(value):
    if isinstance(value, dict):
        return {key: _strip(item) for key, item in value.items()
                if key not in VOLATILE_KEYS}
    if isinstance(value, list):
        return [_strip(item) for item in value]
    return value


def _assert_parity(cli_result: dict, mcp_result: dict) -> None:
    """The MCP envelope must carry the same result dict as CLI ``--json``."""
    assert mcp_result["isError"] == (not cli_result.get("ok", False))
    assert mcp_result["content"][0]["type"] == "text"
    assert json.loads(mcp_result["content"][0]["text"]) == \
        mcp_result["structuredContent"]
    assert _strip(mcp_result["structuredContent"]) == _strip(cli_result)


# ------------------------------------------------------------- protocol ---


def test_initialize_then_tools_list_returns_exactly_thirteen(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        hello = client.initialize()
        assert hello["protocolVersion"] == "2025-06-18"
        assert hello["serverInfo"] == {"name": "lexicon",
                                       "version": __version__}
        assert "tools" in hello["capabilities"]
        assert "prompts" in hello["capabilities"]
        listed = client.request("tools/list")
        tools = listed["result"]["tools"]
        assert [tool["name"] for tool in tools] == list(EXPECTED_TOOLS)
        assert not any("approve" in tool["name"] or "reject" in tool["name"]
                       for tool in tools)
        for tool in tools:
            assert {"name", "description", "inputSchema"} <= set(tool)
    finally:
        client.close()


def test_initialize_negotiates_protocol_version(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        for asked, expected in (
            ("2025-06-18", "2025-06-18"),
            ("2025-03-26", "2025-03-26"),
            ("2024-11-05", "2024-11-05"),
            ("1999-01-01", "2025-06-18"),  # unknown defaults to latest
        ):
            response = client.request("initialize", {"protocolVersion": asked})
            assert response["result"]["protocolVersion"] == expected, asked
        bare = client.request("initialize")
        assert bare["result"]["protocolVersion"] == "2025-06-18"
    finally:
        client.close()


def test_notifications_ping_unknown_method_and_parse_error(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        ping = client.request("ping")
        assert ping["result"] == {}
        unknown = client.request("resources/list")
        assert unknown["error"]["code"] == -32601
        assert client.proc.stdin is not None
        assert client.proc.stdout is not None
        client.proc.stdin.write("this is not json\n")
        client.proc.stdin.flush()
        raw = client.proc.stdout.readline()
        assert json.loads(raw)["error"]["code"] == -32700
        again = client.request("ping")  # the server survives bad input
        assert again["result"] == {}
    finally:
        client.close()


def test_unknown_tool_returns_error_and_never_approves(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        for name in ("lexicon_approve", "lexicon_triage_approve",
                     "lexicon_reject", "no_such_tool"):
            response = client.request(
                "tools/call", {"name": name, "arguments": {}})
            assert "error" in response, name
            assert response["error"]["code"] == -32602, name
    finally:
        client.close()


def test_read_path_escape_is_error(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        result = client.call("lexicon_read", {"path": "../etc/passwd"})
        assert result["isError"] is True
        assert result["structuredContent"] == {
            "ok": False,
            "error": {
                "code": "path_outside_vault",
                "message": "path escapes the vault: ../etc/passwd",
            },
        }
    finally:
        client.close()


def test_server_with_root_a_never_touches_vault_b(mcp_env: dict):
    tmp = mcp_env["tmp"]
    vault_a = tmp / "a"
    vault_b = tmp / "b"
    _init_vault(vault_a)
    _init_vault(vault_b)
    _write(vault_b, "Evidence/acme/only-in-b.md", "# B-only\n")
    before = {path.relative_to(vault_b) for path in vault_b.rglob("*")
              if path.is_file()}
    client = McpClient(vault_a, cwd=vault_b)
    try:
        client.initialize()
        missing = client.call(
            "lexicon_read", {"path": "Evidence/acme/only-in-b.md"})
        assert missing["isError"] is True
        assert missing["structuredContent"]["error"]["code"] == "not_found"
        chat = (CAPTURE_FIXTURES / "claude.jsonl").read_text(encoding="utf-8")
        captured = client.call("lexicon_capture", {
            "kind": "chat", "origin": "claude-code", "input": chat})
        assert captured["isError"] is False
        assert (vault_a / captured["structuredContent"]["path"]).is_file()
    finally:
        client.close()
    after = {path.relative_to(vault_b) for path in vault_b.rglob("*")
             if path.is_file()}
    assert after == before


def test_mcp_without_vault_exits_2_on_stderr(mcp_env: dict):
    empty = mcp_env["tmp"] / "empty"
    empty.mkdir()
    proc = subprocess.run(
        [sys.executable, "-m", "lexicon", "mcp"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True,
        env=_env(), cwd=str(empty),
    )
    assert proc.returncode == 2
    assert "root_not_found" in proc.stderr
    assert proc.stdout == ""


# --------------------------------------------------------------- parity ---


def _hit(collection: str, rest: str, **kwargs) -> dict:
    hit = {
        "docid": f"{collection}/{rest}",
        "score": 1.0,
        "file": f"qmd://{collection}/{rest}",
        "line": 1,
        "title": rest,
        "snippet": f"match in {rest}",
    }
    hit.update(kwargs)
    return hit


def _seed_search(root: Path) -> None:
    _write(root, "Synthesis/acme.md",
           "---\nsynthesized: 2026-01-10\n---\n# Acme\n\n"
           "The widget program tracks neighborhood tool libraries.\n")
    _write(root, "Evidence/acme/log.md",
           "# Log\n\n- 2026-02-01 — widget pilot opened — Source: [[chat1]]\n")
    _write(root, "Sources/Chats/manual/note.md",
           "---\ncreated: 2026-03-01\n---\n# Chat\n\n"
           "Discussing the widget rollout timeline.\n")


def test_parity_search(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    _seed_search(root)
    mcp_env["canned"].write_text(json.dumps({
        "synthesis": [_hit("synthesis", "acme.md", score=3.0)],
        "evidence": [_hit("evidence", "acme/log.md", score=2.0)],
        "sources": [_hit("sources", "Chats/manual/note.md", score=1.0)],
    }), encoding="utf-8")
    built, code = run_cli(root, "index")
    assert code == 0 and built["ok"] is True
    client = McpClient(root)
    try:
        client.initialize()
        cli_result, code = run_cli(root, "search", "widget")
        assert code == 0
        _assert_parity(cli_result,
                       client.call("lexicon_search", {"query": "widget"}))
        cli_scoped, code = run_cli(
            root, "search", "widget", "--scope", "evidence", "--limit", "5")
        assert code == 0
        _assert_parity(cli_scoped, client.call("lexicon_search", {
            "query": "widget", "scope": "evidence", "limit": 5}))
    finally:
        client.close()


def test_parity_read(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    _write(root, "Synthesis/acme.md",
           "---\narea: acme\nsynthesized: 2026-01-10\n---\n# Acme\n\n"
           "Current read, backed by [[log]].\n\n## Risks\n\nTwo risks.\n")
    client = McpClient(root)
    try:
        client.initialize()
        cli_result, code = run_cli(
            root, "read", "Synthesis/acme.md", "--heading", "Risks")
        assert code == 0
        _assert_parity(cli_result, client.call("lexicon_read", {
            "path": "Synthesis/acme.md", "heading": "Risks"}))
    finally:
        client.close()


def test_parity_capture(mcp_env: dict):
    tmp = mcp_env["tmp"]
    root = tmp / "v"
    chat = (CAPTURE_FIXTURES / "claude.jsonl").read_text(encoding="utf-8")
    input_file = tmp / "chat.jsonl"
    input_file.write_text(chat, encoding="utf-8")
    _init_vault(root)
    cli_result, code = run_cli(
        root, "capture", "--kind", "chat", "--origin", "claude-code",
        "--input", str(input_file), "--area", "acme", "--title", "Parity chat")
    assert code == 0 and cli_result["created"] is True
    # Rebuild the identical vault: capture mutates, so the MCP run starts
    # from the same state at the same path.
    shutil.rmtree(root)
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        _assert_parity(cli_result, client.call("lexicon_capture", {
            "kind": "chat", "origin": "claude-code", "input": chat,
            "area": "acme", "title": "Parity chat"}))
    finally:
        client.close()


def test_parity_lint(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    _write(root, "Evidence/acme/log.md",
           "# Log\n\n- 2026-02-01 — widget pilot opened\n")
    client = McpClient(root)
    try:
        client.initialize()
        cli_result, _code = run_cli(root, "lint")
        _assert_parity(cli_result, client.call("lexicon_lint", {}))
        cli_scoped, _code = run_cli(
            root, "lint", "Evidence/acme/log.md", "--area", "acme")
        _assert_parity(cli_scoped, client.call("lexicon_lint", {
            "paths": ["Evidence/acme/log.md"], "area": "acme"}))
    finally:
        client.close()


def test_parity_sync(mcp_env: dict):
    tmp = mcp_env["tmp"]
    bare = tmp / "remote.git"
    _git("init", "--bare", "-b", "main", str(bare), cwd=tmp)
    root = tmp / "v"
    _git("clone", str(bare), str(root), cwd=tmp)
    _init_vault(root)
    first, code = run_cli(root, "sync")
    assert code == 0 and first["status"] == "no_upstream"
    _git("push", "-u", "origin", "main", cwd=root)
    cli_result, code = run_cli(root, "sync")
    assert code == 0 and cli_result["status"] == "up_to_date"
    client = McpClient(root)
    try:
        client.initialize()
        _assert_parity(cli_result, client.call("lexicon_sync", {}))
    finally:
        client.close()


def test_parity_index(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    _seed_search(root)
    client = McpClient(root)
    try:
        client.initialize()
        cli_built, code = run_cli(root, "index")
        assert code == 0
        _assert_parity(cli_built, client.call("lexicon_index", {}))
        cli_status, code = run_cli(root, "index", "--status")
        assert code == 0
        _assert_parity(cli_status,
                       client.call("lexicon_index", {"status": True}))
    finally:
        client.close()


CHAT_PATH = "Sources/Chats/manual/chat1.md"
CHAT = (
    "---\narea: acme\ncreated: 2026-11-01\ntitle: Kickoff chat\n---\n"
    "\n# Kickoff chat\n\nuser: let's pilot the widget.\n"
)
EVIDENCE_PATH = "Evidence/acme/log.md"
EVIDENCE_LOG = (
    "# Evidence (append-only)\n"
    "- 2026-11-10 — kickoff held — Source: [[chat1]]\n"
)
SYNTHESIS_PATH = "Synthesis/acme.md"
SYNTHESIS_ACME = (
    "---\narea: acme\nsynthesized: 2026-11-20\n---\n"
    "# Acme\n\nCurrent read, backed by [[log]].\n"
)
SYNTHESIS_NEW = (
    "---\narea: acme\nsynthesized: 2026-11-30\n---\n"
    "# Acme\n\nNew read after the pilot decision, backed by [[log]].\n"
)
BULLET = "- 2026-11-28 — decided to pilot — Source: [[chat1]]"


def _seed_triage(root: Path) -> None:
    _write(root, CHAT_PATH, CHAT)
    _write(root, EVIDENCE_PATH, EVIDENCE_LOG)
    _write(root, SYNTHESIS_PATH, SYNTHESIS_ACME)


def _submit_plan(root: Path) -> dict:
    vault = Vault(root)
    return {
        "plan_id": "plan-1",
        "area": "acme",
        "kind": "triage",
        "sources": [{"path": CHAT_PATH, "revision": vault.revision(CHAT_PATH)}],
        "operations": [
            {
                "id": "op-ev-1",
                "type": "new_evidence",
                "summary": "note the pilot decision",
                "sources": [CHAT_PATH],
                "target": EVIDENCE_PATH,
                "expected_revision": vault.revision(EVIDENCE_PATH),
                "append": [BULLET],
            },
            {
                "id": "op-syn-1",
                "type": "synthesis_edit",
                "summary": "rewrite the acme synthesis",
                "sources": [CHAT_PATH],
                "target": SYNTHESIS_PATH,
                "expected_revision": vault.revision(SYNTHESIS_PATH),
                "content": SYNTHESIS_NEW,
            },
        ],
        "unresolved": [],
    }


def test_parity_triage_queue(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    _seed_triage(root)
    _write(root, "Sources/Ideas/acme/hunch.md",
           "---\narea: acme\ncreated: 2026-11-28\ntitle: Pilot hunch\n---\n"
           "\n# Pilot hunch\n\nThe pilot may expand.\n")
    client = McpClient(root)
    try:
        client.initialize()
        cli_result, code = run_cli(root, "triage", "queue", "--area", "acme")
        assert code == 0 and cli_result["queue"]
        _assert_parity(cli_result,
                       client.call("lexicon_triage_queue", {"area": "acme"}))
    finally:
        client.close()


def test_parity_triage_submit(mcp_env: dict):
    tmp = mcp_env["tmp"]
    root = tmp / "v"
    _init_vault(root)
    _seed_triage(root)
    plan = _submit_plan(root)
    plan_file = tmp / "plan.json"
    plan_file.write_text(json.dumps(plan), encoding="utf-8")
    cli_result, code = run_cli(root, "triage", "submit", str(plan_file))
    assert code == 0 and cli_result["ok"] is True
    # Rebuild the identical vault: submit mutates, so the MCP run starts
    # from the same state (file revisions are content hashes, hence equal).
    shutil.rmtree(root)
    _init_vault(root)
    _seed_triage(root)
    client = McpClient(root)
    try:
        client.initialize()
        _assert_parity(cli_result,
                       client.call("lexicon_triage_submit", {"plan": plan}))
    finally:
        client.close()


def test_parity_triage_pending(mcp_env: dict):
    tmp = mcp_env["tmp"]
    root = tmp / "v"
    _init_vault(root)
    _seed_triage(root)
    plan_file = tmp / "plan.json"
    plan_file.write_text(json.dumps(_submit_plan(root)), encoding="utf-8")
    submitted, code = run_cli(root, "triage", "submit", str(plan_file))
    assert code == 0 and submitted["pending"]
    client = McpClient(root)
    try:
        client.initialize()
        cli_result, code = run_cli(root, "triage", "pending")
        assert code == 0 and cli_result["items"]
        _assert_parity(cli_result, client.call("lexicon_triage_pending", {}))
        cli_all, code = run_cli(root, "triage", "pending", "--all")
        assert code == 0
        _assert_parity(cli_all,
                       client.call("lexicon_triage_pending", {"all": True}))
    finally:
        client.close()


def test_parity_template_list(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        cli_result, code = run_cli(root, "template", "--list")
        assert code == 0
        assert [entry["kind"] for entry in cli_result["templates"]] == [
            "clipping", "decision", "idea", "lens", "meeting",
            "resources", "synthesis",
        ]
        _assert_parity(cli_result, client.call("lexicon_template_list", {}))
    finally:
        client.close()


def test_parity_template_get(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        for kind in ("clipping", "decision", "idea", "lens", "meeting",
                     "resources", "synthesis"):
            cli_result, code = run_cli(root, "template", kind)
            assert code == 0
            _assert_parity(cli_result, client.call(
                "lexicon_template_get", {"kind": kind}))
    finally:
        client.close()


def test_template_get_unknown_kind_is_error(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        result = client.call("lexicon_template_get", {"kind": "nope"})
        assert result["isError"] is True
        error = result["structuredContent"]["error"]
        assert error["code"] == "unknown_template"
        for kind in ("clipping", "decision", "idea", "lens", "meeting",
                     "resources", "synthesis"):
            assert kind in error["message"]
        missing = client.call("lexicon_template_get", {})
        assert missing["isError"] is True
        assert missing["structuredContent"]["error"]["code"] == \
            "invalid_params"
    finally:
        client.close()


def _transcript_record(stable_id: str, timestamp: str, account=None) -> str:
    record = {
        "kind": "transcript",
        "origin": "fireflies",
        "stable_id": stable_id,
        "title": stable_id,
        "timestamp": timestamp,
        "body": f"# {stable_id}\n\nSynthetic.\n",
    }
    if account is not None:
        record["account"] = account
    return json.dumps(record)


def test_capture_account_via_mcp(mcp_env: dict):
    from datetime import datetime

    from lexicon.capture.meeting_archive import PACIFIC

    now = datetime.now(PACIFIC)
    date = now.date().isoformat()
    timestamp = now.isoformat()
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()

        listed = client.request("tools/list")
        capture_tool = next(
            tool for tool in listed["result"]["tools"]
            if tool["name"] == "lexicon_capture"
        )
        assert "account" in capture_tool["inputSchema"]["properties"]

        # MCP account alone.
        alone = client.call("lexicon_capture", {
            "kind": "transcript", "origin": "fireflies",
            "input": _transcript_record("mcp-acct-001", timestamp),
            "account": "kite",
        })
        assert alone["isError"] is False
        assert alone["structuredContent"]["path"] == (
            "Sources/Transcripts/Fireflies/kite/"
            f"{date}_mcp-acct-001_mcp-acct-001.md"
        )

        # Record account alone.
        rec = client.call("lexicon_capture", {
            "kind": "transcript", "origin": "fireflies",
            "input": _transcript_record("mcp-acct-002", timestamp, account="recacct"),
        })
        assert rec["isError"] is False
        assert rec["structuredContent"]["path"] == (
            f"Sources/Transcripts/Fireflies/recacct/{date}_mcp-acct-002_mcp-acct-002.md"
        )

        # MCP account wins over the record field.
        both = client.call("lexicon_capture", {
            "kind": "transcript", "origin": "fireflies",
            "input": _transcript_record("mcp-acct-003", timestamp, account="recacct"),
            "account": "mcpacct",
        })
        assert both["isError"] is False
        assert both["structuredContent"]["path"] == (
            f"Sources/Transcripts/Fireflies/mcpacct/{date}_mcp-acct-003_mcp-acct-003.md"
        )

        # Invalid slug rejected.
        bad = client.call("lexicon_capture", {
            "kind": "transcript", "origin": "fireflies",
            "input": _transcript_record("mcp-acct-004", timestamp),
            "account": "../x",
        })
        assert bad["isError"] is True
        assert bad["structuredContent"]["error"]["code"] == "invalid_params"

        # Account with chat rejected.
        chat = (CAPTURE_FIXTURES / "claude.jsonl").read_text(encoding="utf-8")
        chat_bad = client.call("lexicon_capture", {
            "kind": "chat", "origin": "claude-code", "input": chat,
            "account": "kite",
        })
        assert chat_bad["isError"] is True
        assert chat_bad["structuredContent"]["error"]["code"] == "invalid_params"
    finally:
        client.close()


# -------------------------------------------- meeting/idea/clipping (NOT-730) ---


_SIMPLE_CASES = (
    ("meeting", "Sources/Meetings/acme", {}),
    ("idea", "Sources/Ideas/acme", {}),
    ("clipping", "Sources/Clippings", {
        "source": "Example", "url": "https://example.com/x"}),
)


def _write_registry(root: Path, areas: list[str]) -> None:
    _write(root, "Metadata/area_registry.md",
           "# Area registry\n\n" + "".join(f"- {area}\n" for area in areas))


def test_capture_schema_lists_simple_kinds_and_params(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        listed = client.request("tools/list")
        capture_tool = next(
            tool for tool in listed["result"]["tools"]
            if tool["name"] == "lexicon_capture"
        )
        schema = capture_tool["inputSchema"]
        assert schema["required"] == ["kind", "input"]
        assert schema["properties"]["kind"]["enum"] == [
            "chat", "transcript", "meeting", "idea", "clipping"]
        for param in ("source", "url", "date"):
            assert param in schema["properties"], param
    finally:
        client.close()


def test_capture_simple_kinds_create_dedupe_and_branch(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    _write_registry(root, ["acme"])
    client = McpClient(root)
    try:
        client.initialize()
        for kind, area_dir, extra in _SIMPLE_CASES:
            base = {
                "kind": kind, "input": f"{kind} notes via MCP.\n",
                "title": f"{kind} MCP note", "area": "acme", **extra,
            }
            first = client.call("lexicon_capture", dict(base))
            assert first["isError"] is False, kind
            created = first["structuredContent"]
            assert created["created"] is True
            assert created["path"].startswith(area_dir + "/"), kind
            assert created["origin"] is None  # origin is optional
            assert (root / created["path"]).is_file()
            before = (root / created["path"]).read_bytes()

            # The note reads back with its title and body.
            read_back = client.call(
                "lexicon_read", {"path": created["path"]})
            assert read_back["isError"] is False
            content = read_back["structuredContent"]["content"]
            assert f"{kind} MCP note" in content
            assert f"{kind} notes via MCP." in content

            # Repeat dedupes without touching the file.
            again = client.call("lexicon_capture", dict(base))
            assert again["isError"] is False
            assert again["structuredContent"]["path"] == created["path"]
            assert again["structuredContent"]["created"] is False
            assert (root / created["path"]).read_bytes() == before

            # Changed content under the same title branches, never clobbers.
            changed = dict(base, input=f"{kind} second version.\n")
            branched = client.call("lexicon_capture", changed)
            assert branched["isError"] is False
            assert branched["structuredContent"]["created"] is True
            assert branched["structuredContent"]["path"] != created["path"]
            assert (root / created["path"]).read_bytes() == before
    finally:
        client.close()


def test_capture_simple_invalid_and_unsafe_area_via_mcp(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    _write_registry(root, ["acme"])
    before = {path.relative_to(root) for path in root.rglob("*")
              if path.is_file()}
    client = McpClient(root)
    try:
        client.initialize()
        unknown = client.call("lexicon_capture", {
            "kind": "idea", "input": "Body.\n",
            "title": "T", "area": "unregistered",
        })
        assert unknown["isError"] is True
        assert unknown["structuredContent"]["error"]["code"] == "unknown_area"
        for unsafe in ("../x", "a/b", ""):
            bad = client.call("lexicon_capture", {
                "kind": "meeting", "input": "Body.\n",
                "title": "T", "area": unsafe,
            })
            assert bad["isError"] is True, unsafe
            assert bad["structuredContent"]["error"]["code"] == \
                "invalid_params", unsafe
    finally:
        client.close()
    after = {path.relative_to(root) for path in root.rglob("*")
             if path.is_file()}
    assert after == before


def test_capture_simple_pristine_registry_rejects_commented_example(
    mcp_env: dict,
):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    reg = root / "Metadata" / "area_registry.md"
    assert "- acme" in reg.read_text(encoding="utf-8")  # packaged example
    before = {path.relative_to(root) for path in root.rglob("*")
              if path.is_file()}
    client = McpClient(root)
    try:
        client.initialize()
        for kind, _area_dir, extra in _SIMPLE_CASES:
            failed = client.call("lexicon_capture", {
                "kind": kind, "input": "Body.\n",
                "title": f"Pristine {kind}", "area": "acme", **extra,
            })
            assert failed["isError"] is True, kind
            assert failed["structuredContent"]["error"]["code"] == \
                "unknown_area", kind
        assert {path.relative_to(root) for path in root.rglob("*")
               if path.is_file()} == before
        _write_registry(root, ["acme"])
        for kind, area_dir, extra in _SIMPLE_CASES:
            ok = client.call("lexicon_capture", {
                "kind": kind, "input": "Body.\n",
                "title": f"Pristine {kind}", "area": "acme", **extra,
            })
            assert ok["isError"] is False, kind
            assert ok["structuredContent"]["created"] is True
            assert ok["structuredContent"]["path"].startswith(
                area_dir + "/"), kind
    finally:
        client.close()


def test_capture_redact_accepts_string_or_list(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    _write_registry(root, ["acme"])
    client = McpClient(root)
    try:
        client.initialize()
        listed = client.request("tools/list")
        capture_tool = next(
            tool for tool in listed["result"]["tools"]
            if tool["name"] == "lexicon_capture"
        )
        redact_schema = capture_tool["inputSchema"]["properties"]["redact"]
        assert {"string", "array"} == {
            option["type"] for option in redact_schema["anyOf"]}
        for redact in ("s3cr3t", ["s3cr3t"]):
            result = client.call("lexicon_capture", {
                "kind": "idea", "input": "The s3cr3t launch plan.\n",
                "title": "Redacted Idea", "area": "acme", "redact": redact,
            })
            assert result["isError"] is False, redact
            text = (root / result["structuredContent"]["path"]).read_text(
                encoding="utf-8")
            assert "s3cr3t" not in text
    finally:
        client.close()


def test_capture_simple_origin_optional_chat_still_requires_it(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    _write_registry(root, ["acme"])
    client = McpClient(root)
    try:
        client.initialize()
        chat = (CAPTURE_FIXTURES / "claude.jsonl").read_text(encoding="utf-8")
        missing = client.call("lexicon_capture", {
            "kind": "chat", "input": chat})
        assert missing["isError"] is True
        assert missing["structuredContent"]["error"]["code"] == "invalid_params"
        ok = client.call("lexicon_capture", {
            "kind": "idea", "input": "Body.\n",
            "title": "No Origin", "area": "acme"})
        assert ok["isError"] is False
        assert ok["structuredContent"]["origin"] is None
    finally:
        client.close()


def test_parity_capture_simple_kinds(mcp_env: dict):
    tmp = mcp_env["tmp"]
    for kind, area_dir, extra in _SIMPLE_CASES:
        root = tmp / f"v-{kind}"
        _init_vault(root)
        _write_registry(root, ["acme"])
        input_file = tmp / f"{kind}.md"
        input_file.write_text(f"Parity {kind} body.\n", encoding="utf-8")
        cli_args = ["capture", "--kind", kind, "--input", str(input_file),
                    "--title", f"Parity {kind}", "--area", "acme"]
        for flag, value in (("--source", extra.get("source")),
                            ("--url", extra.get("url"))):
            if value is not None:
                cli_args += [flag, value]
        cli_result, code = run_cli(root, *cli_args)
        assert code == 0 and cli_result["created"] is True
        assert cli_result["path"].startswith(area_dir + "/")
        # Rebuild the identical vault: capture mutates, so the MCP run
        # starts from the same state at the same path.
        shutil.rmtree(root)
        _init_vault(root)
        _write_registry(root, ["acme"])
        client = McpClient(root)
        try:
            client.initialize()
            _assert_parity(cli_result, client.call("lexicon_capture", {
                "kind": kind, "input": f"Parity {kind} body.\n",
                "title": f"Parity {kind}", "area": "acme", **extra}))
        finally:
            client.close()


def test_capture_simple_kinds_lint_clean_via_mcp(mcp_env: dict):
    """Each new kind captures through MCP and lints clean."""
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    _write_registry(root, ["acme"])
    client = McpClient(root)
    try:
        client.initialize()
        for kind, _area_dir, extra in _SIMPLE_CASES:
            if kind == "meeting":
                content = (
                    "# Context\nPilot kickoff.\n\n"
                    "# Decisions\n- Start Monday\n"
                )
            else:
                content = f"{kind} MCP lint body.\n"
            captured = client.call("lexicon_capture", {
                "kind": kind, "input": content,
                "title": f"{kind} lint note", "area": "acme", **extra})
            assert captured["isError"] is False, kind
            path = captured["structuredContent"]["path"]
            linted = client.call("lexicon_lint", {"paths": [path]})
            assert linted["isError"] is False, kind
            payload = linted["structuredContent"]
            assert payload["ok"] is True, payload
            assert payload["errors"] == []
            assert payload["checked"] == 1
    finally:
        client.close()


def test_capture_meeting_merges_sections_via_mcp(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    _write_registry(root, ["acme"])
    client = McpClient(root)
    try:
        client.initialize()
        captured = client.call("lexicon_capture", {
            "kind": "meeting",
            "input": (
                "# Context\nPilot kickoff.\n\n"
                "## Summary\nAgreed Monday.\n\n"
                "# Decisions\n- Start Monday\n\n"
                "# Action Items\n- Alice ships notes\n"
            ),
            "title": "MCP Structured",
            "area": "acme",
        })
        assert captured["isError"] is False
        path = captured["structuredContent"]["path"]
        read_back = client.call("lexicon_read", {"path": path})
        assert read_back["isError"] is False
        body = read_back["structuredContent"]["content"].split("---", 2)[2]
        lines = [line.strip() for line in body.splitlines()]
        for heading in (
            "# Context",
            "# Atmosphere",
            "# Summary (factual)",
            "# Decisions",
            "# Action Items",
            "# Unresolved Points",
            "# Signals (neutral)",
            "# Transcript Link",
            "# AI Evaluation (for the user)",
            "# Distilled",
        ):
            assert lines.count(heading) == 1, heading
        for placeholder in (
            "Brief notes on tone",
            "What the user did well",
            "What they could improve",
            "One concrete experiment",
            "- Goal:",
            "- Background:",
        ):
            assert placeholder not in body
        assert "Pilot kickoff." in body
        assert "Agreed Monday." in body
        summary_at = body.index("# Summary (factual)")
        assert summary_at < body.index("Agreed Monday.") < body.index(
            "# Decisions"
        )
        linted = client.call("lexicon_lint", {"paths": [path]})
        assert linted["isError"] is False
        assert linted["structuredContent"]["ok"] is True
    finally:
        client.close()


# ------------------------------------------------ guides & prompts (NOT-732) ---


def test_guide_tool_schema_lists_name_param(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        listed = client.request("tools/list")
        tool = next(
            entry for entry in listed["result"]["tools"]
            if entry["name"] == "lexicon_guide"
        )
        assert tool["inputSchema"]["required"] == ["name"]
        assert "name" in tool["inputSchema"]["properties"]
    finally:
        client.close()


def test_parity_guide(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        for name in EXPECTED_PROMPTS:
            cli_result, code = run_cli(root, "guide", name)
            assert code == 0
            _assert_parity(cli_result, client.call(
                "lexicon_guide", {"name": name}))
    finally:
        client.close()


def test_guide_unknown_name_is_error(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        result = client.call("lexicon_guide", {"name": "nope"})
        assert result["isError"] is True
        error = result["structuredContent"]["error"]
        assert error["code"] == "unknown_guide"
        for name in EXPECTED_PROMPTS:
            assert name in error["message"]
        missing = client.call("lexicon_guide", {})
        assert missing["isError"] is True
        assert missing["structuredContent"]["error"]["code"] == \
            "invalid_params"
    finally:
        client.close()


def test_prompts_list_returns_three_guides(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        listed = client.request("prompts/list")
        prompts = listed["result"]["prompts"]
        assert [entry["name"] for entry in prompts] == list(EXPECTED_PROMPTS)
        for entry in prompts:
            assert {"name", "description", "arguments"} <= set(entry)
            assert entry["description"].strip()
            assert entry["arguments"] == []
    finally:
        client.close()


def test_prompts_get_matches_cli_and_tool(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        for name in EXPECTED_PROMPTS:
            cli_result, code = run_cli(root, "guide", name)
            assert code == 0
            gotten = client.request("prompts/get", {"name": name})
            assert "result" in gotten, gotten
            payload = gotten["result"]
            assert payload["description"].strip()
            messages = payload["messages"]
            assert len(messages) == 1
            assert messages[0]["role"] == "user"
            assert messages[0]["content"]["type"] == "text"
            assert messages[0]["content"]["text"] == cli_result["text"]
            tool = client.call("lexicon_guide", {"name": name})
            assert tool["isError"] is False
            assert tool["structuredContent"]["text"] == cli_result["text"]
    finally:
        client.close()


def test_prompts_get_unknown_and_missing_are_errors(mcp_env: dict):
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    client = McpClient(root)
    try:
        client.initialize()
        unknown = client.request("prompts/get", {"name": "nope"})
        assert "error" in unknown, unknown
        assert unknown["error"]["code"] == -32602
        for name in EXPECTED_PROMPTS:
            assert name in unknown["error"]["message"]
        assert unknown["error"]["data"] == {"code": "unknown_guide"}
        missing = client.request("prompts/get", {})
        assert "error" in missing, missing
        assert missing["error"]["code"] == -32602
        bare = client.request("prompts/get")
        assert "error" in bare, bare
        assert bare["error"]["code"] == -32602
    finally:
        client.close()


def test_mcp_actor_args_and_withdraw_tool_outcomes(mcp_env: dict, monkeypatch):
    from lexicon.capture.store import parse_frontmatter
    from lexicon.mcp_server import TOOL_HANDLERS

    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = mcp_env["tmp"] / "v"
    _init_vault(root)
    _seed_triage(root)
    _write(root, "Metadata/area_registry.md", "# Area registry\n\n- acme\n")
    vault = Vault(root)

    # The submit actor arg lands as submitted_by on new records.
    submitted = TOOL_HANDLERS["lexicon_triage_submit"](
        vault, {"plan": _submit_plan(root), "actor": "w1"}
    )
    assert [entry["id"] for entry in submitted["applied"]] == ["op-ev-1"]
    assert [entry["id"] for entry in submitted["pending"]] == ["op-syn-1"]
    pending_record = json.loads(
        (root / "Metadata/pending/op-syn-1.json").read_text(encoding="utf-8")
    )
    assert pending_record["submitted_by"] == "w1"

    # Wrong-actor and terminal withdrawals refuse without touching files.
    refused = TOOL_HANDLERS["lexicon_triage_withdraw"](
        vault, {"id": "op-syn-1", "actor": "w2"}
    )
    assert refused["ok"] is False and refused["reason"] == "not_withdrawable"
    terminal = TOOL_HANDLERS["lexicon_triage_withdraw"](
        vault, {"id": "op-ev-1", "actor": "w1"}
    )
    assert terminal["ok"] is False and terminal["reason"] == "not_withdrawable"

    # The owner of the record withdraws it; no attestation is involved.
    withdrawn = TOOL_HANDLERS["lexicon_triage_withdraw"](
        vault, {"id": "op-syn-1", "actor": "w1"}
    )
    assert withdrawn["ok"] is True and withdrawn["status"] == "cancelled"
    record = json.loads(
        (root / "Metadata/pending/op-syn-1.json").read_text(encoding="utf-8")
    )
    assert record["status"] == "cancelled"
    assert record["decision"]["action"] == "withdrawn"

    # A legacy invalid record with no submitted_by withdraws by any actor.
    _write(
        root, "Metadata/pending/retire-legacy-mcp.json",
        json.dumps({
            "id": "retire-legacy-mcp", "change_type": "note_retire",
            "target": "Sources/Ideas/acme/dup.md", "summary": "retire dup",
            "sources": [], "status": "invalid", "decision": None,
            "errors": [{"code": "missing_provenance", "message": "no sources"}],
        }) + "\n",
    )
    legacy = TOOL_HANDLERS["lexicon_triage_withdraw"](
        vault, {"id": "retire-legacy-mcp", "actor": "w9"}
    )
    assert legacy["ok"] is True and legacy["status"] == "cancelled"

    # The capture actor arg stamps captured_by; omitting it omits the key.
    captured = TOOL_HANDLERS["lexicon_capture"](
        vault,
        {"kind": "idea", "input": "MCP captured body.\n", "title": "MCP fresh",
         "area": "acme", "actor": "w1"},
    )
    assert captured["captured_by"] == "w1"
    front = parse_frontmatter((root / captured["path"]).read_text(encoding="utf-8"))
    assert front["captured_by"] == "w1"
    plain = TOOL_HANDLERS["lexicon_capture"](
        vault,
        {"kind": "idea", "input": "Plain captured body.\n", "title": "Plain fresh",
         "area": "acme"},
    )
    assert plain["captured_by"] is None
    front = parse_frontmatter((root / plain["path"]).read_text(encoding="utf-8"))
    assert "captured_by" not in front
