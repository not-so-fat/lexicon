"""End-to-end search against real QMD 2.9.0 (BM25 only, no models).

Runs only in the ``qmd`` CI job (Node 22 + ``npm install -g
@tobilu/qmd@2.9.0``). Skipped everywhere else. Uses temp vaults.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.vault import Vault
from lexicon.writes import write_session

pytestmark = pytest.mark.qmd

_QMD = os.environ.get("LEXICON_QMD_BIN") or shutil.which("qmd")
if _QMD is None:
    pytest.skip("qmd binary not available", allow_module_level=True)

TERM = "zephyrwidget"


@pytest.fixture(autouse=True)
def _real_qmd(monkeypatch: pytest.MonkeyPatch):
    """Never let a fake QMD leak into the real-QMD suite."""
    monkeypatch.delenv("LEXICON_QMD_BIN", raising=False)
    monkeypatch.delenv("FAKE_QMD_LOG", raising=False)
    monkeypatch.delenv("FAKE_QMD_CANNED", raising=False)
    monkeypatch.delenv("FAKE_QMD_FAIL", raising=False)


def _run_json(vault: Path, *args: str, capsys) -> tuple[int, dict]:
    code = main(["--root", str(vault), "--json", *args])
    return code, json.loads(capsys.readouterr().out)


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _seed(vault: Path) -> None:
    _write(vault, "Synthesis/acme.md",
           "---\nsynthesized: 2025-01-10\n---\n# Acme\n\n"
           f"The {TERM} program tracks neighborhood tool libraries.\n")
    _write(vault, "Evidence/acme/Product.md",
           "# Product\n\n"
           f"- 2025-02-01: the {TERM} pilot opened in two neighborhoods.\n")
    _write(vault, "Sources/Chats/x/y.md",
           "# Chat export\n\n"
           f"Discussing the {TERM} rollout timeline.\n")


def _vault_files(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in root.rglob("*")
            if path.is_file()}


def test_qmd_tier_order_index_location_and_write_refresh(
        vault, open_vault: Vault, capsys):
    _seed(vault)
    before = _vault_files(vault)

    code, built = _run_json(vault, "index", capsys=capsys)

    assert code == 0
    assert built["ok"] is True
    assert set(built["collections"]) == {"synthesis", "evidence", "sources"}
    assert (open_vault.cache_dir / "qmd" / "index.sqlite").is_file()
    state = json.loads((open_vault.cache_dir / "qmd" / "state.json")
                       .read_text(encoding="utf-8"))
    assert state["qmd_version"]
    assert _vault_files(vault) == before

    code, payload = _run_json(vault, "search", TERM, capsys=capsys)

    assert code == 0
    assert [item["tier"] for item in payload["results"]] == [
        "synthesis", "evidence", "sources"]
    assert [item["path"] for item in payload["results"]] == [
        "Synthesis/acme.md", "Evidence/acme/Product.md",
        "Sources/Chats/x/y.md"]
    assert [item["uncurated"] for item in payload["results"]] == [
        False, False, True]
    assert payload["index"]["indexed_at"]
    assert payload["index"]["stale"] is False
    assert _vault_files(vault) == before

    with write_session(open_vault, "qmd trial note") as session:
        session.write_text(
            "Evidence/acme/Followup.md",
            "# Followup\n\n"
            f"- 2025-04-01: the {TERM} pilot expanded citywide.\n")
    assert session.result["index"]["status"] == "refreshed"

    code, payload = _run_json(
        vault, "search", TERM, "--scope", "evidence", capsys=capsys)

    assert code == 0
    assert "Evidence/acme/Followup.md" in [
        item["path"] for item in payload["results"]]
