"""Error type shared by the Minutes modules.

``MinutesError.reason`` is a short machine-readable code surfaced as the
``reason`` detail of a ``ToolError`` and printed by the CLI.
"""

from __future__ import annotations

__all__ = ["MinutesError"]


class MinutesError(Exception):
    """An expected Minutes failure with a stable reason code."""

    def __init__(self, message: str, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason
