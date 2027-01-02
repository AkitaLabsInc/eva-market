"""CLI for ``eva vision-sidecar status|describe|detect``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import VisionError, describe, detect, status

ROOT_HELP = (
    "Usage: eva vision-sidecar status [--json]\n"
    "       eva vision-sidecar describe IMAGE [--prompt TEXT] [--model MODEL] [--json]\n"
    "       eva vision-sidecar detect IMAGE [--model-id MODEL_ID] [--json]\n"
    "\n"
    "Images may be local paths or http(s) URLs. Keys come from plugin settings "
    "(openrouter_api_key, roboflow_api_key) or OPENROUTER_API_KEY / ROBOFLOW_API_KEY. "
    "Send frames only with authorization; never auto-act on low confidence."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("vision-sidecar", "Hosted vision helpers for camera/object pipelines")
    def vision_sidecar_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "vision-sidecar status",
        "Show configured OpenRouter and Roboflow backends",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def vision_sidecar_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except VisionError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        backends = result["backends"]
        openrouter = (
            f"openrouter={'configured' if backends['openrouter']['configured'] else 'not configured'}"
            f" ({backends['openrouter']['model']})"
        )
        roboflow = (
            f"roboflow={'configured' if backends['roboflow']['configured'] else 'not configured'}"
        )
        if backends["roboflow"].get("model_id"):
            roboflow += f" ({backends['roboflow']['model_id']})"
        return CliResult(f"Vision sidecar: {openrouter} · {roboflow}")

    @plugin.cli_command(
        "vision-sidecar describe",
        "Describe an image with an OpenRouter vision model",
        arguments=(
            CliArgument("image", help="Local image path or http(s) image URL"),
            CliArgument("--prompt", help="Optional instruction for the vision model"),
            CliArgument("--model", help="OpenRouter model id override"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def vision_sidecar_describe_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = describe(
                ctx.services,
                str(args.get("image") or ""),
                args.get("prompt"),
                args.get("model"),
            )
        except VisionError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        confidence = result["confidence"]
        confidence_text = "unknown" if confidence is None else str(confidence)
        if result["low_confidence"]:
            confidence_text += " (low — do not auto-act)"
        hazards = ", ".join(result["hazards"]) if result["hazards"] else "none reported"
        return CliResult(
            "\n".join(
                [
                    f"Observation: {result['observation'] or '—'}",
                    f"Confidence: {confidence_text}",
                    f"Hazards: {hazards}",
                    f"Recommended action: {result['recommended_action'] or '—'}",
                ]
            )
        )

    @plugin.cli_command(
        "vision-sidecar detect",
        "Detect objects in an image with Roboflow hosted inference",
        arguments=(
            CliArgument("image", help="Local image path or http(s) image URL"),
            CliArgument("--model-id", help="Roboflow model id override (project/version)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def vision_sidecar_detect_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = detect(
                ctx.services,
                str(args.get("image") or ""),
                args.get("model_id"),
            )
        except VisionError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        if not result["detections"]:
            return CliResult(f"No detections ({result['model_id']}, {result['bbox_format']}).")
        lines = [f"{result['count']} detection(s) ({result['model_id']}, {result['bbox_format']}):"]
        for item in result["detections"]:
            bbox = ", ".join(f"{value:.3f}" if isinstance(value, float) else str(value) for value in item["bbox"])
            lines.append(f"  {item['label']} {item['confidence']:.3f} bbox [{bbox}]")
        return CliResult("\n".join(lines))
