"""Core service for the vision-sidecar plugin.

Hosted vision helpers that feed Eva's camera/object pipeline:

* ``vision_describe`` — OpenRouter multimodal chat completions
  (``POST https://openrouter.ai/api/v1/chat/completions``), returning strict JSON
  ``{observation, confidence, hazards[], recommended_action}``.
* ``vision_detect`` — Roboflow hosted object detection
  (``POST https://detect.roboflow.com/{model_id}?api_key=...``), returning
  normalized detections ``{label, confidence, bbox}``.

API keys resolve from plugin settings first, then environment variables, then the
profile's declared secrets (``services.secrets``). They are never logged, included
in status output or echoed in error messages. All HTTP is standard-library
``urllib`` with fixed base URLs, an explicit timeout and a body size cap.
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Mapping

from hermes_sdk import Services

DEFAULT_TIMEOUT_SECONDS = 30
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120

MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_IMAGE_BYTES = 8 * 1024 * 1024
MIN_IMAGE_BYTES = 1024
MAX_IMAGE_BYTES_CAP = 32 * 1024 * 1024

USER_AGENT = "EvaVisionSidecar/0.1 (+https://github.com/AkitaLabsInc/eva-market)"

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
ROBOFLOW_BASE_URL = "https://detect.roboflow.com"
DEFAULT_VISION_MODEL = "openai/gpt-4o-mini"
LOW_CONFIDENCE_THRESHOLD = 0.5

MIME_BY_EXTENSION = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}

DEFAULT_PROMPT = (
    "Analyze this image for a camera/object monitoring pipeline. "
    "Return ONLY a strict JSON object with exactly these keys: "
    '{"observation": string, "confidence": number between 0 and 1, '
    '"hazards": [string, ...], "recommended_action": string}. '
    "Do not include markdown fences or any text outside the JSON object. "
    "State uncertainty honestly in the observation and confidence."
)

SYSTEM_PROMPT = (
    "You are a vision analysis sidecar for an automated camera and object pipeline. "
    "Respond with a single strict JSON object only. Never invent objects, text or hazards "
    "that are not visible. Confidence must be a number from 0 to 1. Do not take actions."
)

# Roboflow model ids look like ``project-name/1`` or ``dataset/version``.
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


class VisionError(RuntimeError):
    """One vision helper request that could not be answered."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── settings and secrets ───────────────────────────────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:  # defensive: settings unavailable in a bare unit call
        return default
    return default if value is None else value


def _setting_str(services: Services, key: str, default: str = "") -> str:
    value = _setting(services, key, default)
    return str(value).strip() if value is not None else str(default).strip()


def _setting_int(services: Services, key: str, default: int, low: int, high: int) -> int:
    raw = _setting(services, key, default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = int(default)
    return max(low, min(high, value))


def resolve_key(
    services: Services, setting_key: str, env_names: tuple[str, ...]
) -> tuple[str, str | None]:
    """Return ``(value, source)``; settings win, then env vars, then profile secrets."""
    value = _setting_str(services, setting_key, "")
    if value:
        return value, f"settings.{setting_key}"
    for env_name in env_names:
        value = os.environ.get(env_name, "").strip()
        if value:
            return value, f"env:{env_name}"
    secrets = getattr(services, "secrets", None)
    if secrets is not None:
        for env_name in env_names:
            try:
                value = str(secrets.get(env_name) or "").strip()
            except Exception:
                value = ""
            if value:
                return value, f"secrets:{env_name}"
    return "", None


# ── small helpers ──────────────────────────────────────────────────────────────


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _redact(text: str, secrets: tuple[str, ...]) -> str:
    out = str(text)
    for secret in secrets:
        if secret and secret in out:
            out = out.replace(secret, "[REDACTED]")
    return out


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text, 300)
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("code")
            if msg:
                return _clip(msg, 300)
        if isinstance(err, str) and err.strip():
            return _clip(err, 300)
        for key in ("message", "detail", "msg"):
            if data.get(key):
                return _clip(str(data.get(key)), 300)
    return _clip(text, 300)


# ── HTTP ───────────────────────────────────────────────────────────────────────


def fetch_json(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    redact: tuple[str, ...] = (),
) -> Any:
    """Send one HTTPS request and return parsed JSON, or raise :class:`VisionError`."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise VisionError("Refusing a request that is not HTTPS", reason="invalid_url")
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(
        url, data=body, headers=request_headers, method=method.upper()
    )
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(4096)
        except Exception:
            error_raw = b""
        status = int(exc.code)
        detail = _error_message(error_raw) or str(
            getattr(exc, "reason", "") or "request failed"
        )
        detail = _redact(detail, redact)
        reason = (
            "rate_limited"
            if status == 429
            else ("auth" if status in (401, 403) else "http_error")
        )
        raise VisionError(
            f"Provider request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = _redact(
            str(getattr(exc, "reason", exc) or type(exc).__name__), redact
        )
        raise VisionError(
            f"Provider request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise VisionError(
            "Provider response exceeded the size cap", reason="response_too_large"
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VisionError(
            "Provider returned invalid JSON", reason="invalid_response"
        ) from exc


# ── image preparation ──────────────────────────────────────────────────────────


def _validate_http_url(value: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError as exc:
        raise VisionError("Image URL is not valid", reason="invalid_image") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise VisionError("Image URL must be an http(s) URL", reason="invalid_image")
    if parsed.username or parsed.password:
        raise VisionError(
            "Image URL must not contain credentials", reason="invalid_image"
        )
    if len(value) > 4096:
        raise VisionError("Image URL is too long", reason="invalid_image")
    return value


def _load_local_image(location: str, max_bytes: int) -> tuple[bytes, str]:
    path = Path(location).expanduser()
    extension = path.suffix.lower()
    mime = MIME_BY_EXTENSION.get(extension)
    if not mime:
        supported = ", ".join(sorted(MIME_BY_EXTENSION))
        raise VisionError(
            f"Unsupported image type '{extension or '(none)'}'. Use one of: {supported}.",
            reason="unsupported_image_type",
        )
    try:
        if not path.exists():
            raise VisionError(
                f"Image file not found: {path.name}", reason="image_not_found"
            )
        if not path.is_file():
            raise VisionError(
                "Image path is not a regular file", reason="image_not_found"
            )
        size = path.stat().st_size
        if size <= 0:
            raise VisionError("Image file is empty", reason="image_unreadable")
        if size > max_bytes:
            raise VisionError(
                f"Image file is too large ({size} bytes; cap {max_bytes} bytes).",
                reason="image_too_large",
            )
        return path.read_bytes(), mime
    except VisionError:
        raise
    except OSError as exc:
        raise VisionError(
            f"Image file could not be read ({type(exc).__name__}).",
            reason="image_unreadable",
        ) from exc


def _prepare_image(image: str, max_bytes: int) -> dict[str, Any]:
    value = str(image or "").strip()
    if not value:
        raise VisionError(
            "image must be a local file path or an http(s) image URL",
            reason="invalid_image",
        )
    if value.lower().startswith(("http://", "https://")):
        url = _validate_http_url(value)
        return {"kind": "url", "url": url, "meta": {"kind": "url"}}
    if (
        "://" in value
        and not _WINDOWS_DRIVE_RE.match(value)
        and not value.startswith("/")
    ):
        raise VisionError(
            "Only http(s) URLs or local file paths are supported",
            reason="invalid_image",
        )
    data, mime = _load_local_image(value, max_bytes)
    return {
        "kind": "file",
        "data": data,
        "mime": mime,
        "meta": {"kind": "file", "mime": mime, "bytes": len(data)},
    }


# ── OpenRouter description ─────────────────────────────────────────────────────


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2:
            lines = lines[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            text = "\n".join(lines).strip()
    return text


def _parse_json_object(content: str) -> dict[str, Any]:
    text = _strip_fences(content)
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise VisionError(
                "Vision model did not return valid JSON", reason="invalid_model_json"
            ) from None
        try:
            value = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise VisionError(
                "Vision model did not return valid JSON", reason="invalid_model_json"
            ) from exc
    if not isinstance(value, dict):
        raise VisionError(
            "Vision model JSON must be an object", reason="invalid_model_json"
        )
    return value


def _coerce_confidence(value: Any) -> float | None:
    number = _as_float(value)
    if number is None:
        return None
    return round(max(0.0, min(1.0, number)), 4)


def _normalize_description(data: dict[str, Any]) -> dict[str, Any]:
    expected = {"observation", "confidence", "hazards", "recommended_action"}
    if not (expected & set(data.keys())):
        raise VisionError(
            "Vision model JSON is missing the expected fields",
            reason="invalid_model_json",
        )
    hazards_raw = data.get("hazards")
    hazards: list[str] = []
    if isinstance(hazards_raw, str):
        if hazards_raw.strip():
            hazards = [_clip(hazards_raw, 200)]
    elif isinstance(hazards_raw, list):
        hazards = [
            _clip(item, 200)
            for item in hazards_raw
            if str(item or "").strip()
        ][:20]
    confidence = _coerce_confidence(data.get("confidence"))
    return {
        "observation": _clip(data.get("observation"), 2000),
        "confidence": confidence,
        "hazards": hazards,
        "recommended_action": _clip(data.get("recommended_action"), 2000),
        "low_confidence": confidence is None
        or confidence < LOW_CONFIDENCE_THRESHOLD,
    }


def status(services: Services) -> dict[str, Any]:
    """Describe configured backends without revealing key values."""
    openrouter_key, openrouter_source = resolve_key(
        services, "openrouter_api_key", ("OPENROUTER_API_KEY",)
    )
    roboflow_key, roboflow_source = resolve_key(
        services, "roboflow_api_key", ("ROBOFLOW_API_KEY",)
    )
    model = _setting_str(services, "vision_model", DEFAULT_VISION_MODEL) or DEFAULT_VISION_MODEL
    model_id = _setting_str(services, "roboflow_model_id", "")
    backends = {
        "openrouter": {
            "configured": bool(openrouter_key),
            "key_present": bool(openrouter_key),
            "key_source": openrouter_source,
            "model": model,
            "default_model": DEFAULT_VISION_MODEL,
            "model_is_default": model == DEFAULT_VISION_MODEL,
        },
        "roboflow": {
            "configured": bool(roboflow_key and model_id),
            "key_present": bool(roboflow_key),
            "key_source": roboflow_source,
            "model_id": model_id or None,
        },
    }
    configured = [name for name, info in backends.items() if info["configured"]]
    return {
        "ok": True,
        "configured": bool(configured),
        "configured_backends": configured,
        "backends": backends,
        "settings": {
            "vision_model": model,
            "request_timeout_seconds": _setting_int(
                services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS,
                MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS,
            ),
            "max_image_bytes": _setting_int(
                services, "max_image_bytes", DEFAULT_MAX_IMAGE_BYTES,
                MIN_IMAGE_BYTES, MAX_IMAGE_BYTES_CAP,
            ),
        },
        "privacy": (
            "Images leave this machine only when vision_describe or vision_detect is "
            "called. Send frames only with authorization; do not send faces or plates "
            "without permission. Low-confidence results must never trigger automatic action."
        ),
    }


def describe(
    services: Services,
    image: str,
    prompt: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Ask an OpenRouter vision model to describe one image as strict JSON."""
    key, _source = resolve_key(
        services, "openrouter_api_key", ("OPENROUTER_API_KEY",)
    )
    if not key:
        raise VisionError(
            "OpenRouter API key is not configured. Set the plugin setting "
            "`openrouter_api_key` or the OPENROUTER_API_KEY environment variable.",
            reason="missing_api_key",
        )
    model_id = (model or "").strip() or _setting_str(
        services, "vision_model", DEFAULT_VISION_MODEL
    ) or DEFAULT_VISION_MODEL
    if len(model_id) > 120 or any(ord(ch) < 32 for ch in model_id):
        raise VisionError("Model id is not valid", reason="invalid_model")
    custom_prompt = (prompt or "").strip()
    prompt_text = custom_prompt or DEFAULT_PROMPT
    if len(prompt_text) > 4000:
        raise VisionError(
            "prompt is too long (max 4000 characters)", reason="invalid_prompt"
        )
    max_bytes = _setting_int(
        services, "max_image_bytes", DEFAULT_MAX_IMAGE_BYTES,
        MIN_IMAGE_BYTES, MAX_IMAGE_BYTES_CAP,
    )
    prepared = _prepare_image(image, max_bytes)
    if prepared["kind"] == "url":
        image_ref = prepared["url"]
    else:
        encoded = base64.b64encode(prepared["data"]).decode("ascii")
        image_ref = f"data:{prepared['mime']};base64,{encoded}"
    payload = {
        "model": model_id,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {"type": "image_url", "image_url": {"url": image_ref}},
                ],
            },
        ],
    }
    timeout = _setting_int(
        services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS,
        MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS,
    )
    data = fetch_json(
        "POST",
        OPENROUTER_URL,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "X-Title": "Eva Vision Sidecar",
        },
        body=json.dumps(payload).encode("utf-8"),
        timeout=timeout,
        redact=(key,),
    )
    if not isinstance(data, dict):
        raise VisionError(
            "OpenRouter returned an unexpected response", reason="invalid_response"
        )
    if data.get("error"):
        err = data["error"]
        message = err.get("message") if isinstance(err, dict) else str(err)
        message = _redact(_clip(message or "request failed", 300), (key,))
        raise VisionError(f"OpenRouter error: {message}", reason="provider_error")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise VisionError(
            "OpenRouter response did not include any choices",
            reason="invalid_response",
        )
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise VisionError(
            "OpenRouter response did not include a message",
            reason="invalid_response",
        )
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") in (None, "text")
        )
    if not isinstance(content, str) or not content.strip():
        raise VisionError(
            "OpenRouter returned an empty message", reason="invalid_response"
        )
    parsed = _normalize_description(_parse_json_object(content))
    return {
        "ok": True,
        "backend": "openrouter",
        "model": model_id,
        **parsed,
        "image": prepared["meta"],
        "prompt_used": "custom" if custom_prompt else "default",
        "provider": "OpenRouter",
    }


# ── Roboflow detection ─────────────────────────────────────────────────────────


def _validate_model_id(value: str) -> str:
    model_id = str(value or "").strip()
    if not model_id:
        raise VisionError(
            "Roboflow model id is not configured. Set the plugin setting "
            "`roboflow_model_id` (for example `project-name/1`).",
            reason="missing_model_id",
        )
    if (
        ".." in model_id
        or "//" in model_id
        or not _MODEL_ID_RE.match(model_id)
    ):
        raise VisionError("Roboflow model id is not valid", reason="invalid_model_id")
    return model_id


def detect(
    services: Services,
    image: str,
    model_id: str | None = None,
) -> dict[str, Any]:
    """Run Roboflow hosted inference and normalize detections."""
    key, _source = resolve_key(
        services, "roboflow_api_key", ("ROBOFLOW_API_KEY",)
    )
    if not key:
        raise VisionError(
            "Roboflow API key is not configured. Set the plugin setting "
            "`roboflow_api_key` or the ROBOFLOW_API_KEY environment variable.",
            reason="missing_api_key",
        )
    mid = _validate_model_id(
        (model_id or "").strip() or _setting_str(services, "roboflow_model_id", "")
    )
    max_bytes = _setting_int(
        services, "max_image_bytes", DEFAULT_MAX_IMAGE_BYTES,
        MIN_IMAGE_BYTES, MAX_IMAGE_BYTES_CAP,
    )
    prepared = _prepare_image(image, max_bytes)
    encoded_model = urllib.parse.quote(mid, safe="/")
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    }
    if prepared["kind"] == "url":
        query = urllib.parse.urlencode(
            {"api_key": key, "image": prepared["url"]}
        )
        url = f"{ROBOFLOW_BASE_URL}/{encoded_model}?{query}"
        body: bytes = b""
    else:
        query = urllib.parse.urlencode({"api_key": key})
        url = f"{ROBOFLOW_BASE_URL}/{encoded_model}?{query}"
        body = base64.b64encode(prepared["data"])
    timeout = _setting_int(
        services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS,
        MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS,
    )
    data = fetch_json(
        "POST", url, headers=headers, body=body, timeout=timeout, redact=(key,)
    )
    if not isinstance(data, dict):
        raise VisionError(
            "Roboflow returned an unexpected response", reason="invalid_response"
        )
    if data.get("error"):
        err = data["error"]
        message = err.get("message") if isinstance(err, dict) else str(err)
        message = _redact(_clip(message or "request failed", 300), (key,))
        raise VisionError(f"Roboflow error: {message}", reason="provider_error")
    predictions = data.get("predictions")
    if not isinstance(predictions, list):
        raise VisionError(
            "Roboflow response did not include predictions",
            reason="invalid_response",
        )
    image_info = data.get("image") if isinstance(data.get("image"), dict) else {}
    width = _as_float(image_info.get("width")) or 0.0
    height = _as_float(image_info.get("height")) or 0.0
    if width <= 0 or height <= 0:
        width = _as_float(data.get("image_width")) or 0.0
        height = _as_float(data.get("image_height")) or 0.0
    normalized = width > 0 and height > 0
    detections: list[dict[str, Any]] = []
    for prediction in predictions[:500]:
        if not isinstance(prediction, dict):
            continue
        label = str(
            prediction.get("class")
            or prediction.get("label")
            or prediction.get("class_id")
            or "unknown"
        ).strip() or "unknown"
        confidence = _coerce_confidence(prediction.get("confidence"))
        if confidence is None:
            confidence = 0.0
        x = _as_float(prediction.get("x")) or 0.0
        y = _as_float(prediction.get("y")) or 0.0
        w = _as_float(prediction.get("width")) or 0.0
        h = _as_float(prediction.get("height")) or 0.0
        # Roboflow reports the box centre; convert to top-left x/y/w/h.
        left = x - w / 2.0
        top = y - h / 2.0
        if normalized:
            bbox = [
                round(max(0.0, min(1.0, left / width)), 4),
                round(max(0.0, min(1.0, top / height)), 4),
                round(max(0.0, min(1.0, w / width)), 4),
                round(max(0.0, min(1.0, h / height)), 4),
            ]
        else:
            bbox = [round(left, 2), round(top, 2), round(w, 2), round(h, 2)]
        detections.append(
            {"label": _clip(label, 120), "confidence": confidence, "bbox": bbox}
        )
    detections.sort(key=lambda item: item["confidence"], reverse=True)
    detections = detections[:300]
    return {
        "ok": True,
        "backend": "roboflow",
        "model_id": mid,
        "count": len(detections),
        "detections": detections,
        "image": {
            "width": int(width) if normalized else None,
            "height": int(height) if normalized else None,
        },
        "bbox_format": (
            "xywh_normalized_top_left" if normalized else "xywh_pixels_top_left"
        ),
        "image_source": prepared["meta"],
        "provider": "Roboflow",
    }
