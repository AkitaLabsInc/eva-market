"""Open Data Explorer for Eva — dataset discovery across public open-data portals.

Tools (toolset ``open-data-explorer``):
- ``odx_status``   configured portals, platforms and allowlisted hosts
- ``odx_search``   search one configured portal or all of them
- ``odx_dataset``  full CKAN metadata for one dataset

CLI: ``eva open-data status | search QUERY | dataset PORTAL ID``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DatasetParams, SearchParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "open-data-explorer"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗂️",
    summary="Show configured open-data portals",
)
def odx_status(ctx: ToolCall) -> object:
    """List configured open-data portals, platforms and allowed hosts.

    Returns {ok, count, portals, allowlist_hosts, platforms_supported, settings}.
    Each portal carries {id, name, platform, url, api_base, hosts}; platforms are
    ckan, socrata, arcgis and datagov. Built-in defaults cover open.canada.ca/data,
    data.gov.uk, catalog.data.gov, data.europa.eu, data.ontario.ca and open.toronto.ca;
    the `portals` JSON setting overrides them (https URLs only). settings reports
    whether portals were overridden, the HTTP timeout, result limits and the Data.gov
    API key source (never the key). Invalid portal configuration returns a tool error
    with reason invalid_portals_config.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search open-data portals for datasets",
)
def odx_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search public open-data portals for datasets and return provenance.

    `query` is required. `portal` optionally narrows to one configured portal by id,
    base URL or configured host; it is validated against the configured allowlist and
    arbitrary URLs are refused (portal_not_allowed). `limit` is 1-50 (default 10) for
    the merged result list; each searched portal is asked for up to `limit` rows and
    results are merged round-robin across portals, then capped.

    Returns {ok, query, limit, count, truncated, sources, results, provider}. Each
    result carries provenance {portal, portal_name, portal_url, platform, url,
    formats, license, license_url, id, name, title, description, organization,
    tags, metadata_modified}. sources lists each portal's contributed/fetched counts,
    its total when published, and error when a portal failed (partial failures are
    reported per source; all-portals failure returns a tool error). Data is metadata
    as published by each portal; respect each dataset's licence and terms.
    """
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📄",
    summary="Fetch CKAN dataset metadata",
)
def odx_dataset(ctx: ToolCall, args: DatasetParams) -> object:
    """Fetch full CKAN metadata for one dataset from a configured CKAN portal.

    `portal` is a configured CKAN portal id, base URL or host (allowlisted only);
    `id` is the CKAN dataset id or name from odx_search. Other platforms return a
    tool error with reason unsupported_platform (use odx_search). Returns {ok, id,
    name, title, description, description_truncated, portal, portal_name, platform,
    portal_url, url, formats, license, license_id, license_url, organization,
    metadata_created, metadata_modified, tags, resource_count, resources,
    resources_truncated, provider}. resources are capped at 100 with name, format,
    url, size and clipped description. Unknown datasets return reason not_found;
    malformed ids return invalid_dataset_id.
    """
    return _tools.handle_dataset(ctx.services, args)


__all__ = [
    "DatasetParams",
    "SearchParams",
    "TOOLSET",
    "odx_dataset",
    "odx_search",
    "odx_status",
    "plugin",
]
