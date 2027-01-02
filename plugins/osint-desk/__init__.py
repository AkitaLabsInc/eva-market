"""OSINT Desk for Eva — multi-source open-source evidence lookup."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    ArchiveParams,
    DeepParams,
    GithubParams,
    GovDataParams,
    NewsParams,
    SearchParams,
    WikiParams,
)

plugin = Plugin()
TOOLSET = "osint-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧭",
    summary="OSINT source status, key presence and limits (no network, no secrets)",
)
def osint_status(ctx: ToolCall) -> object:
    """Configured OSINT sources, key presence (never values), limits and caveats.

    Returns {ok, plugin, version, checked_at, verified, verified_at, timeout_seconds,
    uses_sdk_http, sources, allowed_hosts, limits, settings, settings_errors, caveats,
    notes}. Per-source entries report host/endpoint, whether a key is required and
    present (and whether it came from settings or the environment), and exactly what
    was live-verified on 2027-01-02 — including the sources that could not be fully
    verified live (Brave/Tavily keyed shapes, Wayback CDX, authenticated GitHub code
    search) and catalog.data.gov's retired CKAN API (HTTP 404; the US portal uses its
    replacement JSON search instead). No network request is made.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔍",
    summary="Web search: DuckDuckGo Lite keyless, plus Brave/Tavily when configured",
)
def osint_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search the web and merge/dedupe results by URL.

    ``provider`` is auto (default: DuckDuckGo Lite plus Brave and Tavily when
    their keys are configured via settings or BRAVE_API_KEY/TAVILY_API_KEY),
    duckduckgo, brave or tavily. DuckDuckGo Lite HTML at
    https://lite.duckduckgo.com/lite/ is parsed keylessly; Brave uses GET
    https://api.search.brave.com/res/v1/web/search (X-Subscription-Token) and
    Tavily POST https://api.tavily.com/search (Bearer auth). ``limit`` is 1-20.
    Returns {query, provider, providers_ok, partial, errors, count, results} with
    each result normalized to {provider, providers, title, url, snippet, score?,
    published?}. An explicit keyed provider without a key is a ToolError; in auto
    mode a failing provider is reported with partial=true while others still return.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📰",
    summary="News search via GDELT DOC 2.0 and Google News RSS, deduplicated",
)
def osint_news(ctx: ToolCall, args: NewsParams) -> object:
    """Search news via GDELT DOC 2.0 artlist and Google News RSS.

    ``source`` is auto (both, default), gdelt or google. GDELT sends query,
    mode=artlist, format=json, maxrecords, timespan (15min|1h|24h|7d, default 24h)
    and sort=hybridrel to https://api.gdeltproject.org/api/v2/doc/doc; Google News
    uses https://news.google.com/rss/search (hl/gl/ceid) and has no timespan filter.
    Articles are normalized to {source, title, url, domain, published, ...} and
    deduplicated by URL (GDELT first). One failing source returns partial=true;
    all sources failing is a ToolError (HTTP 429 from GDELT is rate_limited).
    Both are public news indexes, not fact-checked sources.
    """
    return _tools.news(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📚",
    summary="Wikipedia search+summary and Wikidata relations with capped expansion",
)
def osint_wiki(ctx: ToolCall, args: WikiParams) -> object:
    """Search Wikipedia, attach intro summaries, and expand Wikidata relations.

    ``limit`` 1-10 (default 5) Wikipedia hits carry {title, pageid, snippet, url,
    summary?, wikidata_id?} from the MediaWiki API (list=search, then batched
    extracts|pageprops). The top Wikidata hit for the query (wbsearchentities) is
    fetched via Special:EntityData; its item-valued claims become
    {property, value_id} relations. ``depth`` 0-2 (default 1) controls rabbit-hole
    expansion: related entities are fetched breadth-first, cycle-safe, capped at
    5 relations per entity and 12 entities total. Secondary failures (summaries,
    Wikidata) are reported in warnings rather than failing the whole lookup.
    """
    return _tools.wiki(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📊",
    summary="Government datasets: Canada CKAN and catalog.data.gov search/detail",
)
def osint_govdata(ctx: ToolCall, args: GovDataParams) -> object:
    """Search or fetch government datasets on open.canada.ca and catalog.data.gov.

    Search mode needs ``query``; detail mode needs ``dataset_id`` plus an explicit
    ``portal`` (canada uses CKAN package_show; us searches the catalog JSON endpoint
    for an exact slug/id). Canada uses CKAN package_search/package_show on
    https://open.canada.ca/data/api/3/action. The catalog.data.gov CKAN API was
    retired (HTTP 404 verified 2027-01-02), so the us portal uses the replacement
    GET https://catalog.data.gov/search?_format=json&q=...&per_page=... and start
    is ignored there. ``portal`` auto searches both with partial-error reporting.
    Datasets normalize to {portal, title, name, id, description, organization, url,
    resources_count, modified}; Canada detail adds a resources list.
    """
    return _tools.govdata(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗄️",
    summary="Wayback CDX/availability and Internet Archive text search",
)
def osint_archive(ctx: ToolCall, args: ArchiveParams) -> object:
    """Look up web-archive captures or search Internet Archive items.

    ``mode`` cdx (default): Wayback CDX at https://web.archive.org/cdx/search/cdx
    for a host/URL query, with optional from_year/to_year, returning captures
    {timestamp, original, url, statuscode, mimetype, digest, length}. CDX could
    not be verified live on 2027-01-02 (timeouts) and is implemented from its
    documented header-row JSON shape. Mode availability: nearest snapshot from
    https://archive.org/wayback/available (optional digit timestamp). Mode ia:
    https://archive.org/advancedsearch.php full-text search returning
    {identifier, title, description, year, mediatype, url} documents. Archive
    captures can be incomplete or replay-shifted; treat them as leads.
    """
    return _tools.archive(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🐙",
    summary="GitHub repository/code search (code search needs a token)",
)
def osint_github(ctx: ToolCall, args: GithubParams) -> object:
    """Search GitHub repositories or code via the GitHub search API.

    ``mode`` repositories (default) hits GET /search/repositories with optional
    ``sort`` (best-match|stars|forks|updated, default best-match) and ``language``;
    mode code hits GET /search/code (fragments included when returned). The
    optional github_token setting or GITHUB_TOKEN env var is sent as a Bearer
    header and never echoed (only token_configured is reported); repository
    search works unauthenticated within tight rate limits, while code search
    without a token returns HTTP 401, surfaced as an auth ToolError. Results
    normalize to repository {full_name, url, description, stars, forks, language,
    updated_at, owner} or code {name, path, url, repository, fragments} rows with
    total_count/incomplete_results.
    """
    return _tools.github(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🕵️",
    summary="Evidence dossier: wiki relations + news + web + govdata in one bundle",
)
def osint_deep(ctx: ToolCall, args: DeepParams) -> object:
    """Build a structured OSINT evidence bundle for a query/entity.

    Combines four live sections in one call: wiki (Wikipedia results/summaries +
    Wikidata relations with ``depth`` 0-2 expansion), news (GDELT + Google News
    RSS, auto), web (auto providers) and govdata (auto portals), each capped at
    ``limit`` 1-10 items per section (default 5). Returns {query, fetched_at,
    partial, errors, sections{wiki,news,web,govdata}, counts, sources[{section,
    source, fetched_at, count}], caveats}. A failed section is recorded in errors
    with its section null; if every section fails the call is a ToolError. Nothing
    is synthesized or filled in — each section is that tool's own live result
    with its own fetched_at provenance.
    """
    return _tools.deep(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "ArchiveParams",
    "DeepParams",
    "GithubParams",
    "GovDataParams",
    "NewsParams",
    "SearchParams",
    "WikiParams",
    "osint_archive",
    "osint_deep",
    "osint_github",
    "osint_govdata",
    "osint_news",
    "osint_search",
    "osint_status",
    "osint_wiki",
    "plugin",
]
