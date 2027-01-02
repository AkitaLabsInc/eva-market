"""Poetry Desk for Eva — PoetryDB poetry discovery, authors and random poems.

Tools (toolset ``poetry-desk``):
- ``poetry_status``   source, limits, licence, corpus notes and caveats (no network)
- ``poetry_authors``  author list with optional substring filter
- ``poetry_search``   poems by author, title and/or a single word of text
- ``poetry_random``   one to ten random poems

CLI: ``eva poetry status | authors | search | random``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import AuthorsParams, RandomParams, SearchParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "poetry-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📜",
    summary="Show Poetry Desk source, limits and caveats",
)
def poetry_status(ctx: ToolCall) -> object:
    """Report PoetryDB source, endpoints, limits, licence and caveats (no network).

    Makes no network request. Returns {ok, plugin, version, keyless, provider,
    source, docs, reference, endpoints, limits, settings, timeout_seconds,
    response_bytes_max, license, attribution, corpus, caveats, live_verified,
    notes}. PoetryDB is a small curated corpus of mostly public-domain classic
    poetry (129 authors in the live /author probe on 2027-01-02); coverage is
    uneven and texts are plain lines. Data is CC BY 4.0 (texts public domain).
    Search limits: 1-50 (default from default_search_limit, 20); authors 1-200;
    random 1-10.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="✍️",
    summary="List PoetryDB authors, optionally filtered",
)
def poetry_authors(ctx: ToolCall, args: AuthorsParams) -> object:
    """List PoetryDB authors, optionally filtered by a case-insensitive substring.

    `query` is an optional substring filter (e.g. 'Dickinson'); omit it for all
    authors. `limit` is 1-200 (default 200). Calls GET https://poetrydb.org/author
    (one request) and filters/sorts locally. Returns {ok, provider, query, limit,
    count, total, authors, attribution}; `total` is matches before the limit,
    `count` is returned. Unknown queries return an empty list, not an error.
    """
    return _tools.authors(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search PoetryDB poems by author, title or word",
)
def poetry_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search PoetryDB poems by author, title and/or a single word of text.

    Provide at least one of `author`, `title` or `text`. `author` and `title`
    are case-insensitive substring matches (e.g. author='Dickinson',
    title='Ozymandias'); combining author+title narrows to poems matching both.
    `text` must be a single word and matches whole-word in poem lines via
    PoetryDB's :word mode (multi-word text is rejected because plain /lines
    substring queries answered HTTP 503 in live probes on 2027-01-02). `limit`
    is 1-50 (omit for the default_search_limit setting, 20). One HTTPS GET to
    poetrydb.org. Returns {ok, provider, query: {author, title, text},
    text_mode, limit, count, limit_reached, poems, source_url, attribution}.
    Each poem is normalized to {title, author, lines[], linecount}: lines[] is
    plain text with empty strings for stanza breaks, and linecount excludes
    empty lines. No matches returns ok with count 0 and poems []. Data is
    PoetryDB CC BY 4.0; keep the attribution when sharing poems.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🎲",
    summary="Return random PoetryDB poem(s)",
)
def poetry_random(ctx: ToolCall, args: RandomParams) -> object:
    """Fetch one to ten random poems from PoetryDB.

    `count` is 1-10 (default 1; the plugin caps at 10 even though /random/20
    answered HTTP 200 on 2027-01-02). Calls GET https://poetrydb.org/random/{count}
    (one request). Returns {ok, provider, requested, count, poems, source_url,
    attribution}. Each poem is normalized to {title, author, lines[], linecount}
    (lines plain text, empty strings for stanza breaks). Data is PoetryDB
    CC BY 4.0; keep the attribution when sharing.
    """
    return _tools.random_poems(ctx.services, args)


__all__ = [
    "AuthorsParams",
    "RandomParams",
    "SearchParams",
    "TOOLSET",
    "plugin",
    "poetry_authors",
    "poetry_random",
    "poetry_search",
    "poetry_status",
]
