"""Errors raised by the package-tracker plugin."""

from __future__ import annotations


class ParcelError(RuntimeError):
    """An expected, model-safe failure with a stable ``reason`` code."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        carrier: str | None = None,
        provider: str | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.carrier = carrier
        self.provider = provider
