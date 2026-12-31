"""Obsidian for Eva — notes, linked pages and canvases in a local Obsidian vault.

Skills-only native plugin: seven bundled skills cover Obsidian Flavored Markdown, Bases, JSON
Canvas, the Obsidian CLI, Obsidian Headless (Sync and Publish), Defuddle web extraction and Knap
templates. Each skill's description comes from its SKILL.md frontmatter; the host publishes them
as ``obsidian:<name>``. No tools, hooks, middleware, settings or environment variables.
"""

from __future__ import annotations

from hermes_sdk import Plugin

plugin = Plugin()

plugin.skill("obsidian-cli", "skills/obsidian-cli/SKILL.md")
plugin.skill("obsidian-markdown", "skills/obsidian-markdown/SKILL.md")
plugin.skill("obsidian-bases", "skills/obsidian-bases/SKILL.md")
plugin.skill("json-canvas", "skills/json-canvas/SKILL.md")
plugin.skill("obsidian-headless", "skills/obsidian-headless/SKILL.md")
plugin.skill("defuddle", "skills/defuddle/SKILL.md")
plugin.skill("knap", "skills/knap/SKILL.md")

__all__ = ["plugin"]
