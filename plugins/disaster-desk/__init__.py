"""Disaster Desk for Eva — US and global declarations, alerts, ReliefWeb items and shelters."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import AlertsParams, DeclarationsParams, ReportsParams, SheltersParams

plugin = Plugin()
TOOLSET = "disaster-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚨",
    summary="Disaster sources, coverage, layers and disclaimers",
)
def disaster_status(ctx: ToolCall) -> object:
    """Verified disaster sources, endpoints, limits, settings and disclaimers.

    No network request. Returns {ok, plugin, version, verified_at, checked_at,
    sources, settings, disclaimers}. `sources` covers:
    - openfema: keyless OData DisasterDeclarationsSummaries (verified 2027-01-02;
      newest row FM-5680-HI dated 2026-12-29).
    - gdacs: keyless GDACS SEARCH (verified; alert levels Green/Orange/Red; event
      types EQ, TC, FL, VO, DR, WF; ignores its limit parameter, so results are
      capped locally).
    - reliefweb: API v1 decommissioned (HTTP 410); v2 requires a pre-approved
      appname (HTTP 403 without one) — status requires_appname until
      reliefweb_appname is configured.
    - fema_nss: FEMA National Shelter System FeatureServer; layer 0 Open Shelters
      (0 rows at check), layer 1 Closed Shelters (72,035), layer 5 Shelter
      Locations (71,938). A planning registry, not evacuation orders.
    Official emergency instructions and evacuation orders always prevail.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📜",
    summary="US FEMA disaster declarations",
)
def disaster_declarations(ctx: ToolCall, args: DeclarationsParams) -> object:
    """FEMA disaster declarations from OpenFEMA API v2 (US states, DC, territories).

    Queries DisasterDeclarationsSummaries with OData $filter on declarationDate >=
    (now - since_days), optional state eq 'XX' and optional substringof(incident_type,
    incidentType), $orderby=declarationDate desc and $top/$skip paging. Rows are
    deduplicated per declaration (OpenFEMA lists one row per designated area);
    designated_areas (up to 10) and designated_area_count are included.

    `state` 2-letter code; `incident_type` optional text; `since_days` 1-90
    (default 30); `limit` 1-25 (default 15). Returns {ok, fetched_at, source,
    filters, count, retrieved, rows_scanned, pages, declarations, note}. Each
    declaration is {id, disaster_number, title, state, type, incident_type,
    declaration_date, start, end, url, designated_areas, designated_area_count}.
    Dates are YYYY-MM-DD; `type` is FEMA's declarationType (DR/FM/EM). Data refreshes
    daily; verify with FEMA.
    """
    return _tools.declarations(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌍",
    summary="GDACS global disaster alerts",
)
def disaster_alerts(ctx: ToolCall, args: AlertsParams) -> object:
    """GDACS global hazard alerts (earthquakes, cyclones, floods, volcanoes, drought, wildfire).

    Queries geteventlist/SEARCH with fromDate/toDate (now - days .. today),
    alertlevel as a semicolon list derived from min_alert and eventlist as a comma
    list of types. GDACS ignored the limit parameter on 2027-01-02 (returned up to
    100 features), so results are capped locally and sorted by alert level
    (Red, Orange, Green) then newest from_date.

    `type` all or EQ/TC/FL/VO/DR/WF; `min_alert` Green, Orange (default) or Red;
    `days` 1-90 (default 30); `limit` 1-25 (default 15). Returns {ok, fetched_at,
    source, filters, count, retrieved, alerts, note}. Each alert is {id, type,
    episode_id, title, alert_level, severity, country, lat, lon, from_date,
    to_date, url, source:'GDACS'}. GDACS levels are model-derived global estimates;
    official local warnings and evacuation orders prevail.
    """
    return _tools.alerts(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📰",
    summary="ReliefWeb humanitarian disaster items",
)
def disaster_reports(ctx: ToolCall, args: ReportsParams) -> object:
    """ReliefWeb API v2 humanitarian disaster items (requires an approved appname).

    ReliefWeb v1 was decommissioned (HTTP 410 on 2027-01-02) and v2 rejects
    unapproved appnames with HTTP 403 AccessDeniedHttpException. When the
    reliefweb_appname plugin setting is empty this returns a ToolError with reason
    appname_required and makes no request. With an approved appname configured it
    queries /v2/disasters with appname, limit, profile=list, preset=latest and
    optional query[value] and filter (primary_country.iso3 for 3-letter codes,
    else country.name).

    Normalized items are {id, title, country, status, date, url, source:'ReliefWeb'}.
    `limit` 1-20 (default 15). Returns {ok, fetched_at, source, query, country,
    count, retrieved, reports, note}. Statuses are ReliefWeb's own (e.g. alert,
    ongoing, past); verify on reliefweb.int.
    """
    return _tools.reports(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏠",
    summary="FEMA National Shelter System lookup",
)
def disaster_shelters(ctx: ToolCall, args: SheltersParams) -> object:
    """FEMA National Shelter System shelters (US states, DC, territories).

    `open_only` (default true) queries FeatureServer layer 0 'Open Shelters';
    false queries layer 5 'Shelter Locations' (71,938 rows on 2027-01-02, mostly
    CLOSED facilities in FEMA's planning registry). Optional `state` (2-letter
    code) and/or `lat`+`lon`+`radius_km` (1-500 km) filter the ArcGIS query.

    Normalized shelters are {name, address, city, state, zip, lat, lon, status,
    phone, capacity, source:'FEMA NSS'}; status prefers shelter_status_code
    (OPEN/CLOSED) with the legacy status field as fallback; capacity prefers
    post_impact_capacity then evacuation_capacity. `limit` 1-25 (default 15).
    Returns {ok, fetched_at, source, open_only, layer, layer_name, filters, count,
    retrieved, truncated, shelters, note}. On 2027-01-02 layer 0 held 0 shelters
    (normal outside active shelter operations); NSS is a planning registry and may
    lag — confirm with local emergency management; official evacuation orders
    prevail.
    """
    return _tools.shelters(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "AlertsParams",
    "DeclarationsParams",
    "ReportsParams",
    "SheltersParams",
    "disaster_alerts",
    "disaster_declarations",
    "disaster_reports",
    "disaster_shelters",
    "disaster_status",
    "plugin",
]
