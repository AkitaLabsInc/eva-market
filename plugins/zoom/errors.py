"""Error type shared by the Zoom plugin's auth, client, cache and service layers."""

from __future__ import annotations


class ZoomError(RuntimeError):
    """An expected Zoom failure with a stable reason code for tool details."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "api_error",
        status: int | None = None,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.retry_after_seconds = retry_after_seconds
