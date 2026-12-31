"""Zotero for Eva — search and read the papers in your local Zotero library.

A local, read-only full-text index (SQLite FTS5) built from a copy of Zotero's database,
so it works with Zotero open or closed. Four tools (``zotero_status``, ``zotero_search``,
``zotero_read``, ``zotero_sync``), the ``eva zotero doctor|snapshot|sync`` CLI and the
bundled ``zotero:zotero-library`` skill. All core logic lives in ``zotcore/`` and uses
only the Python standard library; the plugin glue uses the Eva SDK.
"""

from __future__ import annotations

from typing import Literal

from hermes_sdk import (
    CliContext,
    CliResult,
    Plugin,
    ToolCall,
    ToolParams,
)
from pydantic import Field, field_validator

from .zotcore import __version__, cli, tools
from .zotcore.citation import ZOTERO_LOCAL_API
from .zotcore.settings import Settings
from .zotcore.skill import SKILL_DESCRIPTION, SKILL_NAME

plugin = Plugin()

TOOLSET = "zotero"
SKILL_RELATIVE_PATH = f"skills/{SKILL_NAME}/SKILL.md"


def _run_tool(name: str, ctx: ToolCall, args: dict) -> str:
    """Run one zotcore tool with settings and the plugin data dir read at call time."""
    services = ctx.services
    specs = {
        spec.name: spec
        for spec in tools.tool_specs(
            lambda: Settings.from_getter(services.settings.get),
            data_root=lambda: services.data_dir,
            citation_api=ZOTERO_LOCAL_API,
        )
    }
    return specs[name].handler(args)


# ── model inputs (the original JSON schemas as structured SDK parameters) ─────


class StatusParams(ToolParams, extra="ignore"):
    """zotero_status takes no arguments (unsupported extras are ignored)."""


class SearchParams(ToolParams, extra="ignore"):
    query: str | None = Field(
        default=None,
        description="Keywords, e.g. 'SCD1 ferroptosis'. Every word counts.",
    )
    doi: str | None = Field(
        default=None,
        description="Check whether this DOI is in the library.",
    )
    collection: str | None = Field(
        default=None,
        description="Only this Zotero collection (and its subcollections).",
    )
    tag: str | None = Field(
        default=None,
        description="Only papers with this Zotero tag (any letter case).",
    )
    library: str | int | None = Field(
        default=None,
        description="'user' or a group ID. Default: all indexed libraries.",
    )
    year_from: int | str | None = Field(
        default=None,
        description="Earliest publication year.",
    )
    year_to: int | str | None = Field(
        default=None,
        description="Latest publication year.",
    )
    in_tables: bool | int | str | None = Field(
        default=None,
        description="true: search only inside the papers' tables (numbers, baseline values).",
    )
    limit: int | str | None = Field(
        default=None,
        description="Papers to return (default 10, max 25).",
    )


class ReadParams(ToolParams, extra="ignore"):
    key: str = Field(
        description="Item key from zotero_search, e.g. 'ABCD2345'.",
    )
    library: str | int | None = Field(
        default=None,
        description="Only needed when the key exists in two libraries.",
    )
    query: str | None = Field(
        default=None,
        description="Start at the passage that best matches these words.",
    )
    offset: int | str | None = Field(
        default=None,
        description="Start at this character (next_offset of a previous read).",
    )
    max_chars: int | str | None = Field(
        default=None,
        description="Characters to return (default and cap set by the user).",
    )
    mode: Literal["text", "annotations", "tables"] = Field(
        default="text",
        description=(
            "'text' (default): the paper's text. 'annotations': the user's highlights, "
            "comments and notes. 'tables': the paper's tables (a list, or one table with table=N)."
        ),
    )
    table: int | str | None = Field(
        default=None,
        description="With mode=tables: the number of the table to return.",
    )

    @field_validator("mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: object) -> object:
        if value is None:
            return "text"
        if isinstance(value, str):
            return value.strip().lower() or "text"
        return value


class SyncParams(ToolParams, extra="ignore"):
    budget_seconds: int | str | None = Field(
        default=None,
        description="Time limit for this call in seconds (default set by the user, 5-60).",
    )


# ── tools (toolset name kept: `zotero`) ────────────────────────────────────────


@plugin.tool(toolset=TOOLSET, emoji="📚", summary="Zotero index status")
def zotero_status(ctx: ToolCall, args: StatusParams) -> str:
    """Zotero index status: whether the local library index is ready and up to date. Returns what the index holds, the snapshot age and a hint for what to do next."""
    return _run_tool("zotero_status", ctx, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="📚", summary="Search the Zotero library")
def zotero_search(ctx: ToolCall, args: SearchParams) -> str:
    """Zotero library search: find papers the user already owns, before using the web. Full text, offline, ranked by passage. Returns short snippets and a coverage verdict (strong / thin / none) for the topic. Filters: collection, tag, year, library; in_tables=true searches table cells only; doi= checks whether one paper is held."""
    return _run_tool("zotero_search", ctx, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="📚", summary="Read a Zotero paper")
def zotero_read(ctx: ToolCall, args: ReadParams) -> str:
    """Zotero paper reader: read part of a paper, its tables or the user's highlights. Give a key from zotero_search and a query (starts at the best match) or an offset (next_offset pages on); every result carries a citation line. mode=tables lists the paper's tables, and with table=N returns one; mode=annotations returns the user's highlights, comments and notes."""
    return _run_tool("zotero_read", ctx, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="📚", summary="Update the Zotero index")
def zotero_sync(ctx: ToolCall, args: SyncParams) -> str:
    """Zotero index update: add new and changed papers from Zotero to the local index. Each call stops after budget_seconds and the next call resumes; it reports progress and how many items remain. Use it when the user has added papers or zotero_status says Zotero changed."""
    return _run_tool("zotero_sync", ctx, args.model_dump(exclude_none=True))


# ── CLI: `eva zotero doctor|snapshot|sync` ──────────────────────────────────────


def _run_cli(ctx: CliContext, command: str) -> CliResult:
    """Run one zotero CLI subcommand and return its text and exit status."""
    settings = Settings.from_getter(ctx.services.settings.get)
    text, status = cli.run_text(command, settings, data_root=lambda: ctx.services.data_dir)
    return CliResult(text, status)


@plugin.cli_command(
    "zotero",
    "Local, read-only Zotero library index (doctor, snapshot, sync)",
)
def zotero_cli(ctx: CliContext, args) -> CliResult:
    return _run_cli(ctx, "")


@plugin.cli_command("zotero doctor", "Check settings and Zotero access")
def zotero_cli_doctor(ctx: CliContext, args) -> CliResult:
    return _run_cli(ctx, "doctor")


@plugin.cli_command("zotero snapshot", "Copy zotero.sqlite (+WAL) into the plugin data dir")
def zotero_cli_snapshot(ctx: CliContext, args) -> CliResult:
    return _run_cli(ctx, "snapshot")


@plugin.cli_command("zotero sync", "Snapshot Zotero and update the search index")
def zotero_cli_sync(ctx: CliContext, args) -> CliResult:
    return _run_cli(ctx, "sync")


# ── bundled agent skill ─────────────────────────────────────────────────────────

plugin.skill(SKILL_NAME, SKILL_RELATIVE_PATH, SKILL_DESCRIPTION)

__all__ = ["plugin"]
