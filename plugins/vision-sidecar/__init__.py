"""Vision Sidecar for Eva — hosted vision helpers for the camera/object pipeline.

Tools (toolset ``vision-sidecar``):
- ``vision_sidecar_status``  configured OpenRouter and Roboflow backends
- ``vision_describe``        OpenRouter multimodal description as strict JSON
- ``vision_detect``          Roboflow hosted object detection, normalized bboxes

CLI: ``eva vision-sidecar status | describe IMAGE | detect IMAGE``.

Images leave this machine only when a tool is called. Send frames only with
authorization, do not send faces or plates without permission, and never act
automatically on low-confidence results.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DescribeParams, DetectParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "vision-sidecar"


@plugin.tool(
    toolset=TOOLSET,
    emoji="👁️",
    summary="Show configured vision backends",
)
def vision_sidecar_status(ctx: ToolCall) -> object:
    """Return configured OpenRouter and Roboflow backends without revealing keys.

    Returns {ok, configured, configured_backends, backends, settings, privacy}.
    Each backend reports {configured, key_present, key_source, ...} where key_source is
    one of settings.<key>, env:<NAME>, secrets:<NAME> or null (never the key value).
    OpenRouter is configured when an API key is present; Roboflow requires both an API
    key and `roboflow_model_id`. `settings` echoes vision_model, timeout and image cap.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🖼️",
    summary="Describe an image with OpenRouter",
)
def vision_describe(ctx: ToolCall, args: DescribeParams) -> object:
    """Describe one image with an OpenRouter vision-capable chat model.

    `image` is either a local file path (.jpg, .jpeg, .png, .webp, .gif, .bmp; sent as a
    base64 data URL and capped by `max_image_bytes`) or an http(s) image URL (passed to
    the provider by reference). `prompt` optionally replaces the default instruction;
    `model` optionally overrides the `vision_model` setting (default
    `openai/gpt-4o-mini`; set a vision-capable OpenRouter model id).

    Returns {ok, backend, model, observation, confidence, hazards, recommended_action,
    low_confidence, image, prompt_used, provider}. `confidence` is clamped to 0-1 or
    null when the model omitted it; `low_confidence` is true when confidence is missing
    or below 0.5 — never act automatically on low-confidence output. Provider HTTP,
    auth, rate-limit and JSON-shape failures return a tool error with a reason, never a
    guessed description. Send frames only with authorization; avoid faces/plates unless
    permitted.
    """
    return _tools.handle_describe(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🎯",
    summary="Detect objects with Roboflow",
)
def vision_detect(ctx: ToolCall, args: DetectParams) -> object:
    """Detect objects in one image with Roboflow hosted inference.

    `image` is a local file path (raw base64 POST body) or an http(s) image URL (sent as
    the `image` query parameter). `model_id` optionally overrides `roboflow_model_id`
    (required either way; e.g. `project-name/1`). Uses the `roboflow_api_key` setting or
    ROBOFLOW_API_KEY environment variable.

    Returns {ok, backend, model_id, count, detections, image, bbox_format,
    image_source, provider}. Each detection is {label, confidence, bbox}: Roboflow's
    centre x/y is converted to a top-left [x, y, width, height] bbox, normalized 0-1
    when the response publishes image dimensions (`xywh_normalized_top_left`) and raw
    pixels otherwise (`xywh_pixels_top_left`). Detections are sorted by confidence
    (max 300). Auth, model, provider and response failures return a tool error with a
    reason; provider messages are reported honestly and never include the key. Send
    frames only with authorization; avoid faces/plates unless permitted.
    """
    return _tools.handle_detect(ctx.services, args)


__all__ = [
    "DescribeParams",
    "DetectParams",
    "TOOLSET",
    "plugin",
    "vision_describe",
    "vision_detect",
    "vision_sidecar_status",
]
