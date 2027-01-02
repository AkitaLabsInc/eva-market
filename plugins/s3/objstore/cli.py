"""CLI entry points for ``eva s3 push|pull|ls|rm``.

Each action folds its positionals and flags into the same argument mapping
the tools accept, runs the shared handler, and prints the same JSON
report — ``{"ok": false, ...}`` with a non-zero exit on failure.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult, ToolError

from . import handlers


def _first_present(*values: Any) -> Any:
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


def _emit(operation: str, result: Any) -> CliResult:
    if isinstance(result, ToolError):
        body = {"ok": False, "operation": operation, "error": result.message, **dict(result.details)}
        return CliResult(json.dumps(body, ensure_ascii=False, sort_keys=True), 1)
    return CliResult(json.dumps(result, ensure_ascii=False, sort_keys=True), 0)


def push(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    payload = {
        "local": _first_present(args.get("local"), args.get("local_path")),
        "remote": _first_present(args.get("remote"), args.get("remote_path")),
        "rule": args.get("rule"),
        "force": bool(args.get("force")),
    }
    return _emit("push", handlers.push(ctx.services, payload))


def pull(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    payload = {
        "remote": _first_present(args.get("remote"), args.get("remote_path")),
        "local": _first_present(args.get("local"), args.get("local_path")),
        "rule": args.get("rule"),
    }
    return _emit("pull", handlers.pull(ctx.services, payload))


def ls(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    payload = {
        "prefix": _first_present(args.get("remote"), args.get("prefix_path")),
        "rule": args.get("rule"),
    }
    return _emit("ls", handlers.ls(ctx.services, payload))


def rm(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    payload = {
        "key": args.get("key_path"),
        "prefix": _first_present(args.get("remote")),
        "rule": args.get("rule"),
        "confirm": bool(args.get("confirm")),
        "recursive": bool(args.get("recursive")),
    }
    return _emit("rm", handlers.remove(ctx.services, payload))
