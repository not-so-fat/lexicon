"""Engine errors. Every failure the CLI reports carries a stable machine code."""

from __future__ import annotations


class LexiconError(Exception):
    """An engine failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}
