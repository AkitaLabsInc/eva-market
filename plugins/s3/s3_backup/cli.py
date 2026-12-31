"""SDK CLI handlers for ``eva s3 push|pull|ls|rm``.

Each handler turns the parsed CLI values into the same argument dict the tools
use, calls the shared tool logic and prints the same JSON report. Configuration
and S3 failures exit non-zero with ``{"ok": false, "operation": ..., "error": ...}``.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult, ToolError

from . import tools as _tools


def _pick(*values: Any) -> Any:
    for value in values:
        if value is not None and value != "":
            return value
    return None


def root(ctx: CliContext) -> CliResult:
    del ctx
    return CliResult(
        "S3 backup operations: push, pull, ls, rm.\n"
        "Run `eva s3 <action> --help` for the options of each action."
    )


def _run(operation: str, fn: Any, ctx: CliContext, payload: dict[str, Any]) -> CliResult:
    result = fn(ctx.services, payload)
    if isinstance(result, ToolError):
        body = {
            "ok": False,
            "operation": operation,
            "error": result.message,
            **dict(result.details),
        }
        return CliResult(json.dumps(body, ensure_ascii=False, sort_keys=True), 1)
    return CliResult(json.dumps(result, ensure_ascii=False, sort_keys=True), 0)


def push(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    payload = {
        "local": _pick(args.get("local"), args.get("local_path")),
        "remote": _pick(args.get("remote"), args.get("remote_path")),
        "rule": args.get("rule"),
        "force": bool(args.get("force")),
    }
    return _run("push", _tools.push, ctx, payload)


def pull(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    payload = {
        "remote": _pick(args.get("remote"), args.get("remote_path")),
        "local": _pick(args.get("local"), args.get("local_path")),
        "rule": args.get("rule"),
    }
    return _run("pull", _tools.pull, ctx, payload)


def ls(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    payload = {
        "prefix": _pick(args.get("remote"), args.get("prefix_path")),
        "rule": args.get("rule"),
    }
    return _run("ls", _tools.ls, ctx, payload)


def rm(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    payload = {
        "key": args.get("key_path"),
        "prefix": _pick(args.get("remote")),
        "rule": args.get("rule"),
        "confirm": bool(args.get("confirm")),
        "recursive": bool(args.get("recursive")),
    }
    return _run("rm", _tools.rm, ctx, payload)
