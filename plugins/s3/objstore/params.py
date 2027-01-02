"""Structured model inputs for the four tools.

Field names and defaults are the public contract: shorter aliases
(``src``/``dst``) sit beside the explicit ones (``local``/``remote``), every
string is at least one character, and unknown keys or wrong primitive
types are refused before a handler runs.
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
        description="Named rule from the rules file; supplies local/remote when omitted",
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
        description="Named rule from the rules file; supplies remote/local when omitted",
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
