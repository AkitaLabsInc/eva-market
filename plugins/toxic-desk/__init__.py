"""Toxic Desk for Eva — U.S. EPA Envirofacts TRI facilities, releases and Superfund sites."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import FacilitiesParams, ReleasesParams, SuperfundParams

plugin = Plugin()
TOOLSET = "toxic-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧪",
    summary="EPA Envirofacts sources, verified tables, limits and caveats",
)
def toxic_status(ctx: ToolCall) -> object:
    """EPA Envirofacts source status, verified tables, coverage, limits and caveats (no network).

    Returns {ok, plugin, version, verified_at, checked_at, coverage, limits,
    verified_tables, unavailable_tables, sources, settings, caveats, disclaimers}.
    Tools query the documented DMAP-EF REST API at https://data.epa.gov/dmapservice/:
    tri.tri_facility, tri.tri_reporting_form, tri.tri_release_qty and
    sems.envirofacts_site.

    Verified live 2027-01-02: https://enviro.epa.gov/enviro/efservice/ redirects (301) to
    https://data.epa.gov/efservice/. Legacy TRI_FACILITY, TRI_REPORTING_FORM and
    TRI_RELEASE_QTY work there, but SEMS_ACTIVE_SITES, TRI_REPORTING and TRI_RELEASE
    return HTTP 404 "The table is not available."; the verified replacements are
    sems.envirofacts_site, tri.tri_reporting_form and tri.tri_release_qty. TRI_REPORTING_FORM
    has no state_abbr column (the legacy filter silently returned non-CA rows), so releases
    filter state through the tri.tri_facility join. Latest reporting_year at check was 2025.
    Coverage: 50 states, DC, PR, VI, GU, AS and MP. TRI is self-reported annual data, not
    real-time, not an exposure assessment or medical advice; SEMS includes non-NPL and
    archived sites.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏭",
    summary="TRI facilities in a US state",
)
def toxic_facilities(ctx: ToolCall, args: FacilitiesParams) -> object:
    """List EPA Toxics Release Inventory (TRI) facilities in a state.

    `state` is a 2-letter USPS code (e.g. CA, NJ, PR); `query` optionally filters facility
    name by case-insensitive substring; `limit` 1-25 (default 15). Queries
    tri.tri_facility with the DMAP-EF REST API sorted by facility name.

    Returns {ok, fetched_at, source, state, query, count, limit, facilities, source_url,
    note}. Each facility is {source:'TRI', id, tri_facility_id, name, state, address?,
    city?, county?, zip?, lat?, lon?, closed?}. `lat`/`lon` are signed decimal degrees
    (EPA stores western longitudes as positive; they are normalized to negative west for US
    states and PR/VI/AS, while GU/MP stay positive). TRI_FACILITY includes facilities that
    reported at least once since 1987, closed ones included; a record is not evidence of
    current operation or releases. Invalid state -> ToolError reason invalid_state.
    """
    return _tools.facilities(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="☣️",
    summary="Top TRI release records in a US state",
)
def toxic_releases(ctx: ToolCall, args: ReleasesParams) -> object:
    """Top annual Toxics Release Inventory (TRI) release quantities for a state.

    `state` is a 2-letter USPS code; `chemical` optionally filters the TRI chemical name by
    case-insensitive substring; `year` is the TRI reporting year (default 2025, the latest
    year verified in Envirofacts on 2027-01-02); `limit` 1-25 (default 15). Joins
    tri.tri_reporting_form -> tri.tri_facility (state filter) -> tri.tri_release_qty and
    returns applicable numeric rows (release_na=0, total_release>=0) sorted highest first.

    Returns {ok, fetched_at, source, state, year, year_defaulted, chemical, count, limit,
    releases, source_url, note}. Each release is {source:'TRI', facility_id, facility?,
    city?, county?, state, chemical, medium, total_release, year?, basis?, doc_ctrl_num?}.
    `total_release` is the facility's self-reported annual on-site release for that medium,
    in pounds for most TRI chemicals and grams for dioxin/dioxin-like compounds (40 CFR Part
    372); it excludes off-site transfers and is not an exposure or health-risk estimate.
    Range-coded or not-applicable rows are excluded. Invalid state -> ToolError reason
    invalid_state; invalid/out-of-range year -> reason invalid_year.
    """
    return _tools.releases(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧹",
    summary="EPA SEMS/Superfund sites in a US state",
)
def toxic_superfund(ctx: ToolCall, args: SuperfundParams) -> object:
    """List EPA SEMS (Superfund/CERCLA) sites in a state.

    `state` is a 2-letter USPS code; `query` optionally filters the site name by
    case-insensitive substring; `limit` 1-25 (default 15). Queries
    sems.envirofacts_site with state filter fk_ref_state_code sorted by site_id.

    Returns {ok, fetched_at, source, state, query, count, limit, sites, source_url, note}.
    Each site is {source:'SEMS', site_id, epa_id?, name, state, address?, city?, county?,
    zip?, status?, npl_status_code?, non_npl_status?, lat?, lon?, archived?}. `status` is
    npl_status_name. SEMS includes NPL, non-NPL and archived records, so not every record
    is an active Superfund cleanup site; statuses can change. Invalid state -> ToolError
    reason invalid_state.
    """
    return _tools.superfund(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "FacilitiesParams",
    "ReleasesParams",
    "SuperfundParams",
    "plugin",
    "toxic_facilities",
    "toxic_releases",
    "toxic_status",
    "toxic_superfund",
]
