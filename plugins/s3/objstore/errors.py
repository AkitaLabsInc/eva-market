"""Failure kinds raised by the object-store layer, before they become tool errors."""

from __future__ import annotations


class IncompleteSettings(RuntimeError):
    """The bucket name or one of the two access keys was not configured."""


class PolicyBlocked(PermissionError):
    """Eva's read or write policy refused a local path."""


class NeedsConfirmation(ValueError):
    """A deletion was asked for without confirm=true."""


class UnsafePath(ValueError):
    """A key or a prefix would escape the restore directory, or widen a delete."""


class StoreFailure(RuntimeError):
    """The configured store answered a request with an error status."""

    def __init__(self, message: str, *, status: int | None = None, code: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code
