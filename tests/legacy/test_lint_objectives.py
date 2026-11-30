import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import lint_vault

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "scripts"

# The "clean" fixture must never be past due, so its horizon floats ahead of today.
_FUTURE = (date.today() + timedelta(days=180)).isoformat()

GOOD = f"""### [WIG] Decide the platform migration
- **Area:** acme
- **By:** {_FUTURE}
- **Done when:** a written go/no-go call exists
- **Obstacle:** the deadline passes and nobody decides
- **Evidence:** Memory/acme/Product.evidence.md
- **Opened:** 2026-07-26
"""


def _issues(vault, monkeypatch, func_name):
    monkeypatch.setattr(lint_vault, "REPO_ROOT", vault)
    return getattr(lint_vault, func_name)()


def test_clean_objectives_file_produces_no_issues(vault, write_objectives, monkeypatch):
    write_objectives(GOOD)
    assert _issues(vault, monkeypatch, "lint_objectives") == []


def test_cap_breach_is_an_error(vault, write_objectives, monkeypatch):
    monkeypatch.setenv("LEXICON_OBJECTIVE_CAP", "1")
    write_objectives(GOOD + GOOD.replace("[WIG] Decide", "Another"))

    issues = _issues(vault, monkeypatch, "lint_objectives")

    assert any(i["level"] == "error" and "exceeds cap" in i["issue"] for i in issues)


def test_missing_wig_is_an_error(vault, write_objectives, monkeypatch):
    write_objectives(GOOD.replace("[WIG] ", ""))

    issues = _issues(vault, monkeypatch, "lint_objectives")

    assert any(i["level"] == "error" and "exactly one [WIG]" in i["issue"] for i in issues)


def test_missing_required_field_is_an_error(vault, write_objectives, monkeypatch):
    write_objectives(GOOD.replace("- **Obstacle:** the deadline passes and nobody decides\n", ""))

    issues = _issues(vault, monkeypatch, "lint_objectives")

    assert any(i["level"] == "error" and "Obstacle" in i["issue"] for i in issues)


def test_unknown_area_is_an_error(vault, write_objectives, monkeypatch):
    write_objectives(GOOD.replace("- **Area:** acme", "- **Area:** nosucharea"))

    issues = _issues(vault, monkeypatch, "lint_objectives")

    assert any(
        i["level"] == "error" and "no Direction/nosucharea.md" in i["issue"] for i in issues
    )


def test_past_horizon_is_a_warning(vault, write_objectives, monkeypatch):
    write_objectives(GOOD.replace(_FUTURE, "2020-01-01"))

    issues = _issues(vault, monkeypatch, "lint_objectives")

    assert any(i["level"] == "warning" and "past its due date" in i["issue"] for i in issues)


def test_missing_objectives_file_produces_no_issues(vault, monkeypatch):
    assert _issues(vault, monkeypatch, "lint_objectives") == []


def test_disallowed_direction_section_is_an_error(vault, monkeypatch):
    (vault / "Direction" / "acme.md").write_text(
        "---\narea: acme\ndirection_updated: 2026-07-01\n---\n\n# Direction — Acme\n\n"
        "## Purpose\n\nx\n\n## Objectives\n\nnope\n",
        encoding="utf-8",
    )

    issues = _issues(vault, monkeypatch, "lint_direction")

    assert any(
        i["level"] == "error" and "Objectives" in i["issue"] for i in issues
    )


def test_legacy_memory_root_is_a_warning(vault, monkeypatch):
    """The conftest vault still carries a Memory/ tree — pre-migration state."""
    issues = _issues(vault, monkeypatch, "lint_structure")

    assert any(
        i["level"] == "warning" and "legacy top-level `Memory/`" in i["issue"]
        for i in issues
    )


def test_area_without_direction_file_is_a_warning(vault, monkeypatch):
    (vault / "Evidence" / "personal").mkdir(parents=True)
    (vault / "Evidence" / "personal" / "Product.md").write_text(
        "# Evidence (append-only)\n", encoding="utf-8"
    )

    issues = _issues(vault, monkeypatch, "lint_structure")

    assert any(
        i["level"] == "warning" and "Direction/personal.md" in i["issue"] for i in issues
    )


def test_empty_objectives_file_produces_no_issues(vault, write_objectives, monkeypatch):
    write_objectives("")

    issues = _issues(vault, monkeypatch, "lint_objectives")

    assert issues == []


def test_disallowed_section_inside_fence_is_not_an_error(vault, monkeypatch):
    (vault / "Direction" / "acme.md").write_text(
        "---\narea: acme\ndirection_updated: 2026-07-01\n---\n\n# Direction — Acme\n\n"
        "## Purpose\n\nx\n\n"
        "## Standards\n\n"
        "Example of what not to write:\n\n"
        "```markdown\n## Objectives\n\nnope\n```\n",
        encoding="utf-8",
    )

    issues = _issues(vault, monkeypatch, "lint_direction")

    assert issues == []


def test_disallowed_section_outside_fence_still_errors(vault, monkeypatch):
    (vault / "Direction" / "acme.md").write_text(
        "---\narea: acme\ndirection_updated: 2026-07-01\n---\n\n# Direction — Acme\n\n"
        "## Purpose\n\nx\n\n## Objectives\n\nnope\n",
        encoding="utf-8",
    )

    issues = _issues(vault, monkeypatch, "lint_direction")

    assert any(
        i["level"] == "error" and "Objectives" in i["issue"] for i in issues
    )


def test_fenced_section_ignored_but_real_disallowed_section_caught(vault, monkeypatch):
    (vault / "Direction" / "acme.md").write_text(
        "---\narea: acme\ndirection_updated: 2026-07-01\n---\n\n# Direction — Acme\n\n"
        "## Purpose\n\nx\n\n"
        "Example of what not to write:\n\n"
        "```markdown\n## Objectives\n\nnope\n```\n\n"
        "## Roadmap\n\nreal offender\n",
        encoding="utf-8",
    )

    issues = _issues(vault, monkeypatch, "lint_direction")

    offenders = [i["issue"] for i in issues if i["level"] == "error"]
    assert not any("section `## Objectives`" in msg for msg in offenders)
    assert any("section `## Roadmap`" in msg for msg in offenders)


def test_inner_fence_marker_with_info_string_does_not_close_outer_fence(vault, monkeypatch):
    """A fence-shaped line with trailing text (an info string) inside an
    already-open fence must not be treated as the close — CommonMark requires
    a closing fence line to contain nothing but the marker and whitespace.
    Without that check, a worked example nested inside a worked example
    (outer fence containing text that itself shows a fenced snippet) would
    prematurely "close" on the inner opening marker, re-enabling the section
    whitelist partway through content that is still fenced.
    """
    (vault / "Direction" / "acme.md").write_text(
        "---\narea: acme\ndirection_updated: 2026-07-01\n---\n\n# Direction — Acme\n\n"
        "## Purpose\n\nx\n\n"
        "## Standards\n\n"
        "Example of an example inside an example:\n\n"
        "```markdown\n"
        "Some text\n\n"
        "```python\n"
        "## Objectives\n\n"
        "nope\n"
        "```\n"
        "```\n",
        encoding="utf-8",
    )

    issues = _issues(vault, monkeypatch, "lint_direction")

    offenders = [i["issue"] for i in issues if i["level"] == "error"]
    assert not any("section `## Objectives`" in msg for msg in offenders)


def test_legacy_project_key_is_a_warning(vault, monkeypatch):
    (vault / "Sources" / "Ideas").mkdir(parents=True)
    (vault / "Sources" / "Ideas" / "2026-07-01 Old.md").write_text(
        "---\nproject: acme\ncreated: 2026-07-01\n---\n\n# Old\n", encoding="utf-8"
    )
    monkeypatch.setattr(lint_vault, "REPO_ROOT", vault)

    issues = lint_vault.lint_capture_files(None)

    assert any(
        i["level"] == "warning" and "legacy `project:`" in i["issue"]
        for i in issues
    )


def test_area_key_produces_no_warning(vault, monkeypatch):
    (vault / "Sources" / "Ideas").mkdir(parents=True)
    (vault / "Sources" / "Ideas" / "2026-07-01 New.md").write_text(
        "---\narea: acme\ncreated: 2026-07-01\n---\n\n# New\n", encoding="utf-8"
    )
    monkeypatch.setattr(lint_vault, "REPO_ROOT", vault)

    issues = lint_vault.lint_capture_files(None)

    assert not any("legacy `project:`" in i["issue"] for i in issues)


def test_area_flag_works(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "lint_vault.py"), "--area", "nosuchvault"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0


def test_deprecated_project_flag_still_works(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "lint_vault.py"), "--project", "nosuchvault"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0


def test_missing_area_and_project_succeeds(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "lint_vault.py")],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0
