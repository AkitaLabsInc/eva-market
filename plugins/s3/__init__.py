"""S3 Backup for Eva — push, pull, list and remove objects in any S3-compatible store.

Four model tools in toolset ``s3`` (``s3_push``, ``s3_pull``, ``s3_ls``,
``s3_rm``) share their logic with the ``eva s3 push|pull|ls|rm`` CLI; a
bundled ``s3`` skill explains both surfaces. Requests are signed with a
stdlib SigV4 signer and sent through Eva's HTTP service — there is no
third-party client library. Configuration comes from the declared
``S3_BACKUP_*`` secrets (with a process-environment fallback); local files
pass Eva's read/write policy and error text is masked before it is shown.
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

from .objstore import cli as _cli
from .objstore import handlers as _handlers
from .objstore.params import LsParams, PullParams, PushParams, RmParams
from .objstore.settings import read_settings

plugin = Plugin()

TOOLSET = "s3"

_LOCAL = CliArgument(
    "--local",
    aliases=("--dst",),
    help="Local file or directory (push source / pull target)",
)
_REMOTE = CliArgument(
    "--remote",
    aliases=("--src",),
    help="Remote key or prefix",
)
_RULE = CliArgument("--rule", help="Named rule from the rules file")


def _bucket_configured(services: Services) -> bool:
    """Offer the tools once a bucket is named; keys are checked per call."""
    try:
        return bool(read_settings(services).bucket)
    except Exception:  # noqa: BLE001 - availability must never raise
        return False


_REQUIRED = ("S3_BACKUP_BUCKET", "S3_BACKUP_ACCESS_KEY", "S3_BACKUP_SECRET_KEY")


@plugin.tool(
    toolset=TOOLSET,
    available=_bucket_configured,
    emoji="📦",
    summary="Upload files or a directory to an S3-compatible bucket",
    requires_env=_REQUIRED,
)
def s3_push(ctx: ToolCall, args: PushParams) -> dict[str, Any] | ToolError:
    """Upload a local file or directory tree to an S3-compatible bucket.

    Pass local (or src) and remote (or dst), or a named rule from the rules
    file. A file is stored at the remote key; a directory is stored under
    the remote prefix with POSIX relative paths. Existing objects are
    skipped unless force=true. Needs the S3_BACKUP_BUCKET,
    S3_BACKUP_ACCESS_KEY and S3_BACKUP_SECRET_KEY settings
    (S3_BACKUP_ENDPOINT and S3_BACKUP_REGION are optional). Returns
    {"ok": true, "operation": "push", "files": N, "bytes": M, "skipped": K,
    "failed": []}. If a file fails (store error or read-policy refusal) the
    result is a tool error naming the first failed key plus the
    files/bytes/skipped/failed counts; files already uploaded stay uploaded.
    """
    return _handlers.push(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET,
    available=_bucket_configured,
    emoji="📥",
    summary="Download an S3 object or prefix to a local directory",
    requires_env=_REQUIRED,
)
def s3_pull(ctx: ToolCall, args: PullParams) -> dict[str, Any] | ToolError:
    """Download a remote S3 object or prefix to a local directory.

    Pass remote (or src) and local (or dst), or a named rule from the rules
    file. Every destination path is validated before anything is written:
    absolute keys, parent-directory segments and symlink escapes outside
    the destination are refused, and Eva's write policy is consulted for
    each file. Returns {"ok": true, "operation": "pull", "files": N,
    "bytes": M}. A refused path, missing settings or a store failure
    returns a tool error.
    """
    return _handlers.pull(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET,
    available=_bucket_configured,
    emoji="🗂️",
    summary="List objects under an S3 prefix",
    requires_env=_REQUIRED,
)
def s3_ls(ctx: ToolCall, args: LsParams) -> dict[str, Any] | ToolError:
    """List objects under a remote prefix in an S3-compatible bucket.

    Pass prefix, or a named rule whose prefix is used. Follows
    continuation tokens until the listing is complete. Returns
    {"ok": true, "operation": "ls", "keys": [...], "objects": [{"key": ...,
    "size": ..., "last_modified": ...}]}. Endpoint and credentials come
    from the declared S3_BACKUP_* settings.
    """
    return _handlers.ls(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(
    toolset=TOOLSET,
    available=_bucket_configured,
    emoji="🗑️",
    summary="Delete an S3 object or prefix (needs confirm)",
    requires_env=_REQUIRED,
)
def s3_rm(ctx: ToolCall, args: RmParams) -> dict[str, Any] | ToolError:
    """Delete an object or prefix from an S3-compatible bucket.

    Pass key or prefix (or a named rule whose prefix is used).
    confirm=true is required for any deletion, and deleting a prefix
    additionally requires recursive=true; a key that turns out to be a
    prefix of other objects is refused without recursive=true. Returns
    {"ok": true, "operation": "rm", "files": N, "deleted": N}; a refusal
    returns a tool error.
    """
    return _handlers.remove(ctx.services, args.model_dump(exclude_none=True))


@plugin.cli_command("s3", "Push, pull, list or remove objects in an S3-compatible bucket")
def s3_root(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx)


@plugin.cli_command(
    "s3 push",
    "Upload a file or directory to the bucket",
    arguments=(
        CliArgument("local_path", optional=True, help="Local source file or directory"),
        CliArgument("remote_path", optional=True, help="Remote key or prefix"),
        _LOCAL,
        _REMOTE,
        _RULE,
        CliArgument("--force", flag=True, help="Overwrite existing keys"),
    ),
)
def s3_push_command(ctx: CliContext, args) -> CliResult:
    return _cli.push(ctx, args)


@plugin.cli_command(
    "s3 pull",
    "Download a key or prefix to a local directory",
    arguments=(
        CliArgument("remote_path", optional=True, help="Remote key or prefix"),
        CliArgument("local_path", optional=True, help="Local destination directory"),
        _LOCAL,
        _REMOTE,
        _RULE,
    ),
)
def s3_pull_command(ctx: CliContext, args) -> CliResult:
    return _cli.pull(ctx, args)


@plugin.cli_command(
    "s3 ls",
    "List objects under a prefix",
    arguments=(
        CliArgument("prefix_path", optional=True, help="Remote key prefix"),
        _REMOTE,
        _RULE,
    ),
)
def s3_ls_command(ctx: CliContext, args) -> CliResult:
    return _cli.ls(ctx, args)


@plugin.cli_command(
    "s3 rm",
    "Delete an object or, with --recursive, every object under a prefix",
    arguments=(
        CliArgument("key_path", optional=True, help="Remote key or prefix"),
        _REMOTE,
        _RULE,
        CliArgument("--confirm", flag=True, help="Required to delete anything"),
        CliArgument("--recursive", flag=True, help="Delete every object under a prefix"),
    ),
)
def s3_rm_command(ctx: CliContext, args) -> CliResult:
    return _cli.rm(ctx, args)


plugin.skill(
    "s3",
    "skills/s3/SKILL.md",
    "Back up files to an S3-compatible bucket and restore, list or safely remove remote objects.",
)

__all__ = ["plugin"]
