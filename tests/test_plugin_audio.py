"""Audio plugin: transcribe media into Manual, dedupe by stable ID, no AssemblyAI."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.errors import LexiconError
from lexicon.plugins import audio as audio_mod
from lexicon.vault import Vault

MEDIA_BYTES = b"fake-phone-video-bytes-001"


def _expected_id(payload: bytes = MEDIA_BYTES) -> str:
    return "audio-" + hashlib.sha256(payload).hexdigest()[:12]


FAKE_AUDIO_TRANSCRIBE = """\
#!/usr/bin/env python3
\"\"\"Fake audio-transcribe processor. Offline; honors FAKE_AUDIO_* env.\"\"\"
import hashlib
import json
import os
import sys
from pathlib import Path


def log(argv):
    target = os.environ.get("FAKE_AUDIO_LOG")
    if target:
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(argv) + "\\n")


def fail(name):
    wanted = (os.environ.get("FAKE_AUDIO_FAIL") or "").split(",")
    return name in [w.strip() for w in wanted]


def main(argv):
    log(argv)
    if argv[1:2] == ["--version"]:
        print("audio-transcribe 1.2.3 (fake)")
        return 0
    if argv[1:2] == ["--check-key"]:
        if fail("check-key"):
            print("fake: key rejected", file=sys.stderr)
            return 1
        if os.environ.get("ASSEMBLYAI_API_KEY"):
            print("fake: key ok")
            return 0
        print("fake: no key", file=sys.stderr)
        return 1
    if len(argv) < 2 or argv[1].startswith("-"):
        print("fake: media file required", file=sys.stderr)
        return 2
    media = Path(argv[1])
    rest = argv[2:]
    if "--id-only" in rest:
        if fail("id-only"):
            print("fake: id-only boom", file=sys.stderr)
            return 1
        if not media.is_file():
            print(f"fake: no such file: {media}", file=sys.stderr)
            return 1
        if os.environ.get("FAKE_AUDIO_MODE") == "id-multiline":
            print("audio-aaa\\naudio-bbb")
            return 0
        digest = hashlib.sha256(media.read_bytes()).hexdigest()[:12]
        print(f"audio-{digest}")
        return 0
    language = None
    if "--language" in rest:
        language = rest[rest.index("--language") + 1]
    if fail("transcribe"):
        print("fake: transcribe boom", file=sys.stderr)
        return 1
    if not media.is_file():
        print(f"fake: no such file: {media}", file=sys.stderr)
        return 1
    digest = hashlib.sha256(media.read_bytes()).hexdigest()[:12]
    stable_id = f"audio-{digest}"
    markdown = (
        "---\\n"
        f"title: {media.stem}\\n"
        "date: 2026/03/14\\n"
        "timestamp: '2026-03-14T10:00:00Z'\\n"
        "source: audio-transcribe\\n"
        f"stable_id: {stable_id}\\n"
        "duration_seconds: 12.5\\n"
        "---\\n"
        "\\n"
        "# Raw Transcript\\n"
        "\\n"
        f"[00:01] Speaker 1: The outline reads well [{language or 'auto'}].\\n"
        "[00:07] Speaker 2: Agreed, ship the pilot.\\n"
    )
    if "--format" not in rest or rest[rest.index("--format") + 1:
                                     rest.index("--format") + 2] != ["json"]:
        # Real --format markdown behavior: the raw document, not JSON.
        print(markdown, end="")
        return 0
    mode = os.environ.get("FAKE_AUDIO_MODE") or ""
    if mode == "badjson":
        print("{not json")
        return 0
    if mode == "nonobject":
        print(json.dumps(["not", "an", "object"]))
        return 0
    if mode == "noid":
        print(json.dumps({"body": "# x\\n"}))
        return 0
    if mode == "mismatch":
        stable_id = "audio-someone-else"
    if mode == "emptybody":
        markdown = "   \\n"
    if mode == "nobody":
        print(json.dumps({"stable_id": stable_id}))
        return 0
    # Real NOT-741 response shape: stable_id/title/timestamp/duration/
    # speakers/body, where body carries the processor's YAML frontmatter.
    payload = {"stable_id": stable_id, "title": media.stem,
               "timestamp": "2026-03-14T10:00:00Z", "duration": 12.5,
               "speakers": ["Speaker 1", "Speaker 2"], "body": markdown}
    if mode == "frontmatteronly":
        payload["body"] = markdown.split("# Raw Transcript")[0]
    print(json.dumps(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
"""


@pytest.fixture
def audio_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Fake audio-transcribe first on PATH, hermetic processor env."""
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    exe = fake_bin / "audio-transcribe"
    exe.write_text(FAKE_AUDIO_TRANSCRIBE, encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv(
        "PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"
    )
    monkeypatch.delenv("AUDIO_TRANSCRIBE_BIN", raising=False)
    monkeypatch.delenv("ASSEMBLYAI_API_KEY", raising=False)
    for name in ("FAKE_AUDIO_LOG", "FAKE_AUDIO_FAIL", "FAKE_AUDIO_MODE"):
        monkeypatch.delenv(name, raising=False)
    media = tmp_path / "call.mp4"
    media.write_bytes(MEDIA_BYTES)
    log = tmp_path / "audio-calls.jsonl"
    monkeypatch.setenv("FAKE_AUDIO_LOG", str(log))
    return {"bin": fake_bin, "exe": exe, "media": media, "log": log}


def _calls(log: Path) -> list[list[str]]:
    if not log.is_file():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _manual_notes(vault: Path) -> list[Path]:
    base = vault / "Sources" / "Transcripts" / "Manual"
    if not base.is_dir():
        return []
    return sorted(base.glob("*.md"))


def _transcribe_json(vault, *args, capsys) -> tuple[int, dict]:
    code = main(["--root", str(vault), "--json", "audio", "transcribe", *args])
    return code, json.loads(capsys.readouterr().out)


def test_transcribe_creates_manual_note(vault, audio_env, capsys):
    media = audio_env["media"]
    code, result = _transcribe_json(
        vault, str(media), "--title", "Hallway Chat", "--area", "acme",
        capsys=capsys,
    )
    assert code == 0
    expected_id = _expected_id()
    assert result["ok"] is True
    assert result["path"] == f"Sources/Transcripts/Manual/{expected_id}.md"
    assert result["created"] is True
    assert result["revision"] == 1
    assert result["origin"] == "manual"
    assert result["stable_id"] == expected_id
    assert result["sync"]["ok"] is True
    assert result["index"] == {"status": "skipped", "reason": "no_index"}

    from lexicon.capture.store import parse_frontmatter

    text = (vault / result["path"]).read_text(encoding="utf-8")
    front = parse_frontmatter(text)
    assert front["kind"] == "transcript"
    assert front["origin"] == "manual"
    assert front["stable_id"] == expected_id
    assert front["title"] == "Hallway Chat"
    assert front["area"] == "acme"
    assert front["created"] == "2026-03-14"
    assert "[00:01] Speaker 1: The outline reads well [auto]." in text
    assert "[00:07] Speaker 2: Agreed, ship the pilot." in text

    # The processor's YAML frontmatter stays out of the note: exactly one
    # frontmatter block (Lexicon's own) and the transcript body after it.
    assert "source: audio-transcribe" not in text
    assert text.startswith("---\n")
    assert text.count("---") == 2
    fences = [
        index for index, line in enumerate(text.splitlines())
        if line.strip() == "---"
    ]
    assert len(fences) == 2
    note_body = "\n".join(text.splitlines()[fences[1] + 1:]).lstrip("\n")
    assert note_body.startswith("# Raw Transcript\n")

    calls = _calls(audio_env["log"])
    assert len(calls) == 2
    assert calls[0][1:] == [str(media), "--id-only"]
    assert calls[1][1:] == [str(media), "--format", "json"]


def test_human_render_reports_created_note(vault, audio_env, capsys):
    code = main(
        [
            "--root", str(vault), "audio", "transcribe",
            str(audio_env["media"]),
            "--title", "Hallway Chat", "--area", "acme",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert f"created Sources/Transcripts/Manual/{_expected_id()}.md" in out
    assert f"stable_id: {_expected_id()}" in out


def test_repeat_returns_existing_without_second_upload(vault, audio_env, capsys):
    media = audio_env["media"]
    args = [str(media), "--title", "Hallway Chat", "--area", "acme"]
    code, first = _transcribe_json(vault, *args, capsys=capsys)
    assert code == 0
    before = (vault / first["path"]).read_bytes()

    code, second = _transcribe_json(vault, *args, capsys=capsys)
    assert code == 0
    assert second["path"] == first["path"]
    assert second["created"] is False
    assert second["revision"] == 1
    assert second["stable_id"] == first["stable_id"]
    assert (vault / first["path"]).read_bytes() == before
    assert len(_manual_notes(vault)) == 1

    calls = _calls(audio_env["log"])
    assert len(calls) == 3
    assert calls[2][1:] == [str(media), "--id-only"]


def test_renamed_media_and_changed_metadata_yield_existing(
    vault, audio_env, capsys, tmp_path
):
    media = audio_env["media"]
    code, first = _transcribe_json(
        vault, str(media), "--title", "Hallway Chat", "--area", "acme",
        capsys=capsys,
    )
    assert code == 0
    before = (vault / first["path"]).read_bytes()

    renamed = tmp_path / "renamed-interview.m4a"
    renamed.write_bytes(MEDIA_BYTES)
    code, second = _transcribe_json(
        vault, str(renamed), "--title", "A different title",
        "--area", "other", "--language", "en-US", capsys=capsys,
    )
    assert code == 0
    assert second["path"] == first["path"]
    assert second["created"] is False
    assert second["stable_id"] == first["stable_id"]
    assert (vault / first["path"]).read_bytes() == before
    assert len(_manual_notes(vault)) == 1
    assert not list((vault / "Sources/Transcripts/Manual").glob("*.r2.md"))


def test_language_is_forwarded_to_processor(vault, audio_env, capsys):
    code, result = _transcribe_json(
        vault, str(audio_env["media"]), "--title", "T", "--area", "acme",
        "--language", "en-US", capsys=capsys,
    )
    assert code == 0
    assert result["created"] is True
    calls = _calls(audio_env["log"])
    assert calls[1][1:] == [
        str(audio_env["media"]), "--format", "json", "--language", "en-US",
    ]


def test_concurrent_transcribes_store_single_note(vault, audio_env):
    barrier = threading.Barrier(2)
    results: list = []
    errors: list = []

    def run() -> None:
        try:
            barrier.wait(timeout=30)
            results.append(
                audio_mod.transcribe_command(
                    str(audio_env["media"]),
                    title="Hallway Chat",
                    area="acme",
                    language=None,
                    vault=Vault(vault),
                )
            )
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    workers = [threading.Thread(target=run) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=60)
    assert not errors
    assert len(results) == 2
    assert results[0]["path"] == results[1]["path"]
    assert sorted(r["created"] for r in results) == [False, True]
    assert len(_manual_notes(vault)) == 1


def test_missing_executable_writes_no_note(vault, audio_env, capsys, monkeypatch):
    real_which = shutil.which
    monkeypatch.setattr(
        shutil, "which",
        lambda name, *a, **k: (
            None if name == "audio-transcribe" else real_which(name, *a, **k)
        ),
    )
    code, payload = _transcribe_json(
        vault, str(audio_env["media"]), "--title", "T", "--area", "acme",
        capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "audio_unavailable"
    assert "audio-transcribe" in payload["error"]["message"]
    assert _manual_notes(vault) == []


def test_bad_executable_override_writes_no_note(
    vault, audio_env, capsys, monkeypatch, tmp_path
):
    monkeypatch.setenv("AUDIO_TRANSCRIBE_BIN", str(tmp_path / "nope"))
    code, payload = _transcribe_json(
        vault, str(audio_env["media"]), "--title", "T", "--area", "acme",
        capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "audio_unavailable"
    assert "AUDIO_TRANSCRIBE_BIN" in payload["error"]["message"]
    assert _manual_notes(vault) == []


@pytest.mark.parametrize(
    "argv",
    [
        ["--title", "T", "--area", "acme"],
        ["--title", "  ", "--area", "acme"],
        ["--title", "T", "--area", "  "],
        ["--title", "T", "--area", "acme", "--language", "en US"],
        ["--title", "T", "--area", "acme", "--language", "e"],
        ["--title", "T", "--area", "acme", "--language", "en; rm -rf /"],
    ],
)
def test_invalid_inputs_write_no_note(vault, audio_env, capsys, tmp_path, argv):
    media = tmp_path / "missing.mp4"
    code, payload = _transcribe_json(vault, str(media), *argv, capsys=capsys)
    assert code == 2
    assert payload["error"]["code"] in ("not_found", "invalid_params")
    assert _manual_notes(vault) == []


def test_directory_media_writes_no_note(vault, audio_env, capsys, tmp_path):
    code, payload = _transcribe_json(
        vault, str(tmp_path), "--title", "T", "--area", "acme", capsys=capsys
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_params"
    assert _manual_notes(vault) == []


@pytest.mark.parametrize(
    ("env", "code"),
    [
        ({"FAKE_AUDIO_FAIL": "id-only"}, "audio_failed"),
        ({"FAKE_AUDIO_FAIL": "transcribe"}, "audio_failed"),
        ({"FAKE_AUDIO_MODE": "badjson"}, "audio_failed"),
        ({"FAKE_AUDIO_MODE": "nonobject"}, "audio_failed"),
        ({"FAKE_AUDIO_MODE": "id-multiline"}, "audio_failed"),
        ({"FAKE_AUDIO_MODE": "noid"}, "invalid_record"),
        ({"FAKE_AUDIO_MODE": "mismatch"}, "invalid_record"),
        ({"FAKE_AUDIO_MODE": "emptybody"}, "invalid_record"),
        ({"FAKE_AUDIO_MODE": "nobody"}, "invalid_record"),
        ({"FAKE_AUDIO_MODE": "frontmatteronly"}, "invalid_record"),
    ],
)
def test_bad_processor_responses_write_no_note(
    vault, audio_env, capsys, monkeypatch, env, code
):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    transcription, result = _transcribe_json(
        vault, str(audio_env["media"]), "--title", "T", "--area", "acme",
        capsys=capsys,
    )
    assert transcription == 2
    assert result["error"]["code"] == code
    assert _manual_notes(vault) == []


def test_identity_mismatch_reports_both_ids(vault, audio_env, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_AUDIO_MODE", "mismatch")
    code, payload = _transcribe_json(
        vault, str(audio_env["media"]), "--title", "T", "--area", "acme",
        capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_record"
    assert _expected_id() in payload["error"]["message"]
    assert "audio-someone-else" in payload["error"]["message"]


def test_validation_runs_before_any_subprocess(
    vault, audio_env, monkeypatch, tmp_path
):
    calls: list = []
    real_run = subprocess.run

    def recording_run(argv, *args, **kwargs):
        calls.append(argv)
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording_run)
    open_vault = Vault(vault)
    with pytest.raises(LexiconError):
        audio_mod.transcribe_command(
            str(tmp_path / "missing.mp4"), title="T", area="acme",
            language=None, vault=open_vault,
        )
    with pytest.raises(LexiconError):
        audio_mod.transcribe_command(
            str(audio_env["media"]), title="  ", area="acme",
            language=None, vault=open_vault,
        )
    with pytest.raises(LexiconError):
        audio_mod.transcribe_command(
            str(audio_env["media"]), title="T", area="acme",
            language="not a language", vault=open_vault,
        )
    assert calls == []
    assert _manual_notes(vault) == []


def test_subprocess_uses_argv_lists_without_shell(
    vault, audio_env, monkeypatch
):
    seen: list = []
    real_run = subprocess.run

    def recording_run(argv, *args, **kwargs):
        seen.append((argv, kwargs))
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording_run)
    result = audio_mod.transcribe_command(
        str(audio_env["media"]), title="T", area="acme",
        language="en", vault=Vault(vault),
    )
    assert result["created"] is True
    # Sync hooks also spawn git; only the processor calls matter here.
    audio_calls = [
        (argv, kwargs) for argv, kwargs in seen
        if argv and argv[0] == str(audio_env["exe"])
    ]
    assert len(audio_calls) == 2
    for argv, kwargs in audio_calls:
        assert isinstance(argv, list)
        assert kwargs.get("shell") in (None, False)
    assert audio_calls[0][0][1:] == [str(audio_env["media"]), "--id-only"]
    assert audio_calls[1][0][1:] == [
        str(audio_env["media"]), "--format", "json", "--language", "en",
    ]


def test_resolve_executable_prefers_override(audio_env, monkeypatch, tmp_path):
    assert audio_mod.resolve_executable() == str(audio_env["exe"])
    other = tmp_path / "custom-transcribe"
    other.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    other.chmod(0o755)
    monkeypatch.setenv("AUDIO_TRANSCRIBE_BIN", str(other))
    assert audio_mod.resolve_executable() == str(other)
    monkeypatch.setenv("AUDIO_TRANSCRIBE_BIN", str(tmp_path / "missing"))
    assert audio_mod.resolve_executable() is None


def test_build_record_mapping():
    record = audio_mod.build_record(
        {
            "id": "audio-abc",
            "markdown": "# Hi\n",
            "body": "# ignored\n",
            "created_at": "2026-03-14T10:00:00Z",
        },
        stable_id="audio-abc",
        title="T",
        area="acme",
    )
    assert record == {
        "kind": "transcript",
        "origin": "manual",
        "stable_id": "audio-abc",
        "title": "T",
        "body": "# Hi\n",
        "area": "acme",
        "timestamp": "2026-03-14T10:00:00Z",
    }
    fallback = audio_mod.build_record(
        {"stable_id": "audio-abc", "body": "# legacy\n"},
        stable_id="audio-abc",
        title="T",
        area="acme",
    )
    assert fallback["body"] == "# legacy\n"
    assert "timestamp" not in fallback


def test_build_record_strips_processor_frontmatter_keeps_timestamp():
    response = {
        "stable_id": "audio-abc",
        "title": "call",
        "timestamp": "2026-03-14T10:00:00Z",
        "duration": 12.5,
        "speakers": ["Speaker 1", "Speaker 2"],
        "body": (
            "---\n"
            "title: call\n"
            "date: 2026/03/14\n"
            "timestamp: '2026-03-14T10:00:00Z'\n"
            "source: audio-transcribe\n"
            "stable_id: audio-abc\n"
            "duration_seconds: 12.5\n"
            "---\n"
            "\n"
            "# Raw Transcript\n"
            "\n"
            "[00:01] Speaker 1: Hello.\n"
        ),
    }
    record = audio_mod.build_record(
        response, stable_id="audio-abc", title="T", area="acme"
    )
    assert record["body"] == "# Raw Transcript\n\n[00:01] Speaker 1: Hello.\n"
    assert record["timestamp"] == "2026-03-14T10:00:00Z"
    assert record["title"] == "T"
    assert record["area"] == "acme"


def test_strip_processor_frontmatter_passthrough():
    plain = "# Raw Transcript\n\n[00:01] Speaker 1: Hello.\n"
    assert audio_mod.strip_processor_frontmatter(plain) == plain
    # A leading --- rule without YAML keys is transcript, not frontmatter.
    rule = "---\n# Raw Transcript\n\n---\n[00:01] Speaker 1: Hello.\n"
    assert audio_mod.strip_processor_frontmatter(rule) == rule
    with pytest.raises(LexiconError):
        audio_mod.build_record(
            {"stable_id": "audio-abc", "body": "---\ntitle: x\n---\n"},
            stable_id="audio-abc",
            title="T",
            area="acme",
        )


def test_processor_spec_pins_git_subdirectory():
    # Exact NOT-741 merge commit and package directory: a well-formed but
    # wrong pin (or directory) cannot install the merged processor.
    assert audio_mod.PROCESSOR_PIN == "2a466a38f602ec497df9d07344ff614b126ad1af"
    assert audio_mod.PROCESSOR_SUBDIRECTORY == "audio_processor"
    spec = audio_mod.processor_spec()
    assert spec == (
        "audio-transcribe"
        " @ git+https://github.com/not-so-fat/hinotes_organizer.git"
        "@2a466a38f602ec497df9d07344ff614b126ad1af"
        "#subdirectory=audio_processor"
    )
    assert audio_mod.processor_install_argv() == ["uv", "tool", "install", spec]


def test_fake_processor_is_offline(audio_env):
    text = audio_env["exe"].read_text(encoding="utf-8")
    assert "urllib" not in text
    assert "socket" not in text
    assert "http" not in text.lower()
