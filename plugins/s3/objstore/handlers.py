"""Tool-facing logic shared by the four tools and the ``eva s3`` CLI.

Arguments arrive as a plain mapping (the SDK wrapper dumps the typed
params). Alias pairs are folded here, a named rule fills only the values
the caller omitted, and every failure becomes a redacted ``ToolError``
whose ``reason`` detail names the failure class.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from hermes_sdk import ToolError

from . import operations, rules
from .errors import (
    IncompleteSettings,
    NeedsConfirmation,
    PolicyBlocked,
    UnsafePath,
)
from .settings import StoreSettings, read_settings
from .store import ObjectStore


def _provided(args: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        value = args.get(name)
        if value is not None and value != "":
            return value
    return None


def _masker(services: Any, settings: StoreSettings | None) -> Any:
    """Build a function masking the configured keys, then Eva-registered secrets."""
    keys: list[str] = []
    if settings is not None:
        for value in (settings.access_key, settings.secret_key):
            if value and len(value) >= 3:
                keys.append(value)

    def mask(text: str) -> str:
        cleaned = str(text)
        for key in keys:
            cleaned = cleaned.replace(key, "[REDACTED]")
        redaction = None
        if services is not None:
            try:
                redaction = services.redaction
            except Exception:  # noqa: BLE001 - masking is best-effort
                redaction = None
        if redaction is not None:
            try:
                cleaned = redaction.redact(cleaned)
            except Exception:  # noqa: BLE001 - masking must not hide the failure
                pass
        return cleaned

    return mask


def _reason_for(exc: Exception) -> str:
    if isinstance(exc, IncompleteSettings):
        return "configuration"
    if isinstance(exc, PolicyBlocked):
        return "policy_refused"
    if isinstance(exc, NeedsConfirmation):
        return "confirmation_required"
    if isinstance(exc, UnsafePath):
        return "unsafe"
    if isinstance(exc, FileNotFoundError):
        return "not_found"
    if isinstance(exc, KeyError):
        return "rule_not_found"
    if isinstance(exc, ValueError):
        return "invalid_argument"
    return type(exc).__name__


def _as_tool_error(services: Any, settings: StoreSettings | None, operation: str, exc: Exception) -> ToolError:
    mask = _masker(services, settings)
    message = str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc or type(exc).__name__)
    details: dict[str, str | int | float | bool | None] = {
        "operation": operation,
        "reason": _reason_for(exc),
    }
    return ToolError(mask(message), details)


def _store_for(services: Any, settings: StoreSettings) -> ObjectStore:
    http = getattr(services, "http", None) if services is not None else None
    if http is None:
        raise RuntimeError("Eva's HTTP service is unavailable, so the S3 store cannot be reached")
    return ObjectStore(settings, http)


def _rule_fill(settings: StoreSettings, rule: Any, operation: str) -> dict[str, str | None]:
    if not isinstance(rule, str) or not rule:
        return {"local": None, "remote": None}
    return rules.expand_rule(rule, operation, settings.rules_path)


def push(services: Any, args: Mapping[str, Any]) -> dict[str, Any] | ToolError:
    settings = read_settings(services)
    try:
        fill = _rule_fill(settings, _provided(args, "rule"), "push")
        local = _provided(args, "src", "local") or fill["local"]
        remote = _provided(args, "dst", "remote") or fill["remote"]
        if not local or not remote:
            raise ValueError("push requires a local source and remote destination, or a rule supplying both")
        settings.demand()
        report = operations.upload_path(
            _store_for(services, settings),
            settings,
            str(local),
            str(remote),
            bool(args.get("force", False)),
            policy=getattr(services, "policy", None),
            redact=_masker(services, settings),
        )
        failed = report.get("failed") or []
        if failed:
            first = failed[0] if isinstance(failed[0], dict) else {}
            error = first.get("error") if isinstance(first.get("error"), dict) else {}
            mask = _masker(services, settings)
            message = (
                f"push failed for {len(failed)} file(s): "
                f"{first.get('key', '?')}: {error.get('message', 'operation failed')}"
            )
            details: dict[str, str | int | float | bool | None] = {
                "operation": "push",
                "reason": "file_failed",
                "files": report.get("files", 0),
                "bytes": report.get("bytes", 0),
                "skipped": report.get("skipped", 0),
                "failed": len(failed),
            }
            if isinstance(first.get("key"), str):
                details["key"] = mask(first["key"])
            return ToolError(mask(message), details)
        return {"ok": True, "operation": "push", **report}
    except Exception as exc:  # noqa: BLE001 - every failure is a redacted tool error
        return _as_tool_error(services, settings, "push", exc)


def pull(services: Any, args: Mapping[str, Any]) -> dict[str, Any] | ToolError:
    settings = read_settings(services)
    try:
        fill = _rule_fill(settings, _provided(args, "rule"), "pull")
        remote = _provided(args, "src", "remote") or fill["remote"]
        local = _provided(args, "dst", "local") or fill["local"]
        if not remote or not local:
            raise ValueError("pull requires a remote source and local destination, or a rule supplying both")
        settings.demand()
        report = operations.download_prefix(
            _store_for(services, settings),
            str(remote),
            str(local),
            policy=getattr(services, "policy", None),
        )
        return {"ok": True, "operation": "pull", **report}
    except Exception as exc:  # noqa: BLE001 - every failure is a redacted tool error
        return _as_tool_error(services, settings, "pull", exc)


def ls(services: Any, args: Mapping[str, Any]) -> dict[str, Any] | ToolError:
    settings = read_settings(services)
    try:
        fill = _rule_fill(settings, _provided(args, "rule"), "ls")
        prefix = _provided(args, "prefix") or fill["remote"]
        if not prefix:
            raise ValueError("ls requires a prefix or a rule supplying one")
        settings.demand()
        listing = operations.list_prefix(_store_for(services, settings), str(prefix))
        return {"ok": True, "operation": "ls", **listing}
    except Exception as exc:  # noqa: BLE001 - every failure is a redacted tool error
        return _as_tool_error(services, settings, "ls", exc)


def remove(services: Any, args: Mapping[str, Any]) -> dict[str, Any] | ToolError:
    settings = read_settings(services)
    try:
        fill = _rule_fill(settings, _provided(args, "rule"), "rm")
        key = _provided(args, "key")
        prefix = _provided(args, "prefix")
        if key and prefix:
            raise ValueError("rm accepts exactly one of key or prefix")
        if not key and not prefix:
            prefix = fill["remote"]
        if not key and not prefix:
            raise ValueError("rm requires a key, prefix, or rule supplying one")
        if not bool(args.get("confirm", False)):
            raise NeedsConfirmation("Deletion requires confirm=true")
        recursive = bool(args.get("recursive", False))
        if prefix and not recursive:
            raise UnsafePath("Deleting a prefix requires recursive=true")
        settings.demand()
        report = operations.delete_objects(
            _store_for(services, settings), str(key or prefix), recursive
        )
        return {"ok": True, "operation": "rm", **report}
    except Exception as exc:  # noqa: BLE001 - every failure is a redacted tool error
        return _as_tool_error(services, settings, "rm", exc)
