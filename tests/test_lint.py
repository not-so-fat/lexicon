"""Engine lint: schema, provenance, and link checks on temp vaults only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.lint import lint_paths, lint_text
from lexicon.vault import Vault


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _set_lint_caps(root: Path, **caps: int) -> Vault:
    marker = root / ".lexicon.toml"
    marker.write_text(
        marker.read_text(encoding="utf-8")
        + "\n[lint]\n"
        + "".join(f"{key} = {value}\n" for key, value in caps.items()),
        encoding="utf-8",
    )
    return Vault(root)


def _by_code(issues: list[dict], code: str) -> list[dict]:
    return [i for i in issues if i["code"] == code]


def _issue_key(issue: dict) -> tuple:
    line = issue["line"] if issue["line"] is not None else -1
    return (issue["level"], issue["path"], line, issue["code"], issue["message"])


KICKOFF = "---\narea: acme\ncreated: 2026-07-01\n---\n\n# Kickoff\n\nNotes.\n"
EVIDENCE_LOG = "# Evidence (append-only)\n- 2026-07-10 — kickoff held — Source: [[Kickoff]]\n"
SYNTHESIS_ACME = (
    "---\narea: acme\nsynthesized: 2026-07-20\n---\n"
    "# Acme\n\nCurrent read, backed by [[log]].\n\n## People\n\n- folks\n"
)
DIRECTION_ACME = (
    "---\narea: acme\ndirection_updated: 2026-07-01\n---\n"
    "# Direction — Acme\n\n## Purpose\n\nWhy this area exists.\n\n"
    "## Principles\n\n- P1 — one line (adopted 2026-07-01)\n\n"
    "## Standards\n\n- S1 — a bar (adopted 2026-07-01 — [[Kickoff]])\n"
)
OBJECTIVE_FIELDS = (
    "- **Area:** acme\n- **By:** 2099-01-01\n- **Done when:** pilot signed off\n"
    "- **Obstacle:** review slips\n- **Evidence:** Evidence/acme/log.md\n- **Opened:** 2026-07-01\n"
)


def _objectives_md(*bodies: str) -> str:
    return "---\ncycle: 2026-Q3\n---\n\n# Objectives\n\n## Active\n\n" + "\n".join(bodies) + "\n"


def _build_clean_vault(root: Path) -> None:
    _write(root, "Sources/Meetings/acme/Kickoff.md", KICKOFF)
    _write(root, "Evidence/acme/log.md", EVIDENCE_LOG)
    _write(root, "Synthesis/acme.md", SYNTHESIS_ACME)
    _write(root, "Synthesis/Direction/acme.md", DIRECTION_ACME)
    _write(
        root,
        "Synthesis/Objectives.md",
        _objectives_md("### [WIG] Ship the pilot\n" + OBJECTIVE_FIELDS),
    )


# --------------------------------------------------------------- Sources ---


def test_sources_missing_frontmatter_is_an_error(open_vault: Vault):
    issues = lint_text(open_vault, "Sources/Meetings/acme/note.md", "# No frontmatter\n")
    found = _by_code(issues, "missing_frontmatter")
    assert found and all(i["level"] == "error" for i in found)


def test_sources_missing_date_is_an_error(open_vault: Vault):
    issues = lint_text(
        open_vault, "Sources/Meetings/acme/note.md", "---\narea: acme\n---\n\n# Note\n"
    )
    assert _by_code(issues, "missing_frontmatter") == []
    found = _by_code(issues, "missing_date")
    assert found and all(i["level"] == "error" for i in found)


@pytest.mark.parametrize("key", ["date", "created", "published"])
def test_sources_date_keys_satisfy_date(open_vault: Vault, key: str):
    text = f"---\narea: acme\n{key}: 2026-07-01\n---\n\n# Note\n"
    issues = lint_text(open_vault, "Sources/Meetings/acme/note.md", text)
    assert _by_code(issues, "missing_date") == []


def test_sources_filename_prefix_satisfies_date(open_vault: Vault):
    text = "---\narea: acme\n---\n\n# Note\n"
    issues = lint_text(open_vault, "Sources/Meetings/acme/2026-07-01 note.md", text)
    assert _by_code(issues, "missing_date") == []


# -------------------------------------------------------------- Evidence ---


def test_evidence_undated_bullet_is_an_error(open_vault: Vault):
    issues = lint_text(
        open_vault, "Evidence/acme/log.md", "# Evidence (append-only)\n- undated bullet\n"
    )
    found = _by_code(issues, "undated_bullet")
    assert len(found) == 1
    assert found[0]["level"] == "error" and found[0]["line"] == 2


def test_evidence_bullet_too_long_is_an_error(open_vault: Vault):
    line = "- 2026-07-10 — " + "x" * 260 + " — Source: [[Kickoff]]\n"
    issues = lint_text(open_vault, "Evidence/acme/log.md", "# Evidence (append-only)\n" + line)
    found = _by_code(issues, "bullet_too_long")
    assert found and all(i["level"] == "error" for i in found)
    assert _by_code(issues, "missing_source") == []


def test_evidence_cap_excludes_links_tags_and_source(open_vault: Vault):
    line = "- 2026-07-10 — short claim #tag — Source: [[Some Very Long Meeting Title Here]]\n"
    issues = lint_text(open_vault, "Evidence/acme/log.md", "# Evidence (append-only)\n" + line)
    assert _by_code(issues, "bullet_too_long") == []
    assert _by_code(issues, "missing_source") == []


def test_evidence_orphaned_subbullet_is_an_error(open_vault: Vault):
    text = "# Evidence (append-only)\n- 2026-07-10 — claim — Source: [[Kickoff]]\n  - orphaned\n"
    found = _by_code(lint_text(open_vault, "Evidence/acme/log.md", text), "orphaned_subbullet")
    assert len(found) == 1 and found[0]["level"] == "error" and found[0]["line"] == 3


def test_evidence_undated_block_is_an_error(open_vault: Vault):
    text = "# Evidence (append-only)\n- 2026-07-10 — claim — Source: [[Kickoff]]\nstray prose\n"
    found = _by_code(lint_text(open_vault, "Evidence/acme/log.md", text), "undated_block")
    assert len(found) == 1 and found[0]["level"] == "error" and found[0]["line"] == 3


def test_evidence_missing_heading_is_a_warning(open_vault: Vault):
    text = "- 2026-07-10 — claim — Source: [[Kickoff]]\n"
    found = _by_code(
        lint_text(open_vault, "Evidence/acme/log.md", text), "missing_evidence_heading"
    )
    assert len(found) == 1 and found[0]["level"] == "warning"


def test_evidence_missing_source_is_an_error(open_vault: Vault):
    text = "# Evidence (append-only)\n- 2026-07-10 — claim without source\n"
    found = _by_code(lint_text(open_vault, "Evidence/acme/log.md", text), "missing_source")
    assert len(found) == 1 and found[0]["level"] == "error" and found[0]["line"] == 2

    text = "# Evidence (append-only)\n- 2026-07-10 — claim — Source: hallway chat\n"
    found = _by_code(lint_text(open_vault, "Evidence/acme/log.md", text), "missing_source")
    assert len(found) == 1 and found[0]["level"] == "error"

    text = "# Evidence (append-only)\n- 2026-07-10 — claim — Source: [notes](Kickoff.md)\n"
    assert _by_code(lint_text(open_vault, "Evidence/acme/log.md", text), "missing_source") == []


# ------------------------------------------------------------- Synthesis ---


def test_area_history_requires_dated_events_and_keeps_link_checks(open_vault: Vault):
    rel = "Synthesis/acme/history.md"
    event = "## 2026-12-24 · Answer — acme/item\n\n^answer-123\n"
    text = event + "\n" * (open_vault.config.lint["synthesis_cap"] + 1)
    assert lint_text(open_vault, rel, text) == []
    assert _by_code(lint_text(open_vault, rel, "## Undated\n"), "disallowed_section")
    assert _by_code(lint_text(open_vault, rel, event + "[[missing]]"), "unresolved_link")
    for path in ("Synthesis/acme.md", "Synthesis/acme/other/history.md", "Synthesis/Direction/history.md"):
        assert _by_code(lint_text(open_vault, path, event), "disallowed_section")


def test_synthesis_missing_synthesized_is_an_error(open_vault: Vault):
    found = _by_code(
        lint_text(open_vault, "Synthesis/acme.md", "# Acme\n\nNo stamp.\n"),
        "missing_synthesized",
    )
    assert len(found) == 1 and found[0]["level"] == "error"


def test_synthesis_over_cap_is_an_error(open_vault: Vault):
    text = "---\narea: acme\nsynthesized: 2026-07-20\n---\n# Acme\n" + "line\n" * 130
    found = _by_code(lint_text(open_vault, "Synthesis/acme.md", text), "synthesis_over_cap")
    assert len(found) == 1 and found[0]["level"] == "error"


def test_synthesis_disallowed_section_is_an_error(open_vault: Vault):
    text = "---\narea: acme\nsynthesized: 2026-07-20\n---\n# Acme\n\n## Roadmap\n"
    found = _by_code(lint_text(open_vault, "Synthesis/acme.md", text), "disallowed_section")
    assert len(found) == 1 and found[0]["level"] == "error"


def test_synthesis_no_evidence_link_is_a_warning(vault: Path, open_vault: Vault):
    text = "---\narea: acme\nsynthesized: 2026-07-20\n---\n# Acme\n\n## People\n\nNo links.\n"
    found = _by_code(lint_text(open_vault, "Synthesis/acme.md", text), "no_evidence_link")
    assert len(found) == 1 and found[0]["level"] == "warning"

    _write(vault, "Evidence/acme/log.md", EVIDENCE_LOG)
    _write(vault, "Sources/Meetings/acme/Kickoff.md", KICKOFF)
    linked = text.replace("No links.", "Backed by [[log]].")
    assert _by_code(lint_text(open_vault, "Synthesis/acme.md", linked), "no_evidence_link") == []


def test_decision_missing_decide_by_is_an_error(open_vault: Vault):
    text = (
        "---\narea: acme\nopened: 2026-07-01\nstatus: open\n---\n"
        "# Bet\n## Frame\n- x\n## Acceptance test\n- 2026-07-20 — buyer shares it\n"
    )
    found = _by_code(
        lint_text(open_vault, "Synthesis/acme/decisions/bet.md", text), "missing_decide_by"
    )
    assert len(found) == 1 and found[0]["level"] == "error"


def test_decision_invalid_status_is_an_error(open_vault: Vault):
    text = (
        "---\narea: acme\nopened: 2026-07-01\ndecide-by: 2026-08-15\nstatus: wat\n---\n"
        "# Bet\n## Frame\n- x\n## Acceptance test\n- 2026-07-20 — ok\n"
    )
    found = _by_code(
        lint_text(open_vault, "Synthesis/acme/decisions/bet.md", text), "invalid_status"
    )
    assert len(found) == 1 and found[0]["level"] == "error"


def test_decision_missing_acceptance_test_is_an_error(open_vault: Vault):
    text = (
        "---\narea: acme\nopened: 2026-07-01\ndecide-by: 2026-08-15\nstatus: open\n---\n"
        "# Bet\n## Frame\n- x\n"
    )
    found = _by_code(
        lint_text(open_vault, "Synthesis/acme/decisions/bet.md", text),
        "missing_acceptance_test",
    )
    assert len(found) == 1 and found[0]["level"] == "error"


def test_decision_undated_acceptance_test_is_an_error(open_vault: Vault):
    text = (
        "---\narea: acme\nopened: 2026-07-01\ndecide-by: 2026-08-15\nstatus: open\n---\n"
        "# Bet\n## Frame\n- x\n## Acceptance test\nNo date here\n"
    )
    found = _by_code(
        lint_text(open_vault, "Synthesis/acme/decisions/bet.md", text),
        "undated_acceptance_test",
    )
    assert len(found) == 1 and found[0]["level"] == "error"


@pytest.mark.parametrize("parent", ["decisions", "stances"])
def test_decision_schema_applies_to_decisions_and_stances(open_vault: Vault, parent: str):
    rel = f"Synthesis/acme/{parent}/bet.md"
    valid = (
        "---\narea: acme\nopened: 2026-07-01\ndecide-by: 2026-08-15\nstatus: open\n---\n"
        "# Bet\n## Frame\n- x\n## Acceptance test\n- 2026-07-20 — buyer shares it\n"
    )
    assert lint_text(open_vault, rel, valid) == []

    invalid = (
        "---\narea: acme\nopened: 2026-07-01\nstatus: wat\n---\n"
        "# Bet\n## Frame\n- x\n"
    )
    issues = lint_text(open_vault, rel, invalid)
    for code in ("missing_decide_by", "invalid_status", "missing_acceptance_test"):
        found = _by_code(issues, code)
        assert len(found) == 1 and found[0]["level"] == "error", code
    # Stance/decision pages must not fall through to the area schema.
    assert _by_code(issues, "missing_synthesized") == []


def test_stance_keeps_shared_link_validation(open_vault: Vault):
    text = (
        "---\narea: acme\nopened: 2026-07-01\ndecide-by: 2026-08-15\nstatus: open\n---\n"
        "# Bet\n## Acceptance test\n- 2026-07-20 — see [[missing]]\n"
    )
    found = _by_code(
        lint_text(open_vault, "Synthesis/acme/stances/bet.md", text), "unresolved_link"
    )
    assert len(found) == 1 and found[0]["level"] == "warning"


def test_ordinary_unstamped_area_page_still_fails(open_vault: Vault):
    found = _by_code(
        lint_text(open_vault, "Synthesis/acme/other.md", "# Other\n\nNo stamp.\n"),
        "missing_synthesized",
    )
    assert len(found) == 1 and found[0]["level"] == "error"


def test_decision_clean_and_people_reads_are_light(open_vault: Vault):
    text = (
        "---\narea: acme\nopened: 2026-07-01\ndecide-by: 2026-08-15\nstatus: open\n---\n"
        "# Bet\n## Frame\n- x\n## Acceptance test\n- 2026-07-20 — buyer shares it\n"
    )
    assert lint_text(open_vault, "Synthesis/acme/decisions/bet.md", text) == []
    assert lint_text(open_vault, "Synthesis/acme/people/teammate.md", "# Teammate\nfree-form read\n") == []
    assert (
        lint_text(open_vault, "Synthesis/acme/partners/AcmeCorp.md", "# AcmeCorp\npartner prose\n")
        == []
    )


# ------------------------------------------------------------- Direction ---


def test_direction_disallowed_section_is_an_error(open_vault: Vault):
    text = (
        "---\narea: acme\ndirection_updated: 2026-07-01\n---\n# D\n\n"
        "## Purpose\n\nx\n\n## Objectives\n\nnope\n"
    )
    found = _by_code(
        lint_text(open_vault, "Synthesis/Direction/acme.md", text), "disallowed_section"
    )
    assert len(found) == 1 and found[0]["level"] == "error"


def test_direction_bad_item_is_an_error(open_vault: Vault):
    text = (
        "---\narea: acme\ndirection_updated: 2026-07-01\n---\n# D\n"
        "## Purpose\np\n## Principles\n- an unshaped item\n## Standards\n"
    )
    found = _by_code(
        lint_text(open_vault, "Synthesis/Direction/acme.md", text), "bad_direction_item"
    )
    assert len(found) == 1 and found[0]["level"] == "error"


def test_direction_cap_comes_from_config(vault: Path):
    _write(vault, "Synthesis/Direction/acme.md", DIRECTION_ACME)
    capped = _set_lint_caps(vault, direction_cap=5)
    report = lint_paths(capped, ["Synthesis/Direction/acme.md"])
    found = _by_code(report["errors"], "direction_over_cap")
    assert len(found) == 1
    assert not report["ok"]


def test_direction_missing_updated_is_a_warning(open_vault: Vault):
    text = "---\narea: acme\n---\n# D\n\n## Purpose\n\nx\n"
    found = _by_code(
        lint_text(open_vault, "Synthesis/Direction/acme.md", text),
        "missing_direction_updated",
    )
    assert len(found) == 1 and found[0]["level"] == "warning"


def test_lens_missing_section_is_an_error(open_vault: Vault):
    found = _by_code(
        lint_text(open_vault, "Synthesis/Direction/Lenses/foo.md", "# Lens\n## Process\nsteps\n"),
        "missing_section",
    )
    assert len(found) == 2 and all(i["level"] == "error" for i in found)


def test_lens_over_cap_is_an_error(open_vault: Vault):
    text = "# Lens\n## When to run this\nt\n## Process\nsteps\n## Failure-mode guards\ng\n" + "x\n" * 220
    found = _by_code(
        lint_text(open_vault, "Synthesis/Direction/Lenses/foo.md", text), "lens_over_cap"
    )
    assert len(found) == 1 and found[0]["level"] == "error"


# ------------------------------------------------------------ Objectives ---


def test_objectives_over_cap_is_an_error(vault: Path):
    first = "### [WIG] Ship the pilot\n" + OBJECTIVE_FIELDS
    second = "### Another push\n" + OBJECTIVE_FIELDS
    _write(vault, "Evidence/acme/log.md", EVIDENCE_LOG)
    _write(vault, "Sources/Meetings/acme/Kickoff.md", KICKOFF)
    _write(vault, "Synthesis/Objectives.md", _objectives_md(first, second))
    capped = _set_lint_caps(vault, objectives_cap=1)
    report = lint_paths(capped, ["Synthesis/Objectives.md"])
    found = _by_code(report["errors"], "objectives_over_cap")
    assert len(found) == 1


def test_objectives_wig_count_is_an_error(open_vault: Vault):
    body = "### Ship the pilot\n" + OBJECTIVE_FIELDS
    found = _by_code(
        lint_text(open_vault, "Synthesis/Objectives.md", _objectives_md(body)), "wig_count"
    )
    assert len(found) == 1 and found[0]["level"] == "error"

    two = "### [WIG] One\n" + OBJECTIVE_FIELDS + "### [WIG] Two\n" + OBJECTIVE_FIELDS
    found = _by_code(
        lint_text(open_vault, "Synthesis/Objectives.md", _objectives_md(two)), "wig_count"
    )
    assert len(found) == 1 and found[0]["level"] == "error"


def test_objectives_missing_field_is_an_error(open_vault: Vault):
    body = "### [WIG] Ship the pilot\n" + OBJECTIVE_FIELDS.replace(
        "- **Obstacle:** review slips\n", ""
    )
    found = _by_code(
        lint_text(open_vault, "Synthesis/Objectives.md", _objectives_md(body)), "missing_field"
    )
    assert len(found) == 1 and found[0]["level"] == "error"
    assert "Obstacle" in found[0]["message"]


def test_objectives_unknown_area_is_an_error(vault: Path, open_vault: Vault):
    _write(vault, "Synthesis/Direction/acme.md", DIRECTION_ACME)
    body = "### [WIG] Ship the pilot\n" + OBJECTIVE_FIELDS.replace("acme", "nosucharea")
    found = _by_code(
        lint_text(open_vault, "Synthesis/Objectives.md", _objectives_md(body)), "unknown_area"
    )
    assert len(found) == 1 and found[0]["level"] == "error"
    assert "Synthesis/Direction/nosucharea.md" in found[0]["message"]


def test_objectives_unknown_area_without_direction_files(open_vault: Vault):
    body = "### [WIG] Ship the pilot\n" + OBJECTIVE_FIELDS
    found = _by_code(
        lint_text(open_vault, "Synthesis/Objectives.md", _objectives_md(body)), "unknown_area"
    )
    assert len(found) == 1 and found[0]["level"] == "error"


def test_objectives_missing_evidence_path_is_an_error(open_vault: Vault):
    body = "### [WIG] Ship the pilot\n" + OBJECTIVE_FIELDS.replace(
        "Evidence/acme/log.md", "Evidence/acme/NOPE.md"
    )
    found = _by_code(
        lint_text(open_vault, "Synthesis/Objectives.md", _objectives_md(body)),
        "missing_evidence_path",
    )
    assert len(found) == 1 and found[0]["level"] == "error"


# ----------------------------------------- Synthesis evidence logs (NOT-706) ---

EVIDENCE_LOG_SHAPE = (
    "# Retired objectives (append-only)\n"
    "\n"
    "*Append-only: retire an objective by appending one line; never edit history.*\n"
    "\n"
    "<!-- - YYYY-MM-DD — <title> — **Outcome:** <outcome> — Area: <area>, opened YYYY-MM-DD -->\n"
    "\n"
    "- 2026-11-01 — Ship the pilot — **Outcome:** shipped to three buyers"
    " — Area: acme, opened 2026-07-01\n"
)


def test_objectives_evidence_log_has_no_area_summary_errors(vault: Path, open_vault: Vault):
    _write(vault, "Synthesis/Objectives.evidence.md", EVIDENCE_LOG_SHAPE)
    report = lint_paths(open_vault, ["Synthesis/Objectives.evidence.md"])
    assert report["errors"] == []
    assert report["ok"]
    for code in ("missing_synthesized", "synthesis_over_cap", "disallowed_section"):
        assert _by_code(report["errors"], code) == []


def test_objectives_evidence_log_over_synthesis_cap_has_no_errors(open_vault: Vault):
    retirements = "".join(
        f"- 2026-10-{(n % 28) + 1:02d} — Retired push {n} — **Outcome:** superseded"
        " — Area: acme, opened 2026-07-01\n"
        for n in range(130)
    )
    text = EVIDENCE_LOG_SHAPE + retirements
    assert len(text.splitlines()) > 120  # default synthesis_cap
    issues = lint_text(open_vault, "Synthesis/Objectives.evidence.md", text)
    assert [i for i in issues if i["level"] == "error"] == []


@pytest.mark.parametrize(
    "rel",
    ["Synthesis/kite/Notes.evidence.md", "Synthesis/Direction/kite.evidence.md"],
)
def test_nested_synthesis_evidence_logs_skip_schema_rules(open_vault: Vault, rel: str):
    # No frontmatter, a section no schema allows here, and an unshaped item:
    # an area summary would report missing_synthesized/disallowed_section and
    # a direction note bad_direction_item.
    text = "# Kite notes (append-only)\n\n## Principles\n\n- an unshaped item\n"
    issues = lint_text(open_vault, rel, text)
    assert [i for i in issues if i["level"] == "error"] == []
    for code in ("missing_synthesized", "disallowed_section", "bad_direction_item"):
        assert _by_code(issues, code) == []


def test_synthesis_evidence_log_link_checks_still_apply(open_vault: Vault):
    text = EVIDENCE_LOG_SHAPE + "\nSee [[Nope]] for context.\n"
    found = _by_code(
        lint_text(open_vault, "Synthesis/Objectives.evidence.md", text), "unresolved_link"
    )
    assert len(found) == 1 and found[0]["level"] == "warning"


# ----------------------------------------------------------------- Links ---


def test_unresolved_wikilink_warns_and_exits_zero(vault: Path, open_vault: Vault):
    _write(
        vault,
        "Evidence/acme/log.md",
        "# Evidence (append-only)\n- 2026-07-10 — claim — Source: [[Nope]]\n",
    )
    report = lint_paths(open_vault, ["Evidence/acme/log.md"])
    found = _by_code(report["warnings"], "unresolved_link")
    assert len(found) == 1 and found[0]["line"] == 2
    assert report["errors"] == [] and report["ok"]
    assert main(["--root", str(vault), "lint", "Evidence/acme/log.md"]) == 0


def test_unresolved_markdown_link_is_a_warning(open_vault: Vault):
    text = "---\narea: acme\nsynthesized: 2026-07-20\n---\n# Acme\n\nSee [dead](nope.md).\n"
    found = _by_code(lint_text(open_vault, "Synthesis/acme.md", text), "unresolved_link")
    assert len(found) == 1 and found[0]["level"] == "warning"


def test_chat_transcripts_skip_unresolved_link(vault: Path, open_vault: Vault):
    chat = (
        "---\narea: acme\ncreated: 2026-07-01\ntitle: Chat\n---\n"
        "\n# Chat\n\nSee [[Nope]].\n"
    )
    assert (
        _by_code(lint_text(open_vault, "Sources/Chats/openai/chat1.md", chat), "unresolved_link")
        == []
    )
    note = "---\narea: acme\nsynthesized: 2026-07-20\n---\n# Acme\n\nSee [[Nope]].\n"
    found = _by_code(lint_text(open_vault, "Synthesis/acme.md", note), "unresolved_link")
    assert len(found) == 1 and found[0]["level"] == "warning"
    # Every other check still applies to chat files.
    bare = "# Chat\n\nSee [[Nope]].\n"
    issues = lint_text(open_vault, "Sources/Chats/openai/chat1.md", bare)
    assert _by_code(issues, "missing_frontmatter")
    assert _by_code(issues, "unresolved_link") == []

    _write(vault, "Sources/Chats/openai/chat1.md", chat)
    _write(vault, "Synthesis/acme.md", note)
    report = lint_paths(open_vault)
    found = _by_code([*report["errors"], *report["warnings"]], "unresolved_link")
    assert {i["path"] for i in found} == {"Synthesis/acme.md"}


def test_link_resolution_forms(vault: Path, open_vault: Vault):
    _write(vault, "Evidence/acme/log.md", EVIDENCE_LOG)
    _write(vault, "Sources/Meetings/acme/Kickoff.md", KICKOFF)
    text = (
        "---\narea: acme\nsynthesized: 2026-07-20\n---\n# Acme\n\n"
        "Base [[log]] path [[Evidence/acme/log]] ext [[Evidence/acme/log.md]] "
        "alias [[log#sec|Alias]] rel [r](../Evidence/acme/log.md) "
        "root [v](Evidence/acme/log.md) ext [e](https://example.com/x) "
        "anchor [a](#sec) mail [m](mailto:a@example.com).\n\n"
        "```markdown\n[[Nope]] [dead](nope.md)\n```\n\n"
        "Inline `[[Nope]]` and <!-- [[Nope]] --> are inert.\n"
    )
    assert _by_code(lint_text(open_vault, "Synthesis/acme.md", text), "unresolved_link") == []


def test_ambiguous_basename_warns_unresolved(vault: Path, open_vault: Vault):
    _write(vault, "Evidence/acme/log.md", EVIDENCE_LOG)
    _write(vault, "Evidence/other/log.md", EVIDENCE_LOG)
    _write(vault, "Sources/Meetings/acme/Kickoff.md", KICKOFF)
    text = "---\narea: acme\nsynthesized: 2026-07-20\n---\n# Acme\n\nSee [[log]].\n"
    found = _by_code(lint_text(open_vault, "Synthesis/acme.md", text), "unresolved_link")
    assert len(found) == 1 and found[0]["level"] == "warning"


def test_lint_text_resolves_path_qualified_self_links(vault: Path, open_vault: Vault):
    text = (
        "---\narea: acme\nsynthesized: 2026-07-20\n---\n"
        "# Acme\n\nSelf [[Synthesis/acme]] and [self](acme.md).\n"
    )
    before = lint_text(open_vault, "Synthesis/acme.md", text)
    assert _by_code(before, "unresolved_link") == []
    assert not (vault / "Synthesis" / "acme.md").exists()

    _write(vault, "Synthesis/acme.md", text)
    report = lint_paths(open_vault, ["Synthesis/acme.md"])
    after = sorted([*report["errors"], *report["warnings"]], key=_issue_key)
    assert sorted(before, key=_issue_key) == after


# ---------------------------------------------------------------- Legacy ---


def test_legacy_paths_warn(vault: Path, open_vault: Vault):
    _write(vault, "Memory/old.md", "# Old\n")
    _write(vault, "Direction/acme.md", "# Old direction\n")
    _write(vault, "Objectives.md", "# Old objectives\n")
    report = lint_paths(open_vault)
    found = _by_code(report["warnings"], "legacy_path")
    assert {i["path"] for i in found} == {
        "Memory/old.md",
        "Direction/acme.md",
        "Objectives.md",
    }
    assert report["errors"] == [] and report["ok"]


def test_rules_read_new_layout_paths(vault: Path, open_vault: Vault):
    garbage_objectives = _objectives_md("### One\n- **Area:** acme\n", "### Two\n- **Area:** acme\n")
    _write(vault, "Objectives.md", garbage_objectives)
    _write(
        vault,
        "Direction/acme.md",
        "---\narea: acme\n---\n# D\n\n## Objectives\n\nnope\n",
    )
    report = lint_paths(open_vault, ["Objectives.md", "Direction/acme.md"])
    codes = {i["code"] for i in (*report["errors"], *report["warnings"])}
    assert codes == {"legacy_path"}

    live = lint_text(open_vault, "Synthesis/Objectives.md", garbage_objectives)
    assert _by_code(live, "wig_count")
    assert _by_code(live, "missing_field")


# ------------------------------------------------------------ Write gate ---


def test_lint_text_matches_disk_and_writes_nothing(vault: Path, open_vault: Vault):
    text = "---\narea: acme\n---\n# Acme\n\nSee [[Nope]] and [dead](gone.md).\n"
    before = lint_text(open_vault, "Synthesis/acme.md", text)
    assert not (vault / "Synthesis" / "acme.md").exists()

    _write(vault, "Synthesis/acme.md", text)
    report = lint_paths(open_vault, ["Synthesis/acme.md"])
    after = sorted([*report["errors"], *report["warnings"]], key=_issue_key)
    assert sorted(before, key=_issue_key) == after
    assert _by_code(before, "missing_synthesized")


# ----------------------------------------------------------------- Skips ---


def test_skips_readme_index_dotfiles_and_metadata(vault: Path, open_vault: Vault):
    bad = "- undated bullet\nstray prose\n"
    _write(vault, "Evidence/README.md", bad)
    _write(vault, "Synthesis/index.md", bad)
    _write(vault, "Evidence/.hidden.md", bad)
    _write(vault, "Metadata/review/2026-W30.md", bad)
    report = lint_paths(open_vault)
    assert report["errors"] == [] and report["warnings"] == []
    assert report["checked"] == 1  # only the template Synthesis/Objectives.md


# ------------------------------------------------------------------ Area ---


def test_area_filter_limits_sweep(vault: Path, open_vault: Vault):
    bad = "# Evidence (append-only)\n- undated bullet\n"
    _write(vault, "Evidence/acme/bad.md", bad)
    _write(vault, "Evidence/other/bad.md", bad)
    acme = lint_paths(open_vault, area="acme")
    assert {i["path"] for i in acme["errors"]} == {"Evidence/acme/bad.md"}
    other = lint_paths(open_vault, area="other")
    assert {i["path"] for i in other["errors"]} == {"Evidence/other/bad.md"}
    assert len(lint_paths(open_vault)["errors"]) == 2


# ------------------------------------------------------------------- CLI ---


def test_clean_vault_exits_zero(vault: Path, open_vault: Vault):
    _build_clean_vault(vault)
    report = lint_paths(open_vault)
    assert report["errors"] == []
    assert report["ok"] and report["checked"] == 5
    assert main(["--root", str(vault), "lint"]) == 0


def test_cli_reports_errors_as_json(vault: Path, capsys):
    _write(vault, "Evidence/acme/log.md", "# Evidence (append-only)\n- 2026-07-10 — claim\n")
    assert main(["--root", str(vault), "--json", "lint", "Evidence/acme/log.md"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["checked"] == 1
    assert _by_code(payload["errors"], "missing_source")


def test_cli_rejects_outside_and_missing_paths(vault: Path):
    assert main(["--root", str(vault), "lint", "../escape.md"]) == 2
    assert main(["--root", str(vault), "lint", "Evidence/nope.md"]) == 2


# ------------------------------------------------- Engine artefacts (NOT-715) ---


@pytest.mark.parametrize(
    ("seed", "expected"),
    [
        ("scripts/x.py", "scripts/"),
        (".cursor/rules/a.mdc", ".cursor/rules/"),
        (".cursor/skills/my-skill/SKILL.md", ".cursor/skills/"),
        (".cursor/templates/t.md", ".cursor/templates/"),
        ("requirements.txt", "requirements.txt"),
        (".env.example", ".env.example"),
        ("docs/SETUP.md", "docs/"),
        ("docs/UPDATING.md", "docs/"),
        ("docs/MEMORY_MODEL.md", "docs/"),
        ("docs/OBJECTIVES.md", "docs/"),
        ("docs/DESIGN.md", "docs/"),
    ],
)
def test_engine_artifact_in_vault_warns_per_kind(
    vault: Path, open_vault: Vault, seed: str, expected: str
):
    _write(vault, seed, "# artefact\n")
    report = lint_paths(open_vault)
    found = _by_code(report["warnings"], "engine_artifact_in_vault")
    assert len(found) == 1
    issue = found[0]
    assert issue["path"] == expected
    assert issue["level"] == "warning"
    assert issue["line"] is None
    assert "engine artefact" in issue["message"]
    assert "not-so-fat/lexicon" in issue["message"]
    assert "remove it from the vault" in issue["message"]
    assert "git history keeps it" in issue["message"]


def test_engine_artifact_in_vault_ignores_non_artefacts(vault: Path, open_vault: Vault):
    _write(vault, "docs/notes.md", "# Notes\n")
    _write(vault, "scripts/notes.txt", "not python\n")
    _write(vault, "Templates/x.md", "# Template\n")
    _write(vault, ".obsidian/app.json", "{}\n")
    _write(vault, ".cursor/mcp.json", "{}\n")
    _write(vault, "README.md", "# Vault\n")
    _write(vault, ".gitignore", "*.pyc\n")
    _write(vault, ".gitattributes", "* text=auto\n")
    assert (vault / ".lexicon.toml").is_file()  # vault config is not an artefact
    report = lint_paths(open_vault)
    assert _by_code([*report["errors"], *report["warnings"]], "engine_artifact_in_vault") == []


def test_engine_artifact_in_vault_is_warning_only(vault: Path, open_vault: Vault):
    _write(vault, "Evidence/acme/log.md", "# Evidence (append-only)\n- undated bullet\n")
    before = lint_paths(open_vault)
    assert before["errors"] and not before["ok"]
    before_exit = main(["--root", str(vault), "lint"])
    # Non-.md artefacts only: a docs/ artefact is itself a linted note, so it
    # legitimately grows `checked` via the pre-existing *.md sweep.
    seeds = ["scripts/x.py", ".cursor/rules/a.mdc", "requirements.txt", ".env.example"]
    for seed in seeds:
        _write(vault, seed, "# artefact\n")
    after = lint_paths(open_vault)
    assert after["ok"] == before["ok"]
    assert after["errors"] == before["errors"]
    assert after["checked"] == before["checked"]
    assert main(["--root", str(vault), "lint"]) == before_exit
    new_warnings = [w for w in after["warnings"] if w not in before["warnings"]]
    assert len(new_warnings) == len(seeds)
    assert all(w["code"] == "engine_artifact_in_vault" for w in new_warnings)
    assert after["warnings"] == sorted(after["warnings"], key=_issue_key)


def test_engine_artifact_in_vault_skipped_for_explicit_paths(vault: Path, open_vault: Vault):
    for seed in ("scripts/x.py", ".cursor/rules/a.mdc", "docs/SETUP.md"):
        _write(vault, seed, "# artefact\n")
    assert _by_code(lint_paths(open_vault)["warnings"], "engine_artifact_in_vault")
    # Whole-vault lint with an area filter still reports vault-root artefacts.
    assert _by_code(lint_paths(open_vault, area="acme")["warnings"], "engine_artifact_in_vault")
    for rels in (["Sources"], ["docs/SETUP.md"]):
        report = lint_paths(open_vault, rels)
        assert _by_code([*report["errors"], *report["warnings"]], "engine_artifact_in_vault") == []
