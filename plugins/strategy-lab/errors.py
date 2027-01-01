"""Exceptions shared by Strategy Lab modules.

``StrategyError`` carries a machine-readable ``reason`` that tool handlers map into
``ToolError(..., {"reason": ...})`` and CLI handlers print as the failure line.
"""

from __future__ import annotations


class StrategyError(Exception):
    """An expected failure with a stable reason code.

    Reasons used across the plugin: ``invalid_arguments``, ``invalid_strategy``,
    ``unknown_strategy``, ``not_found``, ``already_exists``, ``no_data``,
    ``data_unavailable``, ``read_denied``, ``storage_unavailable``,
    ``grid_too_large``, ``too_many_windows`` and ``error``.
    """

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason
