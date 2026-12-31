"""Structured model inputs for the four s3 tools.

These replace the upstream closed JSON schemas with SDK ``ToolParams`` models.
The field names (``src``/``dst``/``local``/``remote``/``rule``/``prefix``/
``key``/``recursive``/``confirm``/``force``) match the original tool schemas;
unknown keys, wrong primitive types and empty strings are refused, exactly as
``additionalProperties: false`` + ``minLength: 1`` did before.
"""

from __future__ import annotations

from hermes_sdk import ToolParams
from pydantic import Field


class PushParams(ToolParams):
    src: str | None = Field(
        default=None, min_length=1,
        description="Local source file or directory (alias for local on push)",
    )
    dst: str | None = Field(
        default=None, min_length=1,
        description="Remote key or prefix destination (alias for remote on push)",
    )
    local: str | None = Field(
        default=None, min_length=1,
        description="Local source file or directory",
    )
    remote: str | None = Field(
        default=None, min_length=1,
        description="Remote key or prefix destination",
    )
    rule: str | None = Field(
        default=None, min_length=1,
        description="Named rule from the rules YAML; supplies local/remote when omitted",
    )
    force: bool = Field(
        default=False,
        description="Overwrite existing objects. Default false: existing keys are skipped.",
    )


class PullParams(ToolParams):
    src: str | None = Field(
        default=None, min_length=1,
        description="Remote key or prefix source (alias for remote on pull)",
    )
    dst: str | None = Field(
        default=None, min_length=1,
        description="Local destination directory (alias for local on pull)",
    )
    local: str | None = Field(
        default=None, min_length=1,
        description="Local destination directory",
    )
    remote: str | None = Field(
        default=None, min_length=1,
        description="Remote key or prefix source",
    )
    rule: str | None = Field(
        default=None, min_length=1,
        description="Named rule from the rules YAML; supplies remote/local when omitted",
    )


class LsParams(ToolParams):
    prefix: str | None = Field(
        default=None, min_length=1,
        description="Remote key prefix to list",
    )
    rule: str | None = Field(
        default=None, min_length=1,
        description="Named rule whose prefix is listed",
    )


class RmParams(ToolParams):
    key: str | None = Field(
        default=None, min_length=1,
        description="Exact remote object key to delete",
    )
    prefix: str | None = Field(
        default=None, min_length=1,
        description="Remote prefix to delete recursively (requires recursive=true)",
    )
    rule: str | None = Field(
        default=None, min_length=1,
        description="Named rule whose prefix is deleted",
    )
    recursive: bool = Field(
        default=False,
        description="Required true to delete a prefix",
    )
    confirm: bool = Field(
        default=False,
        description="Must be true to delete anything",
    )
