"""S3 Backup for Eva — push, pull, list and remove objects in any S3-compatible store.

Four SDK tools in toolset ``s3`` keep the original plugin's behaviour under
snake_case names (``s3_push``, ``s3_pull``, ``s3_ls``, ``s3_rm``); the upstream
hyphenated names cannot be Python function names, which the SDK derives tool
names from. ``eva s3 push|pull|ls|rm`` keeps the CLI, and the bundled ``s3``
skill documents both. Configuration is the declared ``S3_BACKUP_*`` secrets,
read through ``services.secrets`` with a process-environment fallback. Local
files are checked with Eva's read/write policy; credentials are never logged and
all error text passes through Eva's redaction service.

Adapted from lagoon-labs/hermes-s3-plugin by Tane Piper (MIT).
"""

from __future__ import annotations

from typing import Any

from hermes_sdk import (
    CliArgument,
    CliContext,
    CliResult,
    Plugin,
    Services,
    ToolCall,
    ToolError,
)

from .s3_backup import cli as _cli
from .s3_backup import tools as _tools
from .s3_backup.config import load_config
from .s3_backup.schemas import LsParams, PullParams, PushParams, RmParams

plugin = Plugin()

TOOLSET = "s3"

_LOCAL_OPT = CliArgument(
    "--local",
    aliases=("--dst",),
    help="Local file or directory (push source / pull target)",
)
_REMOTE_OPT = CliArgument(
    "--remote",
    aliases=("--src",),
    help="Remote key or prefix",
)
_RULE_OPT = CliArgument("--rule", help="Named rule from the rules YAML")


def _available(services: Services) -> bool:
    """List the tools only when boto3 is installed and a bucket is configured."""
    try:
        import importlib.util

        if importlib.util.find_spec("boto3") is None:
            return False
    except (ImportError, ModuleNotFoundError, ValueError):
        return False
    try:
        return bool(load_config(services).bucket)
    except Exception:  # noqa: BLE001 - availability never raises
        return False


# ── tools (toolset name kept: `s3`) ───────────────────────────────────────────

@plugin.tool(
    toolset=TOOLSET,
    available=_available,
    emoji="📦",
    summary="Upload files or a directory to an S3-compatible bucket",
    requires_env=("S3_BACKUP_BUCKET", "S3_BACKUP_ACCESS_KEY", "S3_BACKUP_SECRET_KEY"),
)
def s3_push(ctx: ToolCall, args: PushParams) -> dict[str, Any] | ToolError:
    """Upload a local file or directory tree to an S3-compatible bucket.

    Pass local (or src) and remote (or dst), or a named rule from the rules
    YAML. A file is stored at the remote key; a directory is stored under the
    remote prefix with POSIX relative paths. Existing objects are skipped
    unless force=true. Requires the S3_BACKUP_BUCKET, S3_BACKUP_ACCESS_KEY and
    S3_BACKUP_SECRET_KEY secrets (S3_BACKUP_ENDPOINT and S3_BACKUP_REGION are
    optional). Returns {"ok": true, "operation": "push", "files": N, "bytes": M,
    "skipped": K, "failed": []}. If any file fails (S3 error or read-policy
    refusal), returns a tool error naming the first failed key plus the
    files/bytes/skipped/failed counts; files that already uploaded stay in the
    bucket.
    """
    return _tools.push(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET,
    available=_available,
    emoji="📥",
    summary="Download an S3 object or prefix to a local directory",
    requires_env=("S3_BACKUP_BUCKET", "S3_BACKUP_ACCESS_KEY", "S3_BACKUP_SECRET_KEY"),
)
def s3_pull(ctx: ToolCall, args: PullParams) -> dict[str, Any] | ToolError:
    """Download a remote S3 object or prefix to a local directory.

    Pass remote (or src) and local (or dst), or a named rule from the rules
    YAML. Every destination path is validated before anything is written:
    absolute keys, parent-directory segments and symlink escapes outside the
    destination are refused, and Eva's write policy is consulted for each file.
    Returns {"ok": true, "operation": "pull", "files": N, "bytes": M}. A
    refused path, missing credentials or S3 failure returns a tool error.
    """
    return _tools.pull(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET,
    available=_available,
    emoji="🗂️",
    summary="List objects under an S3 prefix",
    requires_env=("S3_BACKUP_BUCKET", "S3_BACKUP_ACCESS_KEY", "S3_BACKUP_SECRET_KEY"),
)
def s3_ls(ctx: ToolCall, args: LsParams) -> dict[str, Any] | ToolError:
    """List objects under a remote prefix in an S3-compatible bucket.

    Pass prefix, or a named rule whose prefix is used. Pages through
    continuation tokens. Returns {"ok": true, "operation": "ls", "keys": [...],
    "objects": [{"key": ..., "size": ..., "last_modified": ...}]}. Credentials
    and endpoint come from the declared S3_BACKUP_* secrets.
    """
    return _tools.ls(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET,
    available=_available,
    emoji="🗑️",
    summary="Delete an S3 object or prefix (needs confirm)",
    requires_env=("S3_BACKUP_BUCKET", "S3_BACKUP_ACCESS_KEY", "S3_BACKUP_SECRET_KEY"),
)
def s3_rm(ctx: ToolCall, args: RmParams) -> dict[str, Any] | ToolError:
    """Delete an object or prefix from an S3-compatible bucket.

    Pass key or prefix (or a named rule whose prefix is used). confirm=true is
    required for any deletion, and deleting a prefix additionally requires
    recursive=true. Deleting a key that is a prefix of other objects without
    recursive=true is refused. Returns {"ok": true, "operation": "rm",
    "files": N, "deleted": N}; a refusal returns a tool error.
    """
    return _tools.rm(ctx.services, args.model_dump(exclude_none=True))


# ── CLI: eva s3 push|pull|ls|rm ────────────────────────────────────────────────

@plugin.cli_command("s3", "Push, pull, list or remove objects in an S3-compatible bucket")
def s3_cli(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx)


@plugin.cli_command(
    "s3 push",
    "Upload a file or directory to the bucket",
    arguments=(
        CliArgument("local_path", optional=True, help="Local source file or directory"),
        CliArgument("remote_path", optional=True, help="Remote key or prefix"),
        _LOCAL_OPT,
        _REMOTE_OPT,
        _RULE_OPT,
        CliArgument("--force", flag=True, help="Overwrite existing keys"),
    ),
)
def s3_push_cli(ctx: CliContext, args) -> CliResult:
    return _cli.push(ctx, args)


@plugin.cli_command(
    "s3 pull",
    "Download a key or prefix to a local directory",
    arguments=(
        CliArgument("remote_path", optional=True, help="Remote key or prefix"),
        CliArgument("local_path", optional=True, help="Local destination directory"),
        _LOCAL_OPT,
        _REMOTE_OPT,
        _RULE_OPT,
    ),
)
def s3_pull_cli(ctx: CliContext, args) -> CliResult:
    return _cli.pull(ctx, args)


@plugin.cli_command(
    "s3 ls",
    "List objects under a prefix",
    arguments=(
        CliArgument("prefix_path", optional=True, help="Remote key prefix"),
        _REMOTE_OPT,
        _RULE_OPT,
    ),
)
def s3_ls_cli(ctx: CliContext, args) -> CliResult:
    return _cli.ls(ctx, args)


@plugin.cli_command(
    "s3 rm",
    "Delete an object or, with --recursive, every object under a prefix",
    arguments=(
        CliArgument("key_path", optional=True, help="Remote key or prefix"),
        _REMOTE_OPT,
        _RULE_OPT,
        CliArgument("--confirm", flag=True, help="Required to delete anything"),
        CliArgument("--recursive", flag=True, help="Delete every object under a prefix"),
    ),
)
def s3_rm_cli(ctx: CliContext, args) -> CliResult:
    return _cli.rm(ctx, args)


# ── bundled skill ──────────────────────────────────────────────────────────────

plugin.skill(
    "s3",
    "skills/s3/SKILL.md",
    "Back up files to an S3-compatible bucket and restore, list or safely remove remote objects.",
)

__all__ = ["plugin"]
