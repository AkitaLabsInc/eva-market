"""Carib Open Data for Eva — federated search across Caribbean open-data portals.

Tools (toolset ``carib-open-data``):
- ``carib_status``    registry and settings summary
- ``carib_portals``   list portals with adapter, verification status and notes
- ``carib_search``    normalized search across enabled portals (or one portal)
- ``carib_dataset``   dataset detail for CKAN, DKAN, Drupal JSON:API and ArcGIS Hub

Portals without a confirmed public API are link-only and return a portal link with an
honest availability note. All requests use fixed registry base URLs over HTTPS; no key,
account, cache, telemetry or subprocess is used.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from .tools import (
    DatasetParams,
    PortalsParams,
    SearchParams,
    handle_dataset,
    handle_portals,
    handle_search,
    handle_status,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "carib-open-data"


@plugin.tool(toolset=TOOLSET, emoji="🏝️", summary="Caribbean open-data portal status and registry")
def carib_status(ctx: ToolCall) -> object:
    """Summarize the carib-open-data registry, adapters and settings.

    Returns {ok, plugin, version, adapter_types, portals, searchable_portals, settings,
    notes}. Each portal entry carries id, name, country, adapter, verified, availability,
    enabled and homepage. `searchable_portals` lists enabled portals with a real API
    adapter (link-only portals are excluded). No network request is made.
    """
    return handle_status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🗺️", summary="List Caribbean open-data portals and adapters")
def carib_portals(ctx: ToolCall, args: PortalsParams) -> object:
    """List the configured Caribbean open-data portals with provenance details.

    Returns {count, portals}. Each portal has id, name, country, adapter (ckan, dkan,
    drupal_jsonapi, arcgis or link_only), homepage, api_base, link_search_url, verified,
    availability, enabled, builtin and notes. `notes` states what was verified live and
    what is best-effort or link-only. `include_disabled` also lists portals turned off
    through the portals_json setting.
    """
    return handle_portals(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search Caribbean open-data portals")
def carib_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search enabled Caribbean open-data portals and return normalized results with provenance.

    `query` is the keyword text (1-200 characters). `portal` optionally restricts the
    search to one portal id: tt (Trinidad and Tobago, link-only by default), jm (Jamaica,
    DKAN), bb (Barbados, ArcGIS Hub), bs (Bahamas, link-only) or caricom (link-only).
    `limit` caps results requested per portal (1-50, default 10).

    Returns {query, portals_searched, count, results, portal_links, errors, fetched_at,
    notes}. Each result has portal, portal_name, id, title, url, formats, updated,
    licence, description (plus publisher and tags where the source provides them).
    Portal failures are recorded in `errors` without failing the other portals; if every
    searched portal fails the tool returns an upstream error. Link-only portals appear in
    `portal_links` with the page to open instead of being silently dropped. Use
    carib_dataset with a result's portal and id for details.
    """
    return handle_search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📄", summary="Dataset detail from a Caribbean portal")
def carib_dataset(ctx: ToolCall, args: DatasetParams) -> object:
    """Fetch dataset detail from one portal when its adapter supports detail lookups.

    `portal` is a portal id (tt, jm, bb, bs, caricom) and `id` is the identifier returned
    by carib_search. CKAN (package_show), DKAN (metastore dataset item) and ArcGIS Hub
    (Hub Search API item) are supported; link-only portals return a link_only tool error.

    Returns the normalized dataset fields (portal, portal_name, id, title, url,
    description, formats, updated, licence) plus publisher, tags, resources (title,
    format, url), notes, source and fetched_at. Description is capped at 2000 characters.
    """
    return handle_dataset(ctx.services, args)


__all__ = [
    "DatasetParams",
    "PortalsParams",
    "SearchParams",
    "TOOLSET",
    "carib_dataset",
    "carib_portals",
    "carib_search",
    "carib_status",
    "plugin",
]
