"""git_review_select — point the Desktop Git review pane at a worktree/scope.

Called by the model when the user says "review" / "show changes": pushes a
selection request into the shared store; the desktop pane polls and applies it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from hermes_sdk import ToolCall, ToolParams
from pydantic import Field

from . import gitx, runtime, select_store

TOOLSET = "git"


class SelectionParams(ToolParams, extra="ignore"):
    """The old git_review_select JSON schema as strict grouped parameters."""

    repo: str | None = Field(
        default=None,
        description="Absolute path to the git worktree to show. Omit to use the current working directory.",
    )
    scope: Literal["unstaged", "staged", "uncommitted", "branch", "commits"] = Field(
        default="uncommitted",
        description="Diff scope. uncommitted = working tree vs HEAD (the default review view).",
    )
    ref: str | None = Field(
        default=None,
        description="Ref for the commits scope: comma-separated shas.",
    )
    path: str | None = Field(
        default=None,
        description="Optional file path to filter the diff to.",
    )
    ignore_ws: bool | None = Field(
        default=None,
        description="Ignore whitespace-only differences.",
    )
    base: str | None = Field(
        default=None,
        description="Optional base ref for the commits scope: the pane then lists only base..HEAD history.",
    )


def handle(ctx: ToolCall, args: SelectionParams) -> str:
    """SDK tool handler: accept the model's arguments and answer with a string."""
    with runtime.using(ctx.services):
        values = args.model_dump(exclude_none=True)
        known = ("repo", "scope", "ref", "path", "base", "ignore_ws")
        return json.dumps(select(**{k: values[k] for k in known if k in values}))


def select(repo: str = "", scope: str = "uncommitted", ref: str = "", path: str = "",
           base: str = "", ignore_ws: bool = False) -> dict:
    repo = (repo or "").strip() or os.getcwd()
    try:
        normalized = gitx.normalize(Path(os.path.expanduser(repo)))
    except gitx.GitError as exc:
        return {"ok": False, "error": str(exc)}

    scope = (scope or "uncommitted").strip()
    if scope not in gitx.SCOPES:
        return {"ok": False, "error": f"unknown scope: {scope}"}

    # Pre-validate the diff resolves so the pane never opens on an error.
    try:
        gitx.diff(normalized, scope, base=base or None, ref=ref or None, path=path or None, ignore_ws=ignore_ws)
    except gitx.GitError as exc:
        return {"ok": False, "error": str(exc)}

    request_id = select_store.push(normalized, scope, ref=ref or "", base=base or "", path=path or "", ignore_ws=ignore_ws)
    branch = ""
    try:
        branch = gitx.branches(normalized)["current"]
    except gitx.GitError:
        pass
    return {"ok": True, "request_id": request_id, "repo": normalized, "branch": branch,
            "scope": scope, "ref": ref, "note": "Desktop pane will reveal this selection on its next poll."}
