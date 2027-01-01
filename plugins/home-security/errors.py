"""Home Security errors with stable, model-readable reasons."""

from __future__ import annotations

from typing import Any

from hermes_sdk import ToolError


class HomeSecurityError(Exception):
    """An expected failure: a message for the operator and a stable reason code.

    Details are kept scalar because ToolError.details accepts str/int/float/bool/None.
    Messages never contain user codes, bearer tokens or webhook URLs.
    """

    def __init__(self, message: str, reason: str = "error", **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason
        self.details = details

    def to_tool_error(self) -> ToolError:
        payload: dict[str, Any] = {"reason": self.reason}
        for key, value in self.details.items():
            if isinstance(value, (str, int, float, bool)) or value is None:
                payload[str(key)] = value
            else:
                payload[str(key)] = str(value)
        return ToolError(self.message, payload)