"""Error type shared by the whatsapp-tools modules."""

from __future__ import annotations

__all__ = ["WhatsAppError"]


class WhatsAppError(Exception):
    """An expected failure with a stable machine-readable ``reason``.

    Tool handlers map this to ``ToolError(str(exc), {"reason": exc.reason})``;
    CLI handlers print the message and exit with status 1.
    """

    def __init__(self, message: str, reason: str = "error") -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message