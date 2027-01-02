"""Face Recognizer for Eva — consent-first known-person vault and anonymous sightings."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import EnrollParams, MatchParams, PeopleParams, SightingsParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "faces"


@plugin.tool(toolset=TOOLSET, emoji="🪪", summary="Enroll a consented person")
def face_enroll(ctx: ToolCall, args: EnrollParams) -> object:
    """Enroll a person's face embeddings; explicit consent=true is required."""
    return _tools.enroll(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔍", summary="Match a face embedding")
def face_match(ctx: ToolCall, args: MatchParams) -> object:
    """Match an embedding by cosine similarity; strangers are recorded anonymously (no identity)."""
    return _tools.match(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="👥", summary="List or forget people")
def face_people(ctx: ToolCall, args: PeopleParams) -> object:
    """List enrolled people or forget one (removes vectors, anonymises sightings)."""
    return _tools.people(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📜", summary="List face sightings")
def face_sightings(ctx: ToolCall, args: SightingsParams) -> object:
    """List known/unknown sightings by camera, person, or time window."""
    return _tools.sightings(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⚙️", summary="Face recognizer status")
def face_status(ctx: ToolCall) -> object:
    """Threshold, enrolled people/samples, sightings counts and database path."""
    return _tools.status(ctx.services)
