"""Weather Alerts for Eva — official keyless US NWS and Canadian ECCC alert tools.

Tools (toolset ``weather-alerts``):
- ``alerts_active``      active alerts for a US state/territory/marine code or a Canadian
                         province/territory code, with an optional severity filter and limit
- ``alert_detail``       full detail for one alert by id (NWS or ECCC)
- ``alerts_for_point``   active alerts covering a latitude/longitude (NWS point query plus
                         an ECCC bounding-box query refined by point-in-polygon)

Data comes live from the public feeds on ``api.weather.gov`` (US NWS) and
``api.weather.gc.ca`` (Canada ECCC). No key, account, cookie, cache, file or background
work is used. ECCC publishes no CAP severity, so its normalized severity is derived from
``alert_type`` and marked ``severity_basis: "derived"``. This is not official advice.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from .tools import (
    ActiveParams,
    DetailParams,
    PointParams,
    handle_active,
    handle_detail,
    handle_point,
)

plugin = Plugin()

TOOLSET = "weather-alerts"


@plugin.tool(
    toolset=TOOLSET,
    emoji="⚠️",
    summary="Active weather alerts for a US state or Canadian province",
)
def alerts_active(ctx: ToolCall, args: ActiveParams) -> object:
    """Active official weather alerts for one US state/territory/marine area or one
    Canadian province/territory.

    `area` is a two-letter code: a US state/territory code ('NY', 'CA', 'PR'), an NWS
    marine area code ('PZ', 'GM'), or a Canadian province/territory code ('ON', 'BC',
    'YT'). US codes query the National Weather Service (api.weather.gov/alerts/active
    with ?area=...); Canadian codes query Environment and Climate Change Canada
    (api.weather.gc.ca weather-alerts items with ?province=...). One code maps to one
    feed.

    `severity` optionally filters by normalized severity: extreme, severe, moderate,
    minor or unknown, or a comma-separated list matching any ('severe,extreme').
    Matching is exact against the normalized value. For NWS the severity is the feed's
    own CAP severity; for ECCC it is derived from alert_type (warning=severe,
    watch=moderate, advisory/statement=minor, other=unknown) because ECCC publishes no
    CAP severity, and severity_basis is 'derived'.

    Returns {source, area, severity_filter, fetched_at, updated, total, count,
    excluded_inactive, alerts, notes}. `total` is the number of alerts matching the
    area and severity before `limit`; `count` is len(alerts). Each alert summary has
    id, source ('nws' or 'eccc'), event, headline, severity, severity_basis, urgency,
    certainty, status, alert_type, alert_code, area, province, sent, effective, onset,
    expires, ends, description (first 400 characters; description_truncated is true
    when cut) and detail_url. Summaries are ordered by severity (extreme first), then
    newest sent. `excluded_inactive` counts feed entries left out of this active
    listing (NWS status other than 'actual'; ECCC status 'ended'); alert_detail still
    fetches those by id. Call alert_detail with an alert's id for the full text and
    instructions. Feeds can lag, omit updates or be unavailable; results carry
    fetched_at. This is not official advice — follow local officials for life-safety
    decisions."""
    return handle_active(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📄",
    summary="Full details for one weather alert by id",
)
def alert_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Full details for one weather alert by id, from whichever official feed published it.

    `id` accepts the `id` returned by alerts_active or alerts_for_point: an NWS
    identifier ('urn:oid:...'), an ECCC item id (e.g. '2217..._fea1-1217'), an NWS or
    ECCC detail_url, or an explicit 'nws:<id>' / 'eccc:<id>' prefix.

    Returns {fetched_at, alert, notes}. `alert` carries the same fields as an
    alerts_active summary plus the full untruncated description, instruction (NWS
    only; null for ECCC) and risk_colour (ECCC only; null for NWS), with
    description_truncated false. Returns a not_found tool error when the feed has no
    such alert. Unlike the active listings, this can return an ended ECCC bulletin or
    a non-actual NWS entry, and notes say so. Not official advice."""
    return handle_detail(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="Weather alerts covering a latitude and longitude",
)
def alerts_for_point(ctx: ToolCall, args: PointParams) -> object:
    """Active weather alerts covering one latitude and longitude.

    Queries the NWS point endpoint (api.weather.gov/alerts/active?point=lat,lon) and,
    when the point lies inside ECCC's published extent, the ECCC weather-alerts
    collection with a small bounding box around the point, keeping only ECCC features
    whose polygon actually contains the point. The NWS feed covers the United States
    and its marine areas and returns HTTP 400 outside them; ECCC covers Canada.
    Results from both feeds are merged and each alert carries source 'nws' or 'eccc'.

    `lat` is decimal degrees north (-90 to 90); `lon` is decimal degrees east (-180
    to 180). Returns {latitude, longitude, fetched_at, sources_queried, count, alerts,
    errors, notes}. `alerts` are summaries with the same shape and ordering as
    alerts_active; `count` is len(alerts). If one feed fails while another answers, the
    alerts from the answering feed are returned and the failure is recorded in
    `errors`; if every queried feed fails the tool returns an upstream error. A
    near-border point can match alerts from both countries. Call alert_detail with an
    alert's id for the full text. Feeds can lag; not official advice."""
    return handle_point(ctx.services, args)


__all__ = [
    "ActiveParams",
    "DetailParams",
    "PointParams",
    "TOOLSET",
    "alert_detail",
    "alerts_active",
    "alerts_for_point",
    "plugin",
]
