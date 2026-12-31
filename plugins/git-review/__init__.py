"""Git review for Eva — a Desktop review pane, its HTTP routes and an agent selection tool.

The Desktop half (``desktop/plugin.js``) is copied into the app's desktop-plugins
directory and polls the backend routes in ``dashboard/plugin_api.py`` (mounted at
``/api/plugins/git-review``). Those routes and the ``git_review_select`` tool share
the serving profile's SDK services: the plugin settings (``repos``, ``roots``,
``read_only``, ``run_repo_programs``), the plugin data directory (selection SQLite
store and turn snapshots), the profile home (session workspaces) and the profile
workspace.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from .git_review.select_tool import TOOLSET, SelectionParams, handle as _select_handle

plugin = Plugin()


@plugin.tool(
    toolset=TOOLSET,
    emoji="📝",
    summary="Show changes in the git-review pane",
)
def git_review_select(ctx: ToolCall, args: SelectionParams) -> str:
    """Point the git-review pane in Eva Desktop at a repository and scope, so the user
    sees the change there. Use it when the user asks to see, review or show changes
    (optionally one file, via path)."""
    return _select_handle(ctx, args)
