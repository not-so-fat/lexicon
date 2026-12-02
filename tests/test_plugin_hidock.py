"""HiDock plugin: export organizer Markdown, capture records, rerun dedupes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from lexicon.cli import main
from lexicon.plugins import hidock as hd

RECORDED = """---
signature: sig-meeting-001
title: Hallway Chat
date: 2026-03-11
---

# Raw Transcript

Speaker 1: Did you see the new outline?
Speaker 2: Yes, it reads well.
"""

NO_SIGNATURE = """---
title: Unsigned Call
date: 2026/03/12
---

Speaker 1: No signature in this export.
"""


def _organizer(tmp_path: Path) -> Path:
    org = tmp_path / "organizer"
    org.mkdir()
    (org / "2026-03-11_hallway_sig-meeting-001.md").write_text(
        RECORDED, encoding="utf-8"
    )
    (org / "2026-03-12_unsigned.md").write_text(NO_SIGNATURE, encoding="utf-8")
    (org / "notes.txt").write_text("not a transcript\n", encoding="utf-8")
    (org / "empty.md").write_text("---\ntitle: Empty\n---\n", encoding="utf-8")
    return org


def _note_paths(vault: Path) -> list[Path]:
    base = vault / "Sources" / "Transcripts" / "HiDock"
    if not base.is_dir():
        return []
    return sorted(base.glob("*.md"))


def test_export_writes_one_record_per_recording(tmp_path, capsys):
    org = _organizer(tmp_path)
    out = tmp_path / "records"

    code = main(
        ["hidock", "export", "--organizer-output", str(org), "--out", str(out)]
    )
    assert code == 0

    files = sorted(out.glob("*.json"))
    assert [p.name for p in files] == [
        "2026-03-11_hallway_sig-meeting-001.json",
        "2026-03-12_unsigned.json",
    ]
    first = json.loads(files[0].read_text(encoding="utf-8"))
    assert first == {
        "kind": "transcript",
        "origin": "hidock",
        "stable_id": "sig-meeting-001",
        "title": "Hallway Chat",
        "body": (
            "# Raw Transcript\n\n"
            "Speaker 1: Did you see the new outline?\n"
            "Speaker 2: Yes, it reads well.\n"
        ),
        "timestamp": "2026-03-11T00:00:00Z",
    }
    expected_hash = (
        "file-"
        + hashlib.sha256("2026-03-12_unsigned.md".encode("utf-8")).hexdigest()[:16]
    )
    second = json.loads(files[1].read_text(encoding="utf-8"))
    assert second["stable_id"] == expected_hash
    assert second["timestamp"] == "2026-03-12T00:00:00Z"
    assert second["title"] == "Unsigned Call"


def test_capture_dir_into_temp_vault_and_rerun_dedupes(vault, tmp_path, capsys):
    org = _organizer(tmp_path)
    out = tmp_path / "records"
    assert (
        main(["hidock", "export", "--organizer-output", str(org),
              "--out", str(out)]) == 0
    )
    capsys.readouterr()

    code = main(["--root", str(vault), "hidock", "capture-dir", str(out)])
    assert code == 0
    first_out = capsys.readouterr().out
    assert "created Sources/Transcripts/HiDock/sig-meeting-001.md" in first_out

    notes = _note_paths(vault)
    assert len(notes) == 2
    text = (vault / "Sources/Transcripts/HiDock/sig-meeting-001.md").read_text(
        encoding="utf-8"
    )
    from lexicon.capture.store import parse_frontmatter

    front = parse_frontmatter(text)
    assert front["kind"] == "transcript"
    assert front["origin"] == "hidock"
    assert front["stable_id"] == "sig-meeting-001"
    assert front["title"] == "Hallway Chat"
    assert front["created"] == "2026-03-11"
    assert "Speaker 1: Did you see the new outline?" in text
    before = {path.name: path.read_bytes() for path in notes}

    rerun = main(["--root", str(vault), "hidock", "capture-dir", str(out)])
    assert rerun == 0
    second_out = capsys.readouterr().out
    assert "exists Sources/Transcripts/HiDock/sig-meeting-001.md" in second_out
    assert "created " not in second_out
    assert {p.name: p.read_bytes() for p in _note_paths(vault)} == before
    assert not (vault / "Sources/Transcripts/hidock").exists()


def test_lexicon_root_honored_without_flag(vault, tmp_path, capsys, monkeypatch):
    org = _organizer(tmp_path)
    out = tmp_path / "records"
    assert (
        main(["hidock", "export", "--organizer-output", str(org),
              "--out", str(out)]) == 0
    )
    monkeypatch.setenv("LEXICON_ROOT", str(vault))
    assert main(["hidock", "capture-dir", str(out)]) == 0
    assert (vault / "Sources/Transcripts/HiDock/sig-meeting-001.md").is_file()


def test_run_uses_temp_output_then_exports_and_captures(
    vault, tmp_path, capsys, monkeypatch
):
    organizer = tmp_path / "hinotes_organizer"
    (organizer / "scripts").mkdir(parents=True)
    (organizer / "scripts" / "pipeline.py").write_text(
        "import os\n"
        "import re\n"
        "import sys\n"
        "\n"
        "config = sys.argv[sys.argv.index('--config') + 1]\n"
        "text = open(config, encoding='utf-8').read()\n"
        "match = re.search(r'^\\s*dir:\\s*[\"\\']?(.*?)[\"\\']?\\s*$', text, re.M)\n"
        "out = match.group(1)\n"
        "os.makedirs(out, exist_ok=True)\n"
        "open(os.path.join(out, 'stub-recording.md'), 'w', encoding='utf-8').write(\n"
        "    '---\\nsignature: sig-stub-001\\ntitle: Stubbed Run\\n'\n"
        "    'date: 2026-03-13\\n---\\n\\nSpeaker 1: From the stub pipeline.\\n'\n"
        ")\n",
        encoding="utf-8",
    )
    real_output = tmp_path / "real-output"
    (organizer / "config.yaml").write_text(
        f"output:\n  dir: {real_output}\n", encoding="utf-8"
    )
    monkeypatch.setenv("HIDOCK_ORGANIZER_ROOT", str(organizer))

    code = main(["--root", str(vault), "hidock", "run"])
    assert code == 0
    out = capsys.readouterr().out
    assert "created Sources/Transcripts/HiDock/sig-stub-001.md" in out
    # The organizer wrote to a temp dir, not its configured output.
    assert not real_output.exists()


def test_export_missing_organizer_dir_fails(tmp_path, capsys):
    code = main(
        ["hidock", "export", "--organizer-output", str(tmp_path / "nope"),
         "--out", str(tmp_path / "records")]
    )
    assert code == 2
    assert "not_found" in capsys.readouterr().err


def test_run_without_organizer_root_fails(vault, capsys, monkeypatch):
    monkeypatch.delenv("HIDOCK_ORGANIZER_ROOT", raising=False)
    code = main(["--root", str(vault), "hidock", "run"])
    assert code == 2
    assert "missing_config" in capsys.readouterr().err


def test_stable_id_prefers_signature_else_filename_hash():
    assert hd.stable_id_for("a.md", {"signature": "sig-1"}) == "sig-1"
    assert hd.stable_id_for("a.md", {"signature": "  "}).startswith("file-")
    assert hd.stable_id_for("a.md", {}) == (
        "file-" + hashlib.sha256(b"a.md").hexdigest()[:16]
    )


def test_timestamp_normalizes_organizer_dates():
    assert hd.timestamp_for("2026-03-11") == "2026-03-11T00:00:00Z"
    assert hd.timestamp_for("2026/03/12") == "2026-03-12T00:00:00Z"
    assert hd.timestamp_for("") is None
    assert hd.timestamp_for("not a date") is None


_STUB_PIPELINE = (
    "import os\n"
    "import re\n"
    "import sys\n"
    "\n"
    "config = sys.argv[sys.argv.index('--config') + 1]\n"
    "text = open(config, encoding='utf-8').read()\n"
    "match = re.search(r'^\\s*dir:\\s*[\"\\']?(.*?)[\"\\']?\\s*$', text, re.M)\n"
    "out = match.group(1)\n"
    "os.makedirs(out, exist_ok=True)\n"
    "open(os.path.join(out, 'stub-recording.md'), 'w', encoding='utf-8').write(\n"
    "    '---\\nsignature: {signature}\\ntitle: {title}\\n'\n"
    "    'date: 2026-03-13\\n---\\n\\nSpeaker 1: From the stub pipeline.\\n'\n"
    ")\n"
)

_STUB_CONSOLE_SCRIPT = (
    "#!/usr/bin/env python3\n"
    "import os\n"
    "import re\n"
    "import sys\n"
    "\n"
    "config = sys.argv[sys.argv.index('--config') + 1]\n"
    "text = open(config, encoding='utf-8').read()\n"
    "match = re.search(r'^\\s*dir:\\s*[\"\\']?(.*?)[\"\\']?\\s*$', text, re.M)\n"
    "out = match.group(1)\n"
    "os.makedirs(out, exist_ok=True)\n"
    "open(os.path.join(out, 'stub-recording.md'), 'w', encoding='utf-8').write(\n"
    "    '---\\nsignature: sig-console-001\\ntitle: Console Run\\n'\n"
    "    'date: 2026-03-13\\n---\\n\\nSpeaker 1: From the console script.\\n'\n"
    ")\n"
)


def _write_stub_pipeline(path: Path, signature: str, title: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        _STUB_PIPELINE.format(signature=signature, title=title), encoding="utf-8"
    )


def _new_layout_organizer(tmp_path: Path) -> tuple[Path, Path]:
    organizer = tmp_path / "hinotes_organizer"
    _write_stub_pipeline(
        organizer / "src" / "hinotes_organizer" / "pipeline.py",
        "sig-new-layout-001",
        "New Layout Run",
    )
    real_output = tmp_path / "real-output"
    (organizer / "config.yaml").write_text(
        f"output:\n  dir: {real_output}\n", encoding="utf-8"
    )
    return organizer, real_output


def test_run_supports_new_organizer_layout(vault, tmp_path, capsys, monkeypatch):
    organizer, real_output = _new_layout_organizer(tmp_path)
    monkeypatch.setenv("HIDOCK_ORGANIZER_ROOT", str(organizer))

    code = main(["--root", str(vault), "hidock", "run"])
    assert code == 0
    out = capsys.readouterr().out
    assert "created Sources/Transcripts/HiDock/sig-new-layout-001.md" in out
    assert not real_output.exists()


def test_run_prefers_legacy_pipeline(vault, tmp_path, capsys, monkeypatch):
    organizer, _ = _new_layout_organizer(tmp_path)
    _write_stub_pipeline(
        organizer / "scripts" / "pipeline.py", "sig-legacy-001", "Legacy Run"
    )
    monkeypatch.setenv("HIDOCK_ORGANIZER_ROOT", str(organizer))

    code = main(["--root", str(vault), "hidock", "run"])
    assert code == 0
    out = capsys.readouterr().out
    assert "created Sources/Transcripts/HiDock/sig-legacy-001.md" in out
    assert "sig-new-layout-001" not in out


def test_run_without_any_pipeline_fails(vault, tmp_path, capsys, monkeypatch):
    import shutil

    organizer = tmp_path / "hinotes_organizer"
    organizer.mkdir()
    (organizer / "config.yaml").write_text(
        "output:\n  dir: /tmp/nowhere\n", encoding="utf-8"
    )
    monkeypatch.setenv("HIDOCK_ORGANIZER_ROOT", str(organizer))
    real_which = shutil.which
    monkeypatch.setattr(
        shutil, "which",
        lambda name, *a, **k: (
            None
            if name in ("hinotes-organize", "hinotes_organizer")
            else real_which(name, *a, **k)
        ),
    )

    code = main(["--root", str(vault), "hidock", "run"])
    assert code == 1
    err = capsys.readouterr().err
    assert "pipeline" in err
    assert "HIDOCK_ORGANIZER_ROOT" in err


def test_run_uses_console_script_when_no_checkout_pipeline(
    vault, tmp_path, capsys, monkeypatch
):
    import os

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    script = fake_bin / "hinotes-organize"
    script.write_text(_STUB_CONSOLE_SCRIPT, encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv(
        "PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"
    )
    organizer = tmp_path / "hinotes_organizer"
    organizer.mkdir()
    real_output = tmp_path / "real-output"
    (organizer / "config.yaml").write_text(
        f"output:\n  dir: {real_output}\n", encoding="utf-8"
    )
    monkeypatch.setenv("HIDOCK_ORGANIZER_ROOT", str(organizer))

    code = main(["--root", str(vault), "hidock", "run"])
    assert code == 0
    out = capsys.readouterr().out
    assert "created Sources/Transcripts/HiDock/sig-console-001.md" in out
    assert not real_output.exists()


def test_resolve_pipeline_entry_prefers_checkout_over_console(
    tmp_path, monkeypatch
):
    import os

    organizer, _ = _new_layout_organizer(tmp_path)
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    script = fake_bin / "hinotes-organize"
    script.write_text(_STUB_CONSOLE_SCRIPT, encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv(
        "PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"
    )

    entry = hd.resolve_pipeline_entry(str(organizer))
    assert entry is not None
    assert entry[-1].endswith("src/hinotes_organizer/pipeline.py")
