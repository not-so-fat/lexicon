"""Per-change-type approval policy from ``.lexicon.toml``."""

from __future__ import annotations

from lexicon.config import Config

AUTO_APPROVE = "auto_approve"
REQUIRE_APPROVAL = "require_approval"


def policy_for(config: Config, change_type: str) -> str:
    """Return the policy for a change type (omitted types require approval)."""
    return config.approval.get(change_type, REQUIRE_APPROVAL)
