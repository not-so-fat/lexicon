"""Search index post-write hook (stub: replaced by the search ticket)."""

from __future__ import annotations


def post_write(vault, changed):
    """Refresh the derived index after engine writes. Stub: reports skipped."""
    return {"status": "skipped", "reason": "not_implemented"}
