"""Seaway Bridges for Eva — official St. Lawrence Seaway bridge-status pages, keyless.

Tools (toolset ``bridges``):
- ``bridges_status``    current statuses (and closure notices) for all groups or one group
- ``bridges_closures``  planned bridge-closure notices published on the pages
- ``bridge_lookup``     find bridges by a name substring

CLI: ``eva seaway-bridges status | closures | lookup QUERY``.

The official pages are HTML only (no JSON API) on ``seaway-greatlakes.com`` and are cached
briefly in profile state (default 45 s). Five regional pages are covered: St. Catharines /
Thorold, Port Colborne, Salaberry / Beauharnois / Suroît, Montreal South Shore and Kahnawake.
Statuses are the site's own wording, normalised into ``available``, ``raising_soon``,
``unavailable`` or ``unknown``; nothing is estimated or invented.
"""

from __future__ import annotations

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .cli import GROUP_CHOICES
from .tools import ClosuresParams, LookupParams, StatusParams

plugin = Plugin()

TOOLSET = "bridges"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌉",
    summary="Current status of St. Lawrence Seaway bridges",
)
def bridges_status(ctx: ToolCall, args: StatusParams) -> object:
    """Current status of the official St. Lawrence Seaway bridges.

    `group='all'` (default) reads all five official regional pages; or pass one of
    'st-catharines-thorold', 'port-colborne', 'salaberry-beauharnois-suroit',
    'montreal-south-shore' or 'kahnawake'. `refresh=true` bypasses the short page cache
    (default 45 s) and fetches the page now.

    The source is HTML scraped from seaway-greatlakes.com (no API). Each bridge is
    {id, group, group_label, name, status, signal, state, available, raising_soon,
    raised_since, next_arrival, lift_forecast}. `status` is the site's raw wording (e.g.
    'Available', 'Available (raising soon)', 'Unavailable (raised since 17:40)', or null).
    `state` normalises it to 'available' (also true while raising soon), 'raising_soon',
    'unavailable' or 'unknown' (never reported as available); `available` is true only for
    'available'/'raising_soon'. `raised_since` is the HH:MM from "raised since HH:MM" when
    published. `next_arrival` is the HH:MM from the legacy "Next Arrival" line (null when
    '----' or absent); `lift_forecast` is the card-layout lift forecast text (e.g.
    'No anticipated bridge lifts') when present. `signal` is the page's colour cue
    (green/yellow/red) when it has one.

    Returns {generated_at, group, complete, bridge_count, closure_count, counts, bridges,
    closures, groups} where `counts` tallies the four states and `closures` repeats the
    planned closure notices. `groups` maps each group id to {label, url, ok, cached, stale,
    fetched_at, cache_age_seconds, bridge_count, closure_count, error?}. When stale is true
    the live refresh failed and the cached page is shown (`error` says why). With
    group='all', a group that could not be loaded is reported in `errors` with `complete:
    false` while the other groups are still returned; if every page fails the tool returns
    a fetch_failed error. Pages carry no server timestamp (the "Last refreshed at" line is
    the visitor's browser clock), so quote `fetched_at` as when Eva retrieved the page and
    treat the status as the site's published snapshot, not a guarantee.
    """
    return _tools.handle_status(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚧",
    summary="Planned St. Lawrence Seaway bridge closures",
)
def bridges_closures(ctx: ToolCall, args: ClosuresParams) -> object:
    """Planned bridge-closure notices published on the official Seaway pages.

    `group='all'` (default) reads all five pages; or pass one of 'st-catharines-thorold',
    'port-colborne', 'salaberry-beauharnois-suroit', 'montreal-south-shore', 'kahnawake'.
    `refresh=true` bypasses the short cache (default 45 s).

    Each notice is {id, closure_id, group, group_label, bridge, text, url}: `text` is the
    notice as published (e.g. 'Queenston St. (Bridge 4) Closure. JAN 6, 2027 - JAN 6, 2027,
    09:00 - 16:00.'), `bridge` is the name parsed from the start of the text when it follows
    the "X Closure. …" pattern (else null), and `url` is the link to the notice detail page
    on seaway-greatlakes.com (detail pages are NOT fetched by this plugin). Notices without
    a link appear with url null.

    Returns {generated_at, group, complete, count, closures, groups} with per-group cache
    metadata as in bridges_status. These are only the planned closures the site chooses to
    post — emergency, weather or short-notice bridge lifts may not appear here. With
    group='all' a failed group is listed in `errors` with `complete: false`; stale cache
    fallbacks are labelled `stale: true` with `error`.
    """
    return _tools.handle_closures(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Find a Seaway bridge by name substring",
)
def bridge_lookup(ctx: ToolCall, args: LookupParams) -> object:
    """Find St. Lawrence Seaway bridges whose name contains a substring.

    `query` is matched against bridge names case-, accent- and punctuation-insensitively
    (so 'recreo' matches 'Sainte-Catherine/RécréoParc Bridge', 'bridge 4' matches
    'Queenston St. (Bridge 4)', '19a' matches 'Mellanby Ave. (Bridge 19A)'). `group='all'`
    (default) searches all five pages; or pass one of 'st-catharines-thorold',
    'port-colborne', 'salaberry-beauharnois-suroit', 'montreal-south-shore', 'kahnawake'.
    `refresh=true` bypasses the short cache (default 45 s).

    Returns {generated_at, query, group, complete, count, matches, groups}: `matches` are
    full bridge records in the same shape as bridges_status, ranked exact name first, then
    prefix, then word-boundary, then substring, with group order breaking ties. `count` is
    0 with an empty `matches` list when no bridge name contains the substring (this is not
    an error). Blank or punctuation-only queries return an invalid_arguments error. Stale
    or failed groups are reflected in `groups` (`stale`/`error`) and `errors`. Lookup only
    covers the five bridge-status pages — it is not a general place search.
    """
    return _tools.handle_lookup(ctx.services, args)


# ── CLI: eva seaway-bridges status | closures | lookup ────────────────────────


@plugin.cli_command("seaway-bridges", "Official St. Lawrence Seaway bridge status")
def seaway_bridges(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "seaway-bridges status",
    "Current status of the official Seaway bridges (all groups or one)",
    arguments=(
        CliArgument(
            "--group",
            help="all, st-catharines-thorold, port-colborne, salaberry-beauharnois-suroit, "
                 "montreal-south-shore, kahnawake (aliases: sct, pc, sbs, m, k)",
            choices=GROUP_CHOICES,
            default="all",
        ),
        CliArgument("--refresh", flag=True, help="Bypass the cached page and fetch now"),
        CliArgument("--json", flag=True, help="Print JSON instead of text"),
    ),
)
def seaway_bridges_status(ctx: CliContext, args) -> CliResult:
    return _cli.status(ctx, args)


@plugin.cli_command(
    "seaway-bridges closures",
    "Planned bridge-closure notices published on the Seaway pages",
    arguments=(
        CliArgument(
            "--group",
            help="all, st-catharines-thorold, port-colborne, salaberry-beauharnois-suroit, "
                 "montreal-south-shore, kahnawake (aliases: sct, pc, sbs, m, k)",
            choices=GROUP_CHOICES,
            default="all",
        ),
        CliArgument("--refresh", flag=True, help="Bypass the cached page and fetch now"),
        CliArgument("--json", flag=True, help="Print JSON instead of text"),
    ),
)
def seaway_bridges_closures(ctx: CliContext, args) -> CliResult:
    return _cli.closures(ctx, args)


@plugin.cli_command(
    "seaway-bridges lookup",
    "Find Seaway bridges by name substring",
    arguments=(
        CliArgument("query", help="Bridge name substring (case/accent-insensitive)"),
        CliArgument(
            "--group",
            help="all, st-catharines-thorold, port-colborne, salaberry-beauharnois-suroit, "
                 "montreal-south-shore, kahnawake (aliases: sct, pc, sbs, m, k)",
            choices=GROUP_CHOICES,
            default="all",
        ),
        CliArgument("--refresh", flag=True, help="Bypass the cached page and fetch now"),
        CliArgument("--json", flag=True, help="Print JSON instead of text"),
    ),
)
def seaway_bridges_lookup(ctx: CliContext, args) -> CliResult:
    return _cli.lookup(ctx, args)


__all__ = [
    "ClosuresParams",
    "LookupParams",
    "StatusParams",
    "TOOLSET",
    "bridge_lookup",
    "bridges_closures",
    "bridges_status",
    "plugin",
    "seaway_bridges",
    "seaway_bridges_closures",
    "seaway_bridges_lookup",
    "seaway_bridges_status",
]
