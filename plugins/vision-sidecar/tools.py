"""Parameter models and handlers for the vision-sidecar plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    VisionError,
    describe as _describe,
    detect as _detect,
    status as _status,
)


class DescribeParams(ToolParams):
    image: str = Field(
        description=(
            "Local image file path (.jpg, .jpeg, .png, .webp, .gif, .bmp; capped by "
            "max_image_bytes) or an http(s) image URL."
        )
    )
    prompt: str | None = Field(
        default=None,
        description=(
            "Optional instruction for the vision model. The default asks for strict JSON "
            "{observation, confidence, hazards[], recommended_action}."
        ),
    )
    model: str | None = Field(
        default=None,
        description=(
            "Optional OpenRouter vision-capable model id; overrides the `vision_model` "
            "setting for this call."
        ),
    )


class DetectParams(ToolParams):
    image: str = Field(
        description=(
            "Local image file path or http(s) image URL to send to Roboflow hosted inference."
        )
    )
    model_id: str | None = Field(
        default=None,
        description=(
            "Optional Roboflow model id (project/version) overriding the "
            "`roboflow_model_id` setting."
        ),
    )


def _error(exc: VisionError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Vision {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except VisionError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_describe(services: Services, args: DescribeParams) -> Any:
    try:
        return _describe(services, args.image, args.prompt, args.model)
    except VisionError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("describe", exc)


def handle_detect(services: Services, args: DetectParams) -> Any:
    try:
        return _detect(services, args.image, args.model_id)
    except VisionError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("detect", exc)
