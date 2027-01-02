"""USCG Notice for Eva — USCG marine notices, boating recalls and NWS marine alerts."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import UscgAlertsParams, UscgNoticesParams, UscgRecallsParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "uscg-notice"


@plugin.tool(toolset=TOOLSET, emoji="⚓", summary="USCG Notice sources, limits and safety caveats")
def uscg_status(ctx: ToolCall) -> object:
    """USCG Notice sources, limits, link-only items and safety caveats (no network).

    Returns {ok, plugin, version, keyless, coverage, sources, link_only,
    unavailable, timeout_seconds, limits, attribution, safety, disclaimers,
    caveats, notes}. Verified keyless sources (2027-01-02): NOAA/NWS active marine
    alerts (https://api.weather.gov/alerts/active?region_type=marine), NWS marine
    zones, USCG Boating Safety recalls HTML (https://uscgboating.org/content/recalls.php)
    and USCG NAVCEN Daily LNM XML
    (https://navcen.uscg.gov/sites/default/files/xml/lnms/LNM.xml).

    NOT a live distress or navigation service. For emergencies call VHF Channel 16
    (Mayday), 911 or the nearest Coast Guard unit. Official USCG broadcasts
    (VHF Ch 16/22, NAVTEX), Local Notices to Mariners and NWS marine warnings
    prevail. Weekly LNM PDFs, BNM and sector RSS are link-only; no USCG news RSS is
    verified keyless from this host.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="⚠️", summary="Active NWS marine alerts")
def uscg_alerts(ctx: ToolCall, args: UscgAlertsParams) -> object:
    """List active NOAA/NWS marine alerts, optionally filtered by area, zone or event.

    Reads https://api.weather.gov/alerts/active with status=actual&message_type=alert.
    Without area/zone it queries region_type=marine (all US marine zones); `area` is
    an NWS marine area code (AM, AN, GM, LC, LE, LH, LM, LO, LS, PH, PK, PM, PS, PZ,
    SL); `zone` is a marine zone id (e.g. ANZ335, LMZ740, PZZ135) and cannot be
    combined with area; `event` filters event names locally (case-insensitive
    substring, e.g. 'gale' or 'Small Craft Advisory'). `limit` is 1-25 (default 10).

    Returns {ok, filters, limit, count, matched, alerts, updated, source, url,
    attribution, note, safety}. Each alert is {id, event, event_codes, headline,
    severity, urgency, certainty, areas, area_desc, onset, effective, expires, ends,
    sent, description_short, instruction_short, sender, url, source: "NWS marine"}.

    CAVEAT: automatic public feed that may lag or omit updates — official NWS
    warnings/forecasts and USCG broadcasts prevail; not a distress service.
    Invalid area/zone/kind/limit → ToolError with reason `invalid_area`,
    `invalid_zone`, `invalid_request`, `invalid_query`, `invalid_limit`.
    """
    return _tools.alerts(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🛟", summary="USCG boating safety recalls")
def uscg_recalls(ctx: ToolCall, args: UscgRecallsParams) -> object:
    """List recent U.S. Coast Guard Boating Safety recalls (HTML table).

    Reads https://uscgboating.org/content/recalls.php (keyless HTML; no JSON/RSS feed
    was available on 2027-01-02). The page lists the 25 most recent recalls; this
    tool reads that first page only. `query` filters locally (case-insensitive
    substring over recall number, MIC, company, model, problem, opened date) and
    `limit` is 1-25 (default 10).

    Returns {ok, query, limit, count, matched, page_size, total_records, recalls,
    source, url, site, attribution, note, safety}. Each recall is {id, title,
    company, mic, model, date, summary, url, source: "USCG Boating Safety"}; url opens
    the recalls-details.php page with disposition, units and campaign dates.
    `total_records` is the site's full count (1,706 on 2027-01-02); `page_size` is the
    number of rows on the fetched page (25).

    Query matches only the latest page — no match is not proof an older recall does
    not exist. Malformed/changed HTML → ToolError `bad_upstream_response`.
    """
    return _tools.recalls(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="USCG NAVCEN LNM discrepancies and changes")
def uscg_notices(ctx: ToolCall, args: UscgNoticesParams) -> object:
    """List USCG NAVCEN daily LNM open discrepancies and temporary changes (XML).

    Reads https://navcen.uscg.gov/sites/default/files/xml/lnms/LNM.xml (~2.7 MB,
    WINDOWS-1252; keyless). `kind` is all, discrepancy or temporary; `district` is a
    USCG district number 1-20; `query` filters case-insensitively over aid name,
    waterway, status, chart, BNM reference, id and light-list number; `limit` is 1-20
    (default 10).

    Returns {ok, kind, district, query, limit, count, matched, totals: {discrepancies,
    temporary_changes, all}, lnm_week, notices, source, url, page, attribution, note,
    safety}. Each notice is {id, kind, aid_name, aid_type, district,
    light_list_number, waterway, latitude, longitude, status, chart: {number, name},
    bnm_reference, lnm_start, cross_reference, url, source: "USCG NAVCEN"}.

    CAVEAT: this XML contains only OPEN discrepancies and temporary changes — it is
    not the complete weekly Local Notice to Mariners. Weekly LNM PDFs, Broadcast
    Notices to Mariners and official broadcasts prevail; not a distress service.
    """
    return _tools.notices(ctx.services, args)


__all__ = [
    "TOOLSET",
    "UscgAlertsParams",
    "UscgNoticesParams",
    "UscgRecallsParams",
    "plugin",
    "uscg_alerts",
    "uscg_notices",
    "uscg_recalls",
    "uscg_status",
]
