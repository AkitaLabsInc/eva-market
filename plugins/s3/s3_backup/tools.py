"""Tool logic for the s3 plugin: rule resolution, config, storage and ToolError mapping.

Handlers accept the serving profile's ``Services`` and a plain mapping of
arguments (the SDK tool wrapper dumps ``ToolParams`` into a dict). Every error
message and detail string passes through credential masking and Eva's
redaction service before it reaches the model.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from hermes_sdk import ToolError

from . import rules, storage
from .config import Config, load_config
from .errors import (
    ConfirmationError,
    ConfigurationError,
    DependencyMissing,
    PolicyRefusal,
    SafetyRefusal,
)


def _first(args: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        value = args.get(name)
        if value is not None and value != "":
            return value
    return None


def _rule_values(cfg: Config, rule: Any, operation: str) -> dict[str, str | None]:
    if not isinstance(rule, str) or not rule:
        return {"local": None, "remote": None}
    return rules.resolve(rule, operation, cfg.rules_path)


def _redactor(services: Any, cfg: Config | None = None) -> Any:
    """Return ``redact(text)`` masking configured credentials and host-registered secrets."""

    secrets: list[str] = []
    if cfg is not None:
        for value in (cfg.access_key, cfg.secret_key):
            if value and len(value) >= 3:
                secrets.append(value)

    def redact(text: str) -> str:
        text = str(text)
        for secret in secrets:
            text = text.replace(secret, "[REDACTED]")
        if services is not None:
            try:
                redaction = services.redaction
            except Exception:  # noqa: BLE001 - redaction is best-effort
                redaction = None
            if redaction is not None:
                try:
                    text = redaction.redact(text)
                except Exception:  # noqa: BLE001 - redaction never blocks an error report
                    pass
        return text

    return redact


def _reason(exc: Exception) -> str:
    if isinstance(exc, DependencyMissing):
        return "missing_dependency"
    if isinstance(exc, ConfigurationError):
        return "configuration"
    if isinstance(exc, PolicyRefusal):
        return "policy_refused"
    if isinstance(exc, ConfirmationError):
        return "confirmation_required"
    if isinstance(exc, SafetyRefusal):
        return "unsafe"
    if isinstance(exc, FileNotFoundError):
        return "not_found"
    if isinstance(exc, KeyError):
        return "rule_not_found"
    if isinstance(exc, ValueError):
        return "invalid_argument"
    return type(exc).__name__


def _tool_error(services: Any, cfg: Config | None, operation: str, exc: Exception) -> ToolError:
    redact = _redactor(services, cfg)
    if isinstance(exc, KeyError) and exc.args:
        message = str(exc.args[0])
    else:
        message = str(exc or type(exc).__name__)
    details: dict[str, str | int | float | bool | None] = {
        "operation": operation,
        "reason": _reason(exc),
    }
    if isinstance(exc, DependencyMissing):
        details["missing"] = exc.module
    return ToolError(redact(message), details)


def push(services: Any, args: Mapping[str, Any]) -> dict[str, Any] | ToolError:
    cfg = load_config(services)
    try:
        values = _rule_values(cfg, _first(args, "rule"), "push")
        local = _first(args, "src", "local") or values["local"]
        remote = _first(args, "dst", "remote") or values["remote"]
        if not local or not remote:
            raise ValueError(
                "push requires a local source and remote destination, or a rule supplying both"
            )
        cfg.require_storage()
        report = storage.push(
            cfg,
            str(local),
            str(remote),
            bool(args.get("force", False)),
            policy=getattr(services, "policy", None),
            redact=_redactor(services, cfg),
        )
        failed = report.get("failed") or []
        if failed:
            first = failed[0] if isinstance(failed[0], dict) else {}
            error = first.get("error") if isinstance(first.get("error"), dict) else {}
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
                details["key"] = _redactor(services, cfg)(first["key"])
            return ToolError(_redactor(services, cfg)(message), details)
        return {"ok": True, "operation": "push", **report}
    except Exception as exc:  # noqa: BLE001 - converted to a redacted ToolError
        return _tool_error(services, cfg, "push", exc)


def pull(services: Any, args: Mapping[str, Any]) -> dict[str, Any] | ToolError:
    cfg = load_config(services)
    try:
        values = _rule_values(cfg, _first(args, "rule"), "pull")
        remote = _first(args, "src", "remote") or values["remote"]
        local = _first(args, "dst", "local") or values["local"]
        if not remote or not local:
            raise ValueError(
                "pull requires a remote source and local destination, or a rule supplying both"
            )
        cfg.require_storage()
        report = storage.pull(
            cfg,
            str(remote),
            str(local),
            policy=getattr(services, "policy", None),
        )
        return {"ok": True, "operation": "pull", **report}
    except Exception as exc:  # noqa: BLE001 - converted to a redacted ToolError
        return _tool_error(services, cfg, "pull", exc)


def ls(services: Any, args: Mapping[str, Any]) -> dict[str, Any] | ToolError:
    cfg = load_config(services)
    try:
        values = _rule_values(cfg, _first(args, "rule"), "ls")
        prefix = _first(args, "prefix") or values["remote"]
        if not prefix:
            raise ValueError("ls requires a prefix or a rule supplying one")
        cfg.require_storage()
        listing = storage.ls(cfg, str(prefix))
        return {"ok": True, "operation": "ls", **listing}
    except Exception as exc:  # noqa: BLE001 - converted to a redacted ToolError
        return _tool_error(services, cfg, "ls", exc)


def rm(services: Any, args: Mapping[str, Any]) -> dict[str, Any] | ToolError:
    cfg = load_config(services)
    try:
        values = _rule_values(cfg, _first(args, "rule"), "rm")
        key = _first(args, "key")
        prefix = _first(args, "prefix")
        if key and prefix:
            raise ValueError("rm accepts exactly one of key or prefix")
        if not key and not prefix:
            prefix = values["remote"]
        if not key and not prefix:
            raise ValueError("rm requires a key, prefix, or rule supplying one")
        if not bool(args.get("confirm", False)):
            raise ConfirmationError("Deletion requires confirm=true")
        recursive = bool(args.get("recursive", False))
        if prefix and not recursive:
            raise SafetyRefusal("Deleting a prefix requires recursive=true")
        cfg.require_storage()
        report = storage.rm(cfg, str(key or prefix), True, recursive)
        return {"ok": True, "operation": "rm", **report}
    except Exception as exc:  # noqa: BLE001 - converted to a redacted ToolError
        return _tool_error(services, cfg, "rm", exc)
