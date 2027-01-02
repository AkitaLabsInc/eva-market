"""Comics Desk for Eva — xkcd latest, lookup and random comics."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import GetParams

plugin = Plugin()
TOOLSET = "comics-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📚",
    summary="xkcd source status, latest verified number, attribution and caveats",
)
def comics_status(ctx: ToolCall) -> object:
    """xkcd source status, latest verified comic, attribution and caveats (no network).

    Returns {ok, plugin, version, verified_at, checked_at, latest_verified_num,
    latest_verified, coverage, limits, attribution, license, sources, settings, caveats}.
    Verified live 2027-01-02: https://xkcd.com/info.0.json returned num 3345, title
    'Cover', date 2027-01-01; https://xkcd.com/1/info.0.json returned num 1, title
    'Barrel - Part 1', date 2006-01-01; missing numbers (e.g. 404, 9999999) return HTTP
    404. xkcd is by Randall Munroe under CC BY-NC 2.5 (https://xkcd.com/license.html):
    attribution required, noncommercial use only. There is no xkcd search API — only the
    latest JSON and per-number JSON endpoints exist. Call comics_latest for the current
    maximum number.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🆕",
    summary="Latest xkcd comic",
)
def comics_latest(ctx: ToolCall) -> object:
    """Fetch the latest xkcd comic from https://xkcd.com/info.0.json.

    Returns {ok, source:'xkcd', fetched_at, latest:true, num, title, date, alt, img,
    url, explain_url, transcript?, news?, link?}. `date` is YYYY-MM-DD; `alt` is part of
    the joke — present it with the title. `transcript` is omitted when xkcd returns an
    empty string. `url` is https://xkcd.com/{num}/ and `explain_url` is the community wiki
    https://www.explainxkcd.com/wiki/index.php/{num}. xkcd content is CC BY-NC 2.5
    (credit xkcd / Randall Munroe, no commercial reuse). Network/HTTP failures return
    ToolError with reasons network, http, not_found, too_large or bad_upstream_response.
    """
    return _tools.latest(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Fetch one xkcd comic by number",
)
def comics_get(ctx: ToolCall, args: GetParams) -> object:
    """Fetch one xkcd comic by number from https://xkcd.com/{num}/info.0.json.

    `num` is a positive integer (latest was 3345 on 2027-01-02). Numbers start at 1 but
    not every number exists — #404 is intentionally missing. A missing number returns
    ToolError reason not_found (with a hint to call comics_latest for the current
    maximum); invalid numbers are rejected before the request.

    Returns {ok, source:'xkcd', fetched_at, num, title, date, alt, img, url, explain_url,
    transcript?, news?, link?}. `transcript` is omitted when empty. xkcd has no search
    API; this tool only fetches a known number. xkcd content is CC BY-NC 2.5.
    """
    return _tools.get(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🎲",
    summary="Random xkcd comic",
)
def comics_random(ctx: ToolCall) -> object:
    """Fetch a random xkcd comic between #1 and the current latest number.

    Fetches https://xkcd.com/info.0.json to learn the latest number, picks a random number
    in 1..latest, then fetches its per-number JSON. If a pick returns 404 (missing comic),
    retries up to 3 picks before returning ToolError reason not_found.

    Returns the comics_get shape plus {random:true, latest_num}. xkcd content is
    CC BY-NC 2.5 — credit xkcd / Randall Munroe and do not use commercially. There is no
    xkcd search API.
    """
    return _tools.random(ctx.services)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "GetParams",
    "comics_get",
    "comics_latest",
    "comics_random",
    "comics_status",
    "plugin",
]
