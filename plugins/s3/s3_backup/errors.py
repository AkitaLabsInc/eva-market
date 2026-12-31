"""Plugin-specific errors, mapped to model-facing tool errors."""

from __future__ import annotations


class DependencyMissing(RuntimeError):
    """A required third-party Python package is not installed."""

    def __init__(self, module: str, message: str | None = None) -> None:
        self.module = module
        super().__init__(message or f"the {module!r} package is not installed")


class ConfigurationError(RuntimeError):
    """The S3 configuration (bucket or credentials) is incomplete."""


class PolicyRefusal(PermissionError):
    """Eva's read/write policy refused a local path."""


class ConfirmationError(ValueError):
    """A destructive operation was requested without confirm=true."""


class SafetyRefusal(ValueError):
    """An operation was refused by a path-safety or prefix guard."""
