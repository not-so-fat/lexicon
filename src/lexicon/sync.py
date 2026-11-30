"""Git sync post-write hook (stub: replaced by the sync ticket)."""

from __future__ import annotations


def post_write(vault, changed, message):
    """Commit and sync after engine writes. Stub: reports skipped."""
    return {"status": "skipped", "reason": "not_implemented"}
