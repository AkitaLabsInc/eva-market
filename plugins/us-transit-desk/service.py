"""US Transit Desk service: per-agency static GTFS + GTFS-Realtime.

Generalizes the canada-transit-desk GTFS engine (stdlib csv/zipfile static
parsing, calendar/calendar_dates service-day evaluation, haversine
stops-near, next-departures, minimal GTFS-RT protobuf vehicle decode) to a
per-agency config table. Every agency below was probed live on 2027-01-02;
the ``verification_*`` strings record exactly what answered (byte counts,
parsed row counts, decoded vehicle counts, or the failure seen) so nothing
is claimed beyond what was observed.

Honesty rules enforced here:

- Agencies whose vehicle-positions feed cannot be verified (key-required
  without a configured key, no published realtime, licence-gated, or a
  misdirected endpoint) return a labelled health/key-missing/health-only
  result — positions are never invented.
- API keys (CTA ``key`` / 511 ``api_key`` query params, WMATA ``api_key`` header, MBTA optional ``api_key`` param) are read
  from plugin settings first, then the ``CTA_API_KEY`` / ``WMATA_API_KEY`` / ``SF511_API_KEY`` / ``MBTA_API_KEY``
  environment, are never echoed in any output, and are scrubbed from errors.
- Static GTFS is cached per agency in profile plugin state (small tables as
  JSON, ``stop_times.txt`` under the plugin data dir) for
  ``cache_ttl_seconds`` (default 86400; 0 disables). Service-day evaluation
  uses the feed's own ``agency_timezone`` when present, else the agency's
  configured default timezone.

Only public transit schedule/realtime information is used; no personal data.
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import time
import urllib.parse
import zipfile
from datetime import UTC, datetime, time as dt_time, timedelta, date as date_cls
from pathlib import Path
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

from . import gtfsrt
from .transport import FetchError, HttpTransport

VERSION = "0.1.0"
VERIFIED_AT = "2027-01-02"

NJ_TRANSIT_NOTE = "NJ Transit is intentionally not configured: its GTFS-Realtime needs daily-refresh tokens and no trivially verifiable static zip URL was found at probe time (guessed www.njtransit.com/gtfs/NJT_GTFS.zip paths 404'd), so it is omitted rather than fabricated. See README."

DEFAULT_CACHE_TTL = 86400
DEFAULT_TIMEOUT = 30
MAX_GTFS_ZIP_BYTES = 220 * 1024 * 1024  # CTA's verified zip alone is ~100 MB; WMATA bus is ~50 MB class
MAX_RT_BYTES = 16 * 1024 * 1024
DEFAULT_ROUTE_LIMIT = 50
MAX_ROUTE_LIMIT = 200
DEFAULT_NEAR_LIMIT = 20
MAX_NEAR_LIMIT = 100
DEFAULT_NEXT_LIMIT = 10
MAX_NEXT_LIMIT = 50
DEFAULT_REALTIME_LIMIT = 50
MAX_REALTIME_LIMIT = 500

WEEKDAY_FIELDS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

CAVEATS = [
    "Static GTFS is a snapshot feed per agency (feed_info date range in the feed summary); schedules can change between feed publications and do not reflect delays. Check transit_realtime for live vehicle positions where published.",
    "transit_next lists scheduled departures evaluated against calendar.txt + calendar_dates.txt for the agency service day (previous service day included for trips past midnight scheduled at 24:00+). It is not realtime-adjusted, and headway-based (frequencies.txt) trips are not expanded — agencies whose feed has frequencies.txt are flagged in the feed summary.",
    "GTFS-Realtime vehicle positions are decoded with a minimal protobuf wire parser; entities without a plausible position are skipped and counted, never invented. Trip-updates and alerts endpoints are health-only here (bytes + entity counts). Where a vehiclepositions feed is empty (header only), needs a key that is not configured, or is not published for an agency, transit_realtime says so explicitly.",
    "MTA NYC: the configured static feed is the subway GTFS zip and the configured realtime feeds are MTA bus (OBANYC). MTA subway GTFS-RT line feeds contain VehiclePosition entities with trip/stop/status/timestamp but no standard Position latitude/longitude (inter-station estimates live in the NYCT extension), so subway vehicles are skipped as no-position by the decoder instead of being given invented coordinates. Bus static GTFS is published as six borough zips, not one combined feed.",
    "API keys: CTA (?key= param), SF 511 (api_key= param) and WMATA (api_key header, static AND realtime) are required for their feeds; MBTA's key is optional for the standard .pb CDN feeds. Valley Metro, MTS-san-diego, Metro Houston, TriMet and Dallas DART realtime need vendor/portal keys or appIDs that this plugin does not configure (and LA Metro's Swiftly feeds need a Swiftly Authorization key), so those agencies degrade to static-only / health-only results — no vendor key embedded in a public URL is reused.",
    "NJ Transit is intentionally omitted: its GTFS-Realtime requires daily-refresh tokens (excluded) and no trivially verifiable static GTFS zip was found at probe time. See the README.",
    "Public transit information only; schedules and realtime positions can lag or be wrong and are not for safety-critical use.",
]

# ---------------------------------------------------------------------------
# Per-agency configuration. Counts in ``verification_*`` are parsed data rows
# (header excluded) from the zips actually downloaded on 2027-01-02.
# ---------------------------------------------------------------------------

AGENCIES: dict[str, dict[str, Any]] = {
    "mta-nyc": {
        "label": "MTA New York City Transit (MTA NYC)",
        "short_name": "MTA",
        "timezone": "America/New_York",
        "page_url": "https://mta.info/developers",
        "static_urls": ["https://rrgtfsfeeds.s3.amazonaws.com/gtfs_subway.zip"],
        "static_provenance": "direct agency feed (MTA developer resources regular subway GTFS zip on rrgtfsfeeds S3; an hourly supplemented zip also exists at gtfs_supplemented.zip). Bus schedules are published as six separate borough zips (gtfs_bx/gtfs_b/gtfs_m/gtfs_q/gtfs_si/gtfs_busco on the same host) and are not combined into this one static feed, so transit_routes/stops/next for mta-nyc cover the subway feed; bus realtime route ids refer to the bus feeds.",
        "verification_static": "2027-01-02: HTTP 200 application/zip, 5606305 bytes; parsed 29 routes / 1488 stops / 20310 trips / 562943 stop_times (subway feed). A borough bus zip probed for reference (gtfs_bx.zip: 307 routes / 1895 stops / 41156 trips) is not the configured static feed.",
        "verification_rt": "2027-01-02: bus VehiclePositions keyless at https://gtfsrt.prod.obanyc.com/vehiclePositions HTTP 200, 311623 bytes; decoded 2302 vehicles. tripUpdates 4226 entities, alerts 81 entities — health-only. Subway line feeds (api-endpoint.mta.info nyct/gtfs, gtfs-ace, gtfs-bdfm, gtfs-g, gtfs-jz, gtfs-l, gtfs-nqrw, gtfs-si) all verified HTTP 200: each mixes TripUpdate entities with VehiclePosition entities that carry trip/stop/status/timestamp but NO Position (no latitude/longitude — train estimates between stations in the NYCT extension, not standard coordinates), so the minimal decoder correctly skips them as no-position (base feed: 179 trip updates + 105 vehicle positions + 1 alert of 285 entities) and no subway coordinates are invented. camsys/*-alerts paths returned HTTP 403 Missing Authentication Token and are not configured.",
        "rt_vehiclepositions": "https://gtfsrt.prod.obanyc.com/vehiclePositions",
        "rt_tripupdates": "https://gtfsrt.prod.obanyc.com/tripUpdates",
        "rt_alerts": "https://gtfsrt.prod.obanyc.com/alerts",
        "rt_auth": None,
        "rt_note": "Configured realtime above is MTA bus (OBANYC/BusTime feeds). Subway GTFS-RT line feeds were verified separately (see verification_rt): their VehiclePosition entities have no standard Position coordinates, so subway vehicles decode as skipped/no-position rather than as invented map coordinates; subway trip updates are not decoded here beyond entity counts.",
    },
    "septa-bus": {
        "label": "SEPTA Bus (Southeastern Pennsylvania Transportation Authority)",
        "short_name": "SEPTA Bus",
        "timezone": "America/New_York",
        "page_url": "https://www3.septa.org/developer/",
        "static_urls": ["https://www3.septa.org/developer/google_bus.zip"],
        "static_provenance": "direct agency feed (SEPTA developer page)",
        "verification_static": "2027-01-02: HTTP 200, 25329633 bytes; parsed 168 routes / 14074 stops / 43445 trips / 2687905 stop_times.",
        "verification_rt": "2027-01-02: keyless rtVehiclePosition.pb HTTP 200, 69667 bytes; decoded 880 vehicles. rtTripUpdates.pb 1173 entities, rtServiceAlerts.pb 94 entities — health-only.",
        "rt_vehiclepositions": "https://www3.septa.org/gtfsrt/septa-pa-us/Vehicle/rtVehiclePosition.pb",
        "rt_tripupdates": "https://www3.septa.org/gtfsrt/septa-pa-us/Trip/rtTripUpdates.pb",
        "rt_alerts": "https://www3.septa.org/gtfsrt/septa-pa-us/Service/rtServiceAlerts.pb",
        "rt_auth": None,
    },
    "septa-rail": {
        "label": "SEPTA Regional Rail",
        "short_name": "SEPTA Rail",
        "timezone": "America/New_York",
        "page_url": "https://www3.septa.org/developer/",
        "static_urls": ["https://www3.septa.org/developer/google_rail.zip"],
        "static_provenance": "direct agency feed (SEPTA developer page)",
        "verification_static": "2027-01-02: HTTP 200, 655925 bytes; parsed 13 routes / 156 stops / 1321 trips / 19926 stop_times.",
        "verification_rt": "2027-01-02: keyless rtVehiclePosition.pb HTTP 200, 4039 bytes; decoded 33 vehicles. rtTripUpdates.pb 33 entities, rtServiceAlerts.pb 8 entities — health-only.",
        "rt_vehiclepositions": "https://www3.septa.org/gtfsrt/septarail-pa-us/Vehicle/rtVehiclePosition.pb",
        "rt_tripupdates": "https://www3.septa.org/gtfsrt/septarail-pa-us/Trip/rtTripUpdates.pb",
        "rt_alerts": "https://www3.septa.org/gtfsrt/septarail-pa-us/Service/rtServiceAlerts.pb",
        "rt_auth": None,
    },
    "king-county-metro": {
        "label": "King County Metro (Seattle)",
        "short_name": "King County Metro",
        "timezone": "America/Los_Angeles",
        "page_url": "https://metro.kingcounty.gov/",
        "static_urls": ["https://metro.kingcounty.gov/GTFS/google_transit.zip"],
        "static_provenance": "direct agency feed (King County Metro GTFS host)",
        "verification_static": "2027-01-02: HTTP 200, 10948960 bytes; parsed 142 routes / 6271 stops / 31695 trips / 1105537 stop_times (4 agency rows in agency.txt).",
        "verification_rt": "2027-01-02: keyless S3 vehiclepositions.pb HTTP 200, 40591 bytes; decoded 418 vehicles. tripupdates.pb 903 entities, alerts.pb 53 entities — health-only.",
        "rt_vehiclepositions": "https://s3.amazonaws.com/kcm-alerts-realtime-prod/vehiclepositions.pb",
        "rt_tripupdates": "https://s3.amazonaws.com/kcm-alerts-realtime-prod/tripupdates.pb",
        "rt_alerts": "https://s3.amazonaws.com/kcm-alerts-realtime-prod/alerts.pb",
        "rt_auth": None,
    },
    "la-metro-bus": {
        "label": "LA Metro Bus (Los Angeles)",
        "short_name": "LA Metro Bus",
        "timezone": "America/Los_Angeles",
        "page_url": "https://developer.metro.net/gtfs-schedule-data/",
        "static_urls": ["https://gitlab.com/LACMTA/gtfs_bus/raw/weekly-updated-service/gtfs_bus.zip"],
        "static_provenance": "direct agency feed (GitLab LACMTA/gtfs_bus weekly-updated-service branch zip gtfs_bus.zip, per Metro's GTFS schedule-data page: weekly branch carries the base feed with an updated calendar_dates.txt)",
        "verification_static": "2027-01-02: HTTP 200, 22189864 bytes; parsed 113 routes / 11900 stops / 33069 trips / 2103116 stop_times.",
        "verification_rt": "2027-01-02: Swiftly realtime https://api.goswift.ly/real-time/lametro/gtfs-rt-vehicle-positions returned HTTP 401 {\"errorCode\":401,\"errorMessage\":\"Invalid Credentials\"} with no credentials and with a dummy Authorization header. Swiftly serves LA Metro GTFS-RT only with a free Swiftly API key (Authorization header, requested via goswift.ly/realtime-api-key); this plugin configures no Swiftly key setting, so la-metro-bus realtime is health-only and invents no positions. The endpoints below are health-probed (401) so the failure stays visible.",
        "rt_vehiclepositions": "https://api.goswift.ly/real-time/lametro/gtfs-rt-vehicle-positions",
        "rt_tripupdates": "https://api.goswift.ly/real-time/lametro/gtfs-rt-trip-updates",
        "rt_alerts": "https://api.goswift.ly/real-time/lametro/gtfs-rt-alerts",
        "rt_auth": None,
        "rt_health_only": True,
    },
    "la-metro-rail": {
        "label": "LA Metro Rail (Los Angeles)",
        "short_name": "LA Metro Rail",
        "timezone": "America/Los_Angeles",
        "page_url": "https://developer.metro.net/gtfs-schedule-data/",
        "static_urls": ["https://gitlab.com/LACMTA/gtfs_rail/raw/master/gtfs_rail.zip"],
        "static_provenance": "direct agency feed (GitLab LACMTA/gtfs_rail master branch zip gtfs_rail.zip — the evergreen link documented in the repo README; rail is updated daily)",
        "verification_static": "2027-01-02: HTTP 200, 1406754 bytes; parsed 6 routes / 463 stops / 8166 trips / 167743 stop_times.",
        "verification_rt": "2027-01-02: Swiftly realtime https://api.goswift.ly/real-time/lametro-rail/gtfs-rt-vehicle-positions returned HTTP 401 Invalid Credentials (same as bus). A free Swiftly API key (Authorization header) is required; none is configured here, so realtime is health-only with the 401 visible in health probes.",
        "rt_vehiclepositions": "https://api.goswift.ly/real-time/lametro-rail/gtfs-rt-vehicle-positions",
        "rt_tripupdates": "https://api.goswift.ly/real-time/lametro-rail/gtfs-rt-trip-updates",
        "rt_alerts": "https://api.goswift.ly/real-time/lametro-rail/gtfs-rt-alerts",
        "rt_auth": None,
        "rt_health_only": True,
    },
    "capmetro": {
        "label": "CapMetro (Austin)",
        "short_name": "CapMetro",
        "timezone": "America/Chicago",
        "page_url": "https://www.capmetro.org/metrolabs/",
        "static_urls": ["https://data.texas.gov/download/r4v4-vz24/application%2Fzip"],
        "static_provenance": "direct agency feed via the State of Texas Open Data Portal (Socrata download r4v4-vz24, linked from CapMetro developer resources; 302-redirects to a presigned S3 object — redirect following is allow-listed to *.amazonaws.com for this agency only)",
        "verification_static": "2027-01-02: HTTP 200 after redirect, 47780104 bytes; parsed 71 routes / 2356 stops / 35698 trips / 1197075 stop_times. No calendar.txt in the zip — services come from calendar_dates.txt (611 rows, handled).",
        "verification_rt": "2027-01-02: keyless vehiclepositions download (data.texas.gov eiei-9rpf) HTTP 200 after redirect, 24246 bytes; decoded 261 vehicles. tripupdates (rmk2-acnw) 1518 entities — health-only. No verified alerts dataset id was found on the portal, so alerts is not configured.",
        "rt_vehiclepositions": "https://data.texas.gov/download/eiei-9rpf/application%2Foctet-stream",
        "rt_tripupdates": "https://data.texas.gov/download/rmk2-acnw/application%2Foctet-stream",
        "rt_alerts": None,
        "rt_auth": None,
        "redirect_suffixes": (".amazonaws.com",),
    },
    "mbta": {
        "label": "MBTA (Boston)",
        "short_name": "MBTA",
        "timezone": "America/New_York",
        "page_url": "https://www.mbta.com/developers/gtfs-realtime",
        "static_urls": ["https://cdn.mbta.com/MBTA_GTFS.zip"],
        "static_provenance": "direct agency feed (MBTA CDN)",
        "verification_static": "2027-01-02: HTTP 200, 25129746 bytes; parsed 398 routes / 10320 stops / 119122 trips / 3251303 stop_times (2 agency rows incl. Cape Cod RTA).",
        "verification_rt": "2027-01-02: keyless standard protobuf feeds HTTP 200 — VehiclePositions.pb decoded 461 vehicles, TripUpdates.pb 995 entities, Alerts.pb 82 entities (health-only for TU/alerts). The guessed /realtime/gtfsrt/*.pb paths 403 ('Missing Authentication Token'); the documented /realtime/{VehiclePositions,TripUpdates,Alerts}.pb paths are configured. The .pb CDN feeds answer identically with a dummy api_key parameter (464 decoded in a repeat probe), so mbta_api_key is OPTIONAL here: when set it is sent as the api_key parameter (V3-style) and redacted in display URLs; when unset the keyless standard feeds are used and no key_missing result is produced.",
        "rt_vehiclepositions": "https://cdn.mbta.com/realtime/VehiclePositions.pb",
        "rt_tripupdates": "https://cdn.mbta.com/realtime/TripUpdates.pb",
        "rt_alerts": "https://cdn.mbta.com/realtime/Alerts.pb",
        "rt_auth": "mbta_api_key",
        "rt_optional_auth": True,
    },
    "cta": {
        "label": "Chicago Transit Authority (CTA)",
        "short_name": "CTA",
        "timezone": "America/Chicago",
        "page_url": "https://www.transitchicago.com/developers/",
        "static_urls": ["https://www.transitchicago.com/downloads/sch_data/google_transit.zip"],
        "static_provenance": "direct agency feed (CTA downloads)",
        "verification_static": "2027-01-02: HTTP 200, 99954395 bytes (the largest zip in this plugin; 220 MB download cap); parsed 132 routes / 11146 stops / 96361 trips / 5933500 stop_times. frequencies.txt is header-only (0 rows) and there is no feed_info.txt (handled).",
        "verification_rt": "2027-01-02: https://transitdata.transitchicago.com/GtfsRealtime/VehiclePositions.pb requires the free CTA beta key as the ?key= query parameter: no key returned an XML error document (errCd 100), a dummy key returned errCd 101 'Invalid API key.' (TripUpdates/ServiceAlerts likewise). Set cta_api_key (or CTA_API_KEY env); without it transit_realtime returns the labelled key-missing result and never calls the endpoint. .json variants of the same feeds exist; the protobuf .pb feeds are configured with the key param appended (displayed as key=***).",
        "rt_vehiclepositions": "https://transitdata.transitchicago.com/GtfsRealtime/VehiclePositions.pb",
        "rt_tripupdates": "https://transitdata.transitchicago.com/GtfsRealtime/TripUpdates.pb",
        "rt_alerts": "https://transitdata.transitchicago.com/GtfsRealtime/ServiceAlerts.pb",
        "rt_auth": "cta_api_key",
    },
    "wmata-bus": {
        "label": "WMATA Bus (Washington Metro)",
        "short_name": "WMATA Bus",
        "timezone": "America/New_York",
        "page_url": "https://developer.wmata.com/",
        "static_urls": ["https://api.wmata.com/gtfs/bus-gtfs-static.zip"],
        "static_provenance": "direct agency feed (WMATA developer portal GTFS static zip, api_key header required — GET only; HEAD on this URL 404s)",
        "verification_static": "2027-01-02: static zip without a key returned HTTP 401 'Access denied due to missing subscription key'. The zip is keyed (header api_key) like every WMATA GTFS feed, so wmata tools return the labelled key_missing result (including static tools) until wmata_api_key / WMATA_API_KEY is set. No counts are claimed.",
        "verification_rt": "2027-01-02: bus-gtfsrt-vehiclepositions.pb without a key HTTP 401 missing subscription key; with a dummy api_key header HTTP 401 'invalid subscription key'. Set wmata_api_key (or WMATA_API_KEY env); the key is sent only as the api_key header to api.wmata.com and never echoed.",
        "rt_vehiclepositions": "https://api.wmata.com/gtfs/bus-gtfsrt-vehiclepositions.pb",
        "rt_tripupdates": "https://api.wmata.com/gtfs/bus-gtfsrt-tripupdates.pb",
        "rt_alerts": "https://api.wmata.com/gtfs/bus-gtfsrt-alerts.pb",
        "rt_auth": "wmata_api_key",
        "static_auth": "wmata_api_key",
    },
    "wmata-rail": {
        "label": "WMATA Rail (Washington Metro)",
        "short_name": "WMATA Rail",
        "timezone": "America/New_York",
        "page_url": "https://developer.wmata.com/",
        "static_urls": ["https://api.wmata.com/gtfs/rail-gtfs-static.zip"],
        "static_provenance": "direct agency feed (WMATA developer portal GTFS static zip, api_key header required — GET only; HEAD on this URL 404s)",
        "verification_static": "2027-01-02: static zip without a key returned HTTP 401 'Access denied due to missing subscription key' (same as bus). Keyed incl. static; tools return labelled key_missing until wmata_api_key / WMATA_API_KEY is set. No counts are claimed.",
        "verification_rt": "2027-01-02: rail-gtfsrt-vehiclepositions.pb without a key HTTP 401 missing subscription key (dummy-key header likewise rejected on the bus feed). Set wmata_api_key; sent only as the api_key header to api.wmata.com, never echoed.",
        "rt_vehiclepositions": "https://api.wmata.com/gtfs/rail-gtfsrt-vehiclepositions.pb",
        "rt_tripupdates": "https://api.wmata.com/gtfs/rail-gtfsrt-tripupdates.pb",
        "rt_alerts": "https://api.wmata.com/gtfs/rail-gtfsrt-alerts.pb",
        "rt_auth": "wmata_api_key",
        "static_auth": "wmata_api_key",
    },
    "bart": {
        "label": "BART (Bay Area Rapid Transit)",
        "short_name": "BART",
        "timezone": "America/Los_Angeles",
        "page_url": "https://www.bart.gov/schedules/developers/gtfs-realtime",
        "static_urls": ["https://bart.gov/dev/schedules/google_transit.zip"],
        "static_provenance": "direct agency feed (BART GTFS permalink, no registration)",
        "verification_static": "2027-01-02: HTTP 200, 767097 bytes; parsed 14 routes / 291 stops / 2689 trips / 37825 stop_times.",
        "verification_rt": "2027-01-02: BART publishes no vehiclepositions feed — guessed vehiclepositions.pb / tripupdates.pb / alerts.pb under /gtfsrt/ all 404'd. The documented feeds are tripupdate.aspx (HTTP 200, 31765 bytes, 70 trip-update entities — health-only here) and alerts.aspx (HTTP 200, header-only 15 bytes, 0 entities). transit_realtime(bart) is therefore health-only by design and invents no train positions.",
        "rt_vehiclepositions": None,
        "rt_tripupdates": "https://api.bart.gov/gtfsrt/tripupdate.aspx",
        "rt_alerts": "https://api.bart.gov/gtfsrt/alerts.aspx",
        "rt_auth": None,
        "rt_health_only": True,
    },
    "sf-muni": {
        "label": "SF Muni (San Francisco Municipal Transportation Agency)",
        "short_name": "SF Muni",
        "timezone": "America/Los_Angeles",
        "page_url": "https://511.org/open-data/transit",
        "static_urls": ["https://muni-gtfs.apps.sfmta.com/data/muni_gtfs-current.zip"],
        "static_provenance": "direct agency feed (SFMTA GTFS host; the 511.org datafeeds variant of the same feed needs the 511 key, so the keyless SFMTA-hosted current zip is configured for static)",
        "verification_static": "2027-01-02: HTTP 200, 8826905 bytes; parsed 68 routes / 3240 stops / 34668 trips / 1302039 stop_times.",
        "verification_rt": "2027-01-02: 511.org GTFS-Realtime requires the free 511 API key as the api_key query parameter: vehiclepositions?format=pb&agency=SF without a key returned HTTP 401 'The API key is not provided.', with a dummy key HTTP 401 'This API key provided is invalid.' (tripupdates and servicealerts likewise). Set sf511_api_key (or SF511_API_KEY env); without it transit_realtime returns the labelled key-missing result and never calls the endpoint. Displayed endpoints redact the key as api_key=***.",
        "rt_vehiclepositions": "https://api.511.org/transit/vehiclepositions?format=pb&agency=SF",
        "rt_tripupdates": "https://api.511.org/transit/tripupdates?format=pb&agency=SF",
        "rt_alerts": "https://api.511.org/transit/servicealerts?format=pb&agency=SF",
        "rt_auth": "sf511_api_key",
    },
    "rtd-denver": {
        "label": "RTD Denver (Regional Transportation District)",
        "short_name": "RTD",
        "timezone": "America/Denver",
        "page_url": "https://www.rtd-denver.com/open-records/open-spatial-information/real-time-feeds",
        "static_urls": ["https://rtd-denver.com/files/gtfs/google_transit.zip"],
        "static_provenance": "direct agency feed (RTD GTFS download page; google_transit.zip is the standard schedule-only feed)",
        "verification_static": "2027-01-02: HTTP 200, 21378227 bytes; parsed 132 routes / 8179 stops / 44475 trips / 1666745 stop_times.",
        "verification_rt": "2027-01-02: keyless new canonical VehiclePosition.pb (open-data.rtd-denver.com/files/gtfs-rt/rtd/) HTTP 200, 37316 bytes; decoded 423 vehicles. TripUpdate.pb 527 entities, Alerts.pb 80 entities — health-only. The pre-2025 rtd-denver.com/files/gtfs-rt/ path served identical bytes at probe time but the new canonical host is configured.",
        "rt_vehiclepositions": "https://open-data.rtd-denver.com/files/gtfs-rt/rtd/VehiclePosition.pb",
        "rt_tripupdates": "https://open-data.rtd-denver.com/files/gtfs-rt/rtd/TripUpdate.pb",
        "rt_alerts": "https://open-data.rtd-denver.com/files/gtfs-rt/rtd/Alerts.pb",
        "rt_auth": None,
    },
    "dart-dallas": {
        "label": "DART Dallas (Dallas Area Rapid Transit)",
        "short_name": "DART Dallas",
        "timezone": "America/Chicago",
        "page_url": "https://dart.developer.azure-api.net/",
        "static_urls": ["https://dart.org/transitdata/latest/google_transit.zip"],
        "static_provenance": "direct agency feed (DART fixed-route schedule page 'Latest Schedule' link; Transitland/MobilityData catalogue the same producer URL)",
        "verification_static": "2027-01-02: HTTP 200, 8208585 bytes; parsed 92 routes / 6982 stops / 19325 trips / 947400 stop_times.",
        "verification_rt": "2027-01-02: no public keyless GTFS-RT protobuf URL verified for Dallas DART — realtime is offered through DART's Azure API Management developer portal (subscription key), and no feed URL is published in the Transitland/MobilityData records. Note ridedart.com GTFS/GTFS-RT feeds belong to Des Moines DART (Iowa), NOT Dallas, and are deliberately not claimed here. transit_realtime(dart-dallas) is health-only and invents no positions.",
        "rt_vehiclepositions": None,
        "rt_tripupdates": None,
        "rt_alerts": None,
        "rt_auth": None,
        "rt_health_only": True,
    },
    "marta-atlanta": {
        "label": "MARTA (Atlanta)",
        "short_name": "MARTA",
        "timezone": "America/New_York",
        "page_url": "https://www.itsmarta.com/",
        "static_urls": ["https://itsmarta.com/google_transit_feed/google_transit.zip"],
        "static_provenance": "direct agency feed (MARTA-published google_transit.zip, also the Transitland/MobilityData catalogued URL)",
        "verification_static": "2027-01-02: HTTP 200, 31705702 bytes; parsed 86 routes / 7033 stops / 60372 trips / 2758455 stop_times.",
        "verification_rt": "2027-01-02: keyless vehiclepositions.pb HTTP 200, 12107 bytes; decoded 148 vehicles. tripupdate/tripupdates.pb 486 entities — health-only. alert/alerts.pb HTTP 200 but header-only (15 bytes, 0 entities) at probe — configured and reported honestly.",
        "rt_vehiclepositions": "https://gtfs-rt.itsmarta.com/TMGTFSRealTimeWebService/vehicle/vehiclepositions.pb",
        "rt_tripupdates": "https://gtfs-rt.itsmarta.com/TMGTFSRealTimeWebService/tripupdate/tripupdates.pb",
        "rt_alerts": "https://gtfs-rt.itsmarta.com/TMGTFSRealTimeWebService/alert/alerts.pb",
        "rt_auth": None,
    },
    "valley-metro-phoenix": {
        "label": "Valley Metro Phoenix",
        "short_name": "Valley Metro",
        "timezone": "America/Phoenix",
        "page_url": "https://www.valleymetro.org/contact/developers-resources",
        "static_urls": [],
        "static_probe_urls": ["https://www.phoenixopendata.com/dataset/3eae9a4a-98b9-40c8-8df7-8c00c1756235/resource/28ccc0a5-49c8-495c-b91f-193de5ce2cb7/download/googletransit.zip"],
        "static_provenance": "status-only entry: the catalogued producer URL is the City of Phoenix Open Data CKAN resource above (Valley Metro Bus Schedule dataset; Valley Metro's developer page points to City of Phoenix Open Data for GTFS). It did not verify at probe time, so no feed is auto-fetched for this agency.",
        "verification_static": "2027-01-02: CKAN download (www and non-www hosts) returned HTTP 403 S3 SignatureDoesNotMatch on repeated probes (the presigned redirect target is rejected) — the same failure GTFS Scorecard recorded for this URL. No zip was parsed and no counts are claimed; transit_routes etc. return the labelled static_unavailable result until Phoenix publishes a working direct feed URL.",
        "verification_rt": "2027-01-02: Valley Metro realtime is published on Phoenix Open Data as Mecatran JSON feeds (vehicle locations / trip updates / service alerts in JSON, not GTFS-RT protobuf) whose resource URLs carry a vendor apiKey. This plugin does not embed or reuse anyone else's vendor key and does not decode that JSON here, so no realtime endpoints are configured; transit_realtime(valley-metro-phoenix) is health-only and invents no positions.",
        "rt_vehiclepositions": None,
        "rt_tripupdates": None,
        "rt_alerts": None,
        "rt_auth": None,
        "rt_health_only": True,
        "static_unavailable": True,
    },
    "via-san-antonio": {
        "label": "VIA San Antonio (VIA Metropolitan Transit)",
        "short_name": "VIA",
        "timezone": "America/Chicago",
        "page_url": "https://viainfo.net/developers-resources/",
        "static_urls": ["https://viainfo.net/BusService/google_transit.zip"],
        "static_provenance": "direct agency feed (VIA developer resources page)",
        "verification_static": "2027-01-02: HTTP 200, 16202593 bytes; parsed 91 routes / 6100 stops / 29254 trips / 1407711 stop_times.",
        "verification_rt": "2027-01-02: keyless vehiclepositions.pb over plain HTTP HTTP 200, 31741 bytes; decoded 404 vehicles. tripupdates.pb 837 entities, alerts.pb 55 entities — health-only. The HTTPS form of gtfs.viainfo.net timed out at probe time, so the documented HTTP endpoints are configured and plain HTTP is allow-listed for gtfs.viainfo.net only (same pattern as the Canada desk's London host).",
        "rt_vehiclepositions": "http://gtfs.viainfo.net/vehicle/vehiclepositions.pb",
        "rt_tripupdates": "http://gtfs.viainfo.net/tripupdate/tripupdates.pb",
        "rt_alerts": "http://gtfs.viainfo.net/alert/alerts.pb",
        "rt_auth": None,
    },
    "mts-san-diego": {
        "label": "MTS San Diego (San Diego Metropolitan Transit System)",
        "short_name": "MTS",
        "timezone": "America/Los_Angeles",
        "page_url": "https://www.sdmts.com/business-center/app-developers/real-time-data",
        "static_urls": ["https://www.sdmts.com/google_transit_files/google_transit.zip"],
        "static_provenance": "direct agency feed (MTS app-developers page: newest version always at this URL)",
        "verification_static": "2027-01-02: HTTP 200, 5033488 bytes; parsed 104 routes / 4359 stops / 25609 trips / 761081 stop_times (2 agency rows).",
        "verification_rt": "2027-01-02: OneBusAway GTFS-RT endpoints (realtime.sdmts.com .../vehicle-positions-for-agency/MTS.pb and trip-updates equivalent) require an MTS-issued ?key= (request form on the MTS real-time page); without a key both returned HTTP 500 Tomcat error reports. This plugin configures no MTS key setting, so realtime is health-only with those endpoints health-probed. MTS alerts link is a Mecatran feed whose public URL embeds a vendor key — not configured or reused here.",
        "rt_vehiclepositions": "https://realtime.sdmts.com/api/api/gtfs_realtime/vehicle-positions-for-agency/MTS.pb",
        "rt_tripupdates": "https://realtime.sdmts.com/api/api/gtfs_realtime/trip-updates-for-agency/MTS.pb",
        "rt_alerts": None,
        "rt_auth": None,
        "rt_health_only": True,
    },
    "metro-houston": {
        "label": "METRO Houston (Metropolitan Transit Authority of Harris County)",
        "short_name": "METRO Houston",
        "timezone": "America/Chicago",
        "page_url": "https://ridemetro.org/about/business-to-business/developer-portal",
        "static_urls": ["https://metro.resourcespace.com/pages/download.php?ref=4835&ext=zip"],
        "static_provenance": "direct agency feed (METRO ResourceSpace download linked from the developer portal / Transitland record)",
        "verification_static": "2027-01-02: HTTP 200, 12653810 bytes; parsed 120 routes / 8804 stops / 21878 trips / 1415279 stop_times.",
        "verification_rt": "2027-01-02: api.ridemetro.org GTFS-RT routes sit behind the portal's Azure APIM subscription: TripUpdates and alerts.pb returned HTTP 401 'missing subscription key'; VehiclePositions guesses on the same gateway returned HTTP 404 'Resource not found', so no vehiclepositions URL is configured. METRO GTFS-RT needs a portal subscription key (no key setting in this plugin), so realtime is health-only (static-only in practice).",
        "rt_vehiclepositions": None,
        "rt_tripupdates": "https://api.ridemetro.org/GtfsRealtime/TripUpdates",
        "rt_alerts": "https://api.ridemetro.org/v2alertspb/alerts.pb",
        "rt_auth": None,
        "rt_health_only": True,
    },
    "trimet-portland": {
        "label": "TriMet Portland",
        "short_name": "TriMet",
        "timezone": "America/Los_Angeles",
        "page_url": "https://developer.trimet.org/GTFS.shtml",
        "static_urls": ["https://developer.trimet.org/schedule/gtfs.zip"],
        "static_provenance": "direct agency feed (TriMet developer resources; the documented http:// URL is served over https at probe time, and the https host is configured)",
        "verification_static": "2027-01-02: HTTP 200 over HTTPS, 42924826 bytes; parsed 81 routes / 6007 stops / 64564 trips / 3313326 stop_times (3 agency rows incl. Portland Streetcar).",
        "verification_rt": "2027-01-02: GTFS-RT feeds (ws/gtfs/VehiclePositions, ws/V1/TripUpdate, ws/V1/FeedSpecAlerts) require a free TriMet appID query parameter: all three returned HTTP 403 'A valid appID is required to access this resource.' without one (over https as well as http). This plugin configures no TriMet appID setting, so realtime is health-only with the 403s visible in health probes; no positions are invented.",
        "rt_vehiclepositions": "https://developer.trimet.org/ws/gtfs/VehiclePositions",
        "rt_tripupdates": "https://developer.trimet.org/ws/V1/TripUpdate/",
        "rt_alerts": "https://developer.trimet.org/ws/V1/FeedSpecAlerts/",
        "rt_auth": None,
        "rt_health_only": True,
    },
}

AGENCY_ALIASES = {
    "nyc": "mta-nyc",
    "new-york": "mta-nyc",
    "new-york-city": "mta-nyc",
    "subway": "mta-nyc",
    "septa": "septa-bus",
    "septa-regional-rail": "septa-rail",
    "king-county": "king-county-metro",
    "seattle": "king-county-metro",
    "la-metro": "la-metro-bus",
    "los-angeles": "la-metro-bus",
    "austin": "capmetro",
    "boston": "mbta",
    "chicago": "cta",
    "washington": "wmata-bus",
    "wmata": "wmata-bus",
    "dc-metro": "wmata-rail",
    "bay-area": "bart",
    "san-francisco": "sf-muni",
    "sfmta": "sf-muni",
    "muni": "sf-muni",
    "denver": "rtd-denver",
    "rtd": "rtd-denver",
    "dallas": "dart-dallas",
    "dart": "dart-dallas",
    "atlanta": "marta-atlanta",
    "marta": "marta-atlanta",
    "phoenix": "valley-metro-phoenix",
    "valley-metro": "valley-metro-phoenix",
    "san-antonio": "via-san-antonio",
    "via": "via-san-antonio",
    "san-diego": "mts-san-diego",
    "mts": "mts-san-diego",
    "houston": "metro-houston",
    "portland": "trimet-portland",
    "trimet": "trimet-portland",
}

KEY_SETTINGS = {
    "cta_api_key": "CTA_API_KEY",
    "wmata_api_key": "WMATA_API_KEY",
    "sf511_api_key": "SF511_API_KEY",
    "mbta_api_key": "MBTA_API_KEY",
}

# How each key setting is sent. CTA: ?key= param. 511: api_key= param.
# WMATA: api_key header (static + realtime). MBTA: api_key= param, OPTIONAL
# (the standard .pb CDN feeds are keyless; a configured key is appended and
# redacted in display URLs, its absence never blocks the keyless feeds).
RT_AUTH_PARAM = {"cta_api_key": "key", "sf511_api_key": "api_key", "mbta_api_key": "api_key"}
RT_AUTH_HEADER = {"wmata_api_key": "api_key"}
RT_AUTH_KIND = {"cta_api_key": "key query parameter", "sf511_api_key": "api_key query parameter", "wmata_api_key": "api_key header", "mbta_api_key": "api_key query parameter (optional)"}
OPTIONAL_RT_AUTH = frozenset({"mbta_api_key"})


def _agency_urls(cfg: Mapping[str, Any]) -> list[str]:
    urls: list[str] = []
    for key in ("static_urls",):
        urls.extend(str(u) for u in cfg.get(key) or [])
    for key in ("rt_vehiclepositions", "rt_tripupdates", "rt_alerts"):
        value = cfg.get(key)
        if value:
            urls.append(str(value))
    return urls


def _hosts_for(cfg: Mapping[str, Any]) -> set[str]:
    hosts: set[str] = set()
    for url in _agency_urls(cfg):
        host = (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
        if host:
            hosts.add(host)
    return hosts


ALLOWED_HOSTS = frozenset().union(*(_hosts_for(cfg) for cfg in AGENCIES.values())) if AGENCIES else frozenset()

Fetcher = Callable[[str, dict[str, str]], Any]


class UsTransitError(RuntimeError):
    """An expected failure returned to the model as a ToolError / CLI error."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _float_or_none(value: Any) -> float | None:
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError, AttributeError):
        return None
    return number if math.isfinite(number) else None


def _parse_gtfs_date(text: str | None) -> date_cls | None:
    cleaned = _clean(text)
    if not cleaned:
        return None
    try:
        return datetime.strptime(cleaned, "%Y%m%d").date()
    except ValueError:
        return None


def _parse_iso_date(text: Any) -> date_cls:
    cleaned = _clean(text)
    if not cleaned:
        raise UsTransitError("date is required (YYYY-MM-DD).", reason="invalid_date")
    try:
        return datetime.strptime(cleaned, "%Y-%m-%d").date()
    except ValueError as exc:
        raise UsTransitError(f"date must be YYYY-MM-DD, got {cleaned!r}.", reason="invalid_date") from exc


def _gtfs_time_seconds(text: Any) -> int | None:
    cleaned = _clean(text)
    if not cleaned:
        return None
    parts = cleaned.split(":")
    try:
        if len(parts) == 3:
            hours, minutes, seconds = (int(part) for part in parts)
        elif len(parts) == 2:
            hours, minutes, seconds = int(parts[0]), int(parts[1]), 0
        else:
            return None
    except ValueError:
        return None
    if minutes > 59 or seconds > 59 or hours < 0:
        return None
    return hours * 3600 + minutes * 60 + seconds


def _match_tokens(query: str | None, *parts: Any) -> bool:
    if not query or not str(query).strip():
        return True
    haystack = " ".join(str(part) for part in parts if part).lower()
    return all(token in haystack for token in str(query).lower().split() if token)


def _bounded_int(value: Any, default: int, low: int, high: int, label: str) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise UsTransitError(f"{label} must be an integer.", reason=f"invalid_{label}")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise UsTransitError(f"{label} must be an integer.", reason=f"invalid_{label}") from exc
    return max(low, min(number, high))


def _csv_rows(text: str) -> list[dict[str, Any]]:
    if not text.strip():
        return []
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    rows: list[dict[str, Any]] = []
    for raw in reader:
        if raw is None:
            continue
        rows.append({str(key): (value if value is not None else "") for key, value in raw.items() if key is not None})
    return rows


def _row_count(text: str) -> int:
    if not text.strip():
        return 0
    lines = text.count("\n") + (0 if text.endswith("\n") else 1)
    return max(0, lines - 1)


class UsTransitService:
    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        clock: Callable[[], float] = time.time,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock
        self._environ: Mapping[str, str] = os.environ if environ is None else environ
        self._memory_feeds: dict[str, dict[str, Any]] = {}

    # -- agency resolution -----------------------------------------------------

    def resolve_agency(self, value: Any) -> tuple[str, dict[str, Any]]:
        key = _clean(value)
        if not key:
            raise UsTransitError(
                f"agency is required. Known agencies: {', '.join(sorted(AGENCIES))}.",
                reason="unknown_agency",
            )
        lowered = key.lower().strip()
        lowered = lowered.replace("_", "-")
        if lowered in AGENCIES:
            return lowered, AGENCIES[lowered]
        alias = AGENCY_ALIASES.get(lowered)
        if alias is not None:
            return alias, AGENCIES[alias]
        raise UsTransitError(
            f"Unknown agency {key!r}. Known agencies: {', '.join(sorted(AGENCIES))}.",
            reason="unknown_agency",
        )

    # -- settings / secrets ----------------------------------------------------

    def _setting_int(self, key: str, default: int, low: int, high: int) -> int:
        value: Any = default
        settings = getattr(self._services, "settings", None)
        if settings is not None:
            try:
                value = settings.get(key, default)
            except Exception:
                value = default
        if value is None or isinstance(value, bool):
            value = default
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = default
        return max(low, min(number, high))

    def _cache_ttl(self) -> int:
        return self._setting_int("cache_ttl_seconds", DEFAULT_CACHE_TTL, 0, 604800)

    def _timeout(self) -> int:
        return self._setting_int("request_timeout_seconds", DEFAULT_TIMEOUT, 1, 120)

    def _api_key(self, setting: str) -> tuple[str | None, str | None]:
        """Return (value, source) for a key setting; the value is never echoed."""
        env_name = KEY_SETTINGS[setting]
        settings = getattr(self._services, "settings", None)
        if settings is not None:
            try:
                value = settings.get(setting, None)
            except Exception:
                value = None
            if isinstance(value, str) and value.strip():
                return value.strip(), "settings"
        try:
            env_value = self._environ.get(env_name)
        except Exception:
            env_value = None
        if isinstance(env_value, str) and env_value.strip():
            return env_value.strip(), "environment"
        return None, None

    def _key_status(self, setting: str) -> dict[str, Any]:
        value, source = self._api_key(setting)
        return {
            "present": value is not None,
            "source": source,
            "setting": setting,
            "environment": KEY_SETTINGS[setting],
        }

    def settings(self) -> dict[str, Any]:
        return {
            "cache_ttl_seconds": self._cache_ttl(),
            "request_timeout_seconds": self._timeout(),
            "cta_api_key": self._key_status("cta_api_key"),
            "wmata_api_key": self._key_status("wmata_api_key"),
            "sf511_api_key": self._key_status("sf511_api_key"),
            "mbta_api_key": self._key_status("mbta_api_key"),
        }

    def _scrub(self, text: str) -> str:
        scrubbed = str(text)
        for setting in KEY_SETTINGS:
            value, _source = self._api_key(setting)
            if value:
                scrubbed = scrubbed.replace(value, "***")
        return scrubbed

    # -- state / data dir -------------------------------------------------------

    def _state_get(self, key: str) -> Any:
        state = getattr(self._services, "state", None)
        if state is None:
            return None
        try:
            return state.get(key, None)
        except Exception:
            return None

    def _state_set(self, key: str, value: Any) -> None:
        state = getattr(self._services, "state", None)
        if state is None:
            return
        try:
            state.set(key, value)
        except Exception:
            pass

    def _data_dir(self) -> Path | None:
        try:
            directory = getattr(self._services, "data_dir", None)
            return Path(directory) if directory is not None else None
        except Exception:
            return None

    def _stop_times_path(self, agency: str) -> Path | None:
        directory = self._data_dir()
        return (directory / "gtfs" / agency / "stop_times.txt") if directory is not None else None

    @staticmethod
    def _state_key(agency: str) -> str:
        return f"gtfs_feed_v1:{agency}"

    # -- HTTP -------------------------------------------------------------------

    def _transport(self) -> HttpTransport:
        return HttpTransport(self._services, timeout=float(self._timeout()), redact=self._scrub)

    def _fetch_bytes(
        self,
        provider: str,
        url: str,
        *,
        allowed_hosts,
        accept: str = "*/*",
        max_bytes: int = MAX_RT_BYTES,
        headers_extra: Mapping[str, str] | None = None,
        redirect_suffixes: tuple[str, ...] = (),
    ) -> bytes:
        headers = {"Accept": accept}
        if headers_extra:
            headers.update({str(k): str(v) for k, v in headers_extra.items()})
        if self._fetcher is not None:
            from .transport import DEFAULT_USER_AGENT

            fetch_headers = {"User-Agent": DEFAULT_USER_AGENT, **headers}
            try:
                payload = self._fetcher(url, fetch_headers)
            except UsTransitError:
                raise
            except Exception as exc:  # injected transport boundary
                raise UsTransitError(f"{provider}: request failed ({type(exc).__name__}).", reason="network") from exc
            if isinstance(payload, (bytes, bytearray)):
                body = bytes(payload)
            elif isinstance(payload, str):
                body = payload.encode("utf-8")
            elif isinstance(payload, (dict, list)):
                body = json.dumps(payload).encode("utf-8")
            else:
                raise UsTransitError(f"{provider}: unexpected fetcher payload ({type(payload).__name__}).", reason="bad_upstream_response")
            if len(body) > max_bytes:
                raise UsTransitError(f"{provider}: response too large.", reason="too_large")
            return body
        try:
            _, _, body = self._transport().get_bytes(
                provider, url, headers=headers, allowed_hosts=set(allowed_hosts),
                redirect_suffixes=redirect_suffixes, max_bytes=max_bytes,
            )
        except FetchError as exc:
            kind = exc.kind or "network"
            reason = {"rate_limit": "rate_limited", "too_large": "too_large", "parse": "bad_upstream_response"}.get(kind, kind)
            raise UsTransitError(self._scrub(str(exc)), reason=reason, status=exc.status) from exc
        return body

    # -- static GTFS -------------------------------------------------------------

    def _feed_timezone(self, feed: Mapping[str, Any], cfg: Mapping[str, Any]) -> str:
        agency_tz = _clean((feed.get("agency") or {}).get("agency_timezone"))
        if agency_tz:
            try:
                ZoneInfo(agency_tz)
                return agency_tz
            except Exception:
                pass
        return str(cfg.get("timezone") or "America/New_York")

    def _parse_feed_zip(self, blob: bytes, source_url: str, cfg: Mapping[str, Any]) -> dict[str, Any]:
        label = str(cfg.get("label") or "GTFS")
        try:
            archive = zipfile.ZipFile(io.BytesIO(blob))
        except (zipfile.BadZipFile, OSError) as exc:
            raise UsTransitError(f"{label} GTFS: response was not a valid zip archive.", reason="bad_upstream_response") from exc
        names = {name.rsplit("/", 1)[-1]: name for name in archive.namelist()}

        def read_csv(key: str, *, required: bool = False) -> list[dict[str, Any]]:
            member = names.get(key)
            if member is None:
                if required:
                    raise UsTransitError(f"{label} GTFS: archive is missing {key}.", reason="bad_upstream_response")
                return []
            try:
                text = archive.read(member).decode("utf-8-sig", "replace")
            except (OSError, RuntimeError) as exc:
                raise UsTransitError(f"{label} GTFS: could not read {key}.", reason="bad_upstream_response") from exc
            return _csv_rows(text)

        stops: list[dict[str, Any]] = []
        for row in read_csv("stops.txt", required=True):
            stop_id = _clean(row.get("stop_id"))
            if not stop_id:
                continue
            stops.append(
                {
                    "stop_id": stop_id,
                    "stop_code": _clean(row.get("stop_code")),
                    "stop_name": _clean(row.get("stop_name")) or stop_id,
                    "stop_desc": _clean(row.get("stop_desc")),
                    "latitude": _float_or_none(row.get("stop_lat")),
                    "longitude": _float_or_none(row.get("stop_lon")),
                    "zone_id": _clean(row.get("zone_id")),
                    "wheelchair_boarding": _clean(row.get("wheelchair_boarding")),
                }
            )
        routes: list[dict[str, Any]] = []
        for row in read_csv("routes.txt", required=True):
            route_id = _clean(row.get("route_id"))
            if not route_id:
                continue
            routes.append(
                {
                    "route_id": route_id,
                    "agency_id": _clean(row.get("agency_id")),
                    "route_short_name": _clean(row.get("route_short_name")),
                    "route_long_name": _clean(row.get("route_long_name")),
                    "route_desc": _clean(row.get("route_desc")),
                    "route_type": _clean(row.get("route_type")),
                    "route_url": _clean(row.get("route_url")),
                    "route_color": _clean(row.get("route_color")),
                }
            )
        trips: dict[str, Any] = {}
        for row in read_csv("trips.txt"):
            trip_id = _clean(row.get("trip_id"))
            if not trip_id:
                continue
            trips[trip_id] = {
                "trip_id": trip_id,
                "route_id": _clean(row.get("route_id")),
                "service_id": _clean(row.get("service_id")),
                "trip_headsign": _clean(row.get("trip_headsign")),
                "direction_id": _clean(row.get("direction_id")),
            }
        calendar: dict[str, Any] = {}
        for row in read_csv("calendar.txt"):
            service_id = _clean(row.get("service_id"))
            if not service_id:
                continue
            calendar[service_id] = {
                "weekday": [str(row.get(day) or "0").strip() == "1" for day in WEEKDAY_FIELDS],
                "start_date": _clean(row.get("start_date")),
                "end_date": _clean(row.get("end_date")),
            }
        added: list[str] = []
        removed: list[str] = []
        for row in read_csv("calendar_dates.txt"):
            service_id = _clean(row.get("service_id"))
            day = _clean(row.get("date"))
            exception = _clean(row.get("exception_type"))
            if not service_id or not day:
                continue
            entry = f"{service_id}|{day}"
            if exception == "1":
                added.append(entry)
            elif exception == "2":
                removed.append(entry)
        agency_rows = read_csv("agency.txt")
        feed_rows = read_csv("feed_info.txt")
        stop_times_member = names.get("stop_times.txt")
        if stop_times_member is None:
            raise UsTransitError(f"{label} GTFS: archive is missing stop_times.txt.", reason="bad_upstream_response")
        try:
            stop_times_text = archive.read(stop_times_member).decode("utf-8-sig", "replace")
        except (OSError, RuntimeError) as exc:
            raise UsTransitError(f"{label} GTFS: could not read stop_times.txt.", reason="bad_upstream_response") from exc
        frequencies_rows = 0
        has_frequencies = "frequencies.txt" in names
        if has_frequencies:
            try:
                frequencies_rows = _row_count(archive.read(names["frequencies.txt"]).decode("utf-8-sig", "replace"))
            except (OSError, RuntimeError):
                frequencies_rows = 0
        now = float(self._clock())
        return {
            "source_url": source_url,
            "fetched_ts": now,
            "fetched_at": iso_utc(now),
            "zip_bytes": len(blob),
            "stop_times_bytes": len(stop_times_text.encode("utf-8")),
            "counts": {
                "routes": len(routes),
                "stops": len(stops),
                "trips": len(trips),
                "stop_times": _row_count(stop_times_text),
                "services": len(calendar),
                "frequencies": frequencies_rows,
            },
            "has_frequencies": has_frequencies,
            "routes": routes,
            "stops": stops,
            "trips": trips,
            "calendar": calendar,
            "calendar_dates_added": added,
            "calendar_dates_removed": removed,
            "agency": agency_rows[0] if agency_rows else {},
            "feed_info": feed_rows[0] if feed_rows else {},
            "stop_times_text": stop_times_text,
            "stop_times_path": None,
        }

    def _persist_feed(self, agency: str, feed: dict[str, Any]) -> None:
        ttl = self._cache_ttl()
        path = self._stop_times_path(agency)
        if path is not None:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text(str(feed.get("stop_times_text") or ""), encoding="utf-8")
                tmp.replace(path)
                feed["stop_times_path"] = str(path)
            except OSError:
                path = None
        if ttl > 0:
            meta = {key: feed.get(key) for key in (
                "source_url", "fetched_ts", "fetched_at", "zip_bytes", "stop_times_bytes", "counts",
                "routes", "stops", "calendar", "calendar_dates_added", "calendar_dates_removed", "agency", "feed_info",
            )}
            meta["has_frequencies"] = bool(feed.get("has_frequencies"))
            meta["trips"] = list(feed.get("trips", {}).values())
            meta["has_stop_times_file"] = bool(feed.get("stop_times_path"))
            self._state_set(self._state_key(agency), meta)

    def _feed_from_cache(self, agency: str) -> dict[str, Any] | None:
        ttl = self._cache_ttl()
        if ttl <= 0:
            return None
        meta = self._state_get(self._state_key(agency))
        if not isinstance(meta, Mapping) or not isinstance(meta.get("fetched_ts"), (int, float)):
            return None
        age = float(self._clock()) - float(meta["fetched_ts"])
        if age < 0 or age >= ttl:
            return None
        path = self._stop_times_path(agency)
        stop_times_path: str | None = None
        stop_times_text: str | None = None
        if path is not None and path.is_file():
            stop_times_path = str(path)
        elif agency in self._memory_feeds and self._memory_feeds[agency].get("fetched_ts") == meta.get("fetched_ts"):
            stop_times_text = self._memory_feeds[agency].get("stop_times_text")
            stop_times_path = self._memory_feeds[agency].get("stop_times_path")
        if stop_times_path is None and stop_times_text is None:
            return None
        trips_raw = meta.get("trips") if isinstance(meta.get("trips"), list) else []
        trips = {str(t.get("trip_id")): t for t in trips_raw if isinstance(t, Mapping) and t.get("trip_id")}
        return {
            "source_url": meta.get("source_url"),
            "fetched_ts": meta.get("fetched_ts"),
            "fetched_at": meta.get("fetched_at"),
            "zip_bytes": meta.get("zip_bytes"),
            "stop_times_bytes": meta.get("stop_times_bytes"),
            "counts": meta.get("counts") or {},
            "has_frequencies": bool(meta.get("has_frequencies")),
            "routes": meta.get("routes") or [],
            "stops": meta.get("stops") or [],
            "trips": trips,
            "calendar": meta.get("calendar") or {},
            "calendar_dates_added": meta.get("calendar_dates_added") or [],
            "calendar_dates_removed": meta.get("calendar_dates_removed") or [],
            "agency": meta.get("agency") or {},
            "feed_info": meta.get("feed_info") or {},
            "stop_times_text": stop_times_text,
            "stop_times_path": stop_times_path,
            "cached": True,
            "cache_age_seconds": int(age),
        }

    def _download_feed(self, agency: str, cfg: Mapping[str, Any]) -> dict[str, Any]:
        label = str(cfg.get("label") or agency)
        hosts = _hosts_for(cfg)
        suffixes = tuple(cfg.get("redirect_suffixes") or ())
        errors: list[str] = []
        last_exc: UsTransitError | None = None
        static_headers: dict[str, str] = {}
        static_auth = cfg.get("static_auth")
        if static_auth and str(static_auth) in RT_AUTH_HEADER:
            key_value, _src = self._api_key(str(static_auth))
            if key_value:
                static_headers[RT_AUTH_HEADER[str(static_auth)]] = key_value
        for url in cfg.get("static_urls") or []:
            try:
                blob = self._fetch_bytes(
                    f"{label} GTFS",
                    str(url),
                    allowed_hosts=hosts,
                    accept="application/zip, */*;q=0.5",
                    max_bytes=MAX_GTFS_ZIP_BYTES,
                    headers_extra=static_headers or None,
                    redirect_suffixes=suffixes,
                )
                feed = self._parse_feed_zip(blob, str(url), cfg)
                feed["cached"] = False
                feed["cache_age_seconds"] = 0
                self._persist_feed(agency, feed)
                self._memory_feeds[agency] = feed
                return feed
            except UsTransitError as exc:
                last_exc = exc
                errors.append(f"{url}: {exc}")
                continue
        detail = "; ".join(errors)
        raise UsTransitError(f"{label} GTFS: download failed. {detail}", reason=(last_exc.reason if last_exc else "network")) from last_exc

    def _load_feed(self, agency: str, cfg: Mapping[str, Any], *, refresh: bool = False) -> dict[str, Any]:
        if cfg.get("licence_gated"):
            raise UsTransitError(
                f"{cfg.get('label')}: static GTFS is licence-gated behind the agency acceptance page "
                f"({cfg.get('page_url')}); this plugin does not bypass the gate. Accept the licence there to download the feed directly.",
                reason="licence_gated",
            )
        if cfg.get("static_unavailable"):
            raise UsTransitError(
                f"{cfg.get('label')}: no verified static GTFS feed is configured ({cfg.get('verification_static')}) "
                f"Agency page: {cfg.get('page_url')}.",
                reason="static_unavailable",
            )
        static_auth = cfg.get("static_auth")
        if static_auth:
            value, _source = self._api_key(str(static_auth))
            if not value:
                raise UsTransitError(
                    f"{cfg.get('label')}: static GTFS requires an API key sent as the {RT_AUTH_KIND.get(str(static_auth), 'api_key header')} "
                    f"(set the {static_auth} setting or {KEY_SETTINGS[str(static_auth)]} environment variable; the key is never echoed here).",
                    reason="key_missing",
                )
        if not cfg.get("static_urls"):
            raise UsTransitError(
                f"{cfg.get('label')}: no static GTFS feed is configured (see agency status page {cfg.get('page_url')}).",
                reason="no_static_feed",
            )
        if not refresh:
            cached = self._feed_from_cache(agency)
            if cached is not None:
                return cached
            memory = self._memory_feeds.get(agency)
            if memory is not None:
                ttl = self._cache_ttl()
                age = float(self._clock()) - float(memory.get("fetched_ts") or 0)
                if ttl > 0 and 0 <= age < ttl:
                    return memory
        return self._download_feed(agency, cfg)

    def _cache_info(self, agency: str) -> dict[str, Any]:
        meta = self._state_get(self._state_key(agency))
        ttl = self._cache_ttl()
        if not isinstance(meta, Mapping) or not isinstance(meta.get("fetched_ts"), (int, float)):
            return {"present": False, "fetched_at": None, "age_seconds": None, "ttl_seconds": ttl, "fresh": False, "source_url": None, "counts": None, "zip_bytes": None, "stop_times_bytes": None, "has_stop_times_file": False}
        age = max(0, int(float(self._clock()) - float(meta["fetched_ts"])))
        return {
            "present": True,
            "fetched_at": meta.get("fetched_at"),
            "age_seconds": age,
            "ttl_seconds": ttl,
            "fresh": bool(ttl > 0 and age < ttl),
            "source_url": meta.get("source_url"),
            "counts": meta.get("counts"),
            "zip_bytes": meta.get("zip_bytes"),
            "stop_times_bytes": meta.get("stop_times_bytes"),
            "has_stop_times_file": bool(meta.get("has_stop_times_file")),
            "feed_info": meta.get("feed_info") or {},
            "agency": meta.get("agency") or {},
        }

    def _feed_summary(self, feed: Mapping[str, Any], cfg: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "source_url": feed.get("source_url"),
            "fetched_at": feed.get("fetched_at"),
            "cached": bool(feed.get("cached")),
            "cache_age_seconds": feed.get("cache_age_seconds"),
            "zip_bytes": feed.get("zip_bytes"),
            "counts": feed.get("counts") or {},
            "has_frequencies": bool(feed.get("has_frequencies")),
            "feed_info": feed.get("feed_info") or {},
            "agency": feed.get("agency") or {},
            "timezone": self._feed_timezone(feed, cfg),
            "timezone_default": cfg.get("timezone"),
            "provenance": cfg.get("static_provenance"),
        }

    def _iter_stop_times(self, feed: Mapping[str, Any]):
        path = feed.get("stop_times_path")
        if path:
            try:
                with open(str(path), "r", encoding="utf-8-sig", newline="") as handle:
                    yield from csv.DictReader(handle)
                return
            except OSError as exc:
                raise UsTransitError("Cached stop_times.txt could not be read.", reason="bad_upstream_response") from exc
        text = feed.get("stop_times_text")
        if text is None:
            raise UsTransitError("stop_times cache is unavailable; retry (it will re-download).", reason="bad_upstream_response")
        yield from csv.DictReader(io.StringIO(str(text).lstrip("\ufeff")))

    def _service_active(self, feed: Mapping[str, Any], service_id: str | None, day: date_cls) -> bool:
        if not service_id:
            return False
        stamp = day.strftime("%Y%m%d")
        key = f"{service_id}|{stamp}"
        if key in set(feed.get("calendar_dates_removed") or []):
            return False
        if key in set(feed.get("calendar_dates_added") or []):
            return True
        entry = (feed.get("calendar") or {}).get(service_id)
        if not isinstance(entry, Mapping):
            return False
        start = _parse_gtfs_date(entry.get("start_date"))
        end = _parse_gtfs_date(entry.get("end_date"))
        if start is not None and day < start:
            return False
        if end is not None and day > end:
            return False
        weekday = day.weekday()  # Monday=0
        flags = entry.get("weekday") or []
        return bool(flags[weekday]) if weekday < len(flags) else False

    def _selected_date(self, value: Any, timezone_name: str) -> date_cls:
        if value is None or (isinstance(value, str) and not value.strip()):
            return datetime.fromtimestamp(float(self._clock()), tz=ZoneInfo(timezone_name)).date()
        if isinstance(value, date_cls) and not isinstance(value, datetime):
            return value
        return _parse_iso_date(value)

    def _reference_now(self, selected: date_cls, timezone_name: str) -> datetime:
        tz = ZoneInfo(timezone_name)
        now_local = datetime.fromtimestamp(float(self._clock()), tz=tz)
        if selected != now_local.date():
            return datetime.combine(selected, dt_time.min, tzinfo=tz)
        return now_local

    # -- public static tools ------------------------------------------------------

    def transit_routes(self, agency: Any, query: Any = None, *, limit: Any = DEFAULT_ROUTE_LIMIT, offset: Any = 0, refresh: bool = False) -> dict[str, Any]:
        agency_key, cfg = self.resolve_agency(agency)
        feed = self._load_feed(agency_key, cfg, refresh=bool(refresh))
        lim = _bounded_int(limit, DEFAULT_ROUTE_LIMIT, 1, MAX_ROUTE_LIMIT, "limit")
        off = _bounded_int(offset, 0, 0, 100000, "offset")
        matched = [r for r in feed.get("routes") or [] if _match_tokens(query, r.get("route_id"), r.get("route_short_name"), r.get("route_long_name"))]
        matched.sort(key=lambda r: (str(r.get("route_short_name") or r.get("route_id")), str(r.get("route_id"))))
        page = matched[off : off + lim]
        return {
            "ok": True,
            "agency": agency_key,
            "label": cfg.get("label"),
            "source": feed.get("source_url"),
            "feed": self._feed_summary(feed, cfg),
            "query": _clean(query),
            "total": len(matched),
            "count": len(page),
            "offset": off,
            "limit": lim,
            "routes": page,
        }

    def transit_stops_near(self, agency: Any, lat: Any, lon: Any, *, radius_km: Any = 2.0, limit: Any = DEFAULT_NEAR_LIMIT, refresh: bool = False) -> dict[str, Any]:
        agency_key, cfg = self.resolve_agency(agency)
        lat_f, lon_f = self._validate_lat_lon(lat, lon)
        if radius_km is None or radius_km == "":
            radius = 2.0
        elif isinstance(radius_km, bool):
            raise UsTransitError("radius_km must be a number.", reason="invalid_radius_km")
        else:
            try:
                radius = float(radius_km)
            except (TypeError, ValueError) as exc:
                raise UsTransitError("radius_km must be a number.", reason="invalid_radius_km") from exc
        if not math.isfinite(radius) or radius <= 0 or radius > 50:
            raise UsTransitError("radius_km must be between 0 and 50.", reason="invalid_radius_km")
        lim = _bounded_int(limit, DEFAULT_NEAR_LIMIT, 1, MAX_NEAR_LIMIT, "limit")
        feed = self._load_feed(agency_key, cfg, refresh=bool(refresh))
        results: list[dict[str, Any]] = []
        for stop in feed.get("stops") or []:
            s_lat, s_lon = stop.get("latitude"), stop.get("longitude")
            if s_lat is None or s_lon is None:
                continue
            dist = haversine_km(lat_f, lon_f, float(s_lat), float(s_lon))
            if dist <= radius:
                results.append({**stop, "distance_km": round(dist, 3)})
        results.sort(key=lambda s: (s["distance_km"], str(s.get("stop_name"))))
        return {
            "ok": True,
            "agency": agency_key,
            "label": cfg.get("label"),
            "source": feed.get("source_url"),
            "feed": self._feed_summary(feed, cfg),
            "latitude": lat_f,
            "longitude": lon_f,
            "radius_km": radius,
            "total": len(results),
            "count": len(results[:lim]),
            "limit": lim,
            "stops": results[:lim],
        }

    def _validate_lat_lon(self, lat: Any, lon: Any) -> tuple[float, float]:
        if isinstance(lat, bool) or isinstance(lon, bool):
            raise UsTransitError("lat and lon must be numbers.", reason="invalid_coordinates")
        try:
            lat_f, lon_f = float(lat), float(lon)
        except (TypeError, ValueError) as exc:
            raise UsTransitError("lat and lon must be numbers.", reason="invalid_coordinates") from exc
        if not (math.isfinite(lat_f) and -90 <= lat_f <= 90 and math.isfinite(lon_f) and -180 <= lon_f <= 180):
            raise UsTransitError("lat must be -90..90 and lon -180..180.", reason="invalid_coordinates")
        return lat_f, lon_f

    def _resolve_stop(self, feed: Mapping[str, Any], stop_query: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        query = _clean(stop_query)
        if not query:
            raise UsTransitError("stop is required (stop_id, stop_code or stop name).", reason="invalid_stop")
        stops = feed.get("stops") or []
        for stop in stops:
            if str(stop.get("stop_id")) == query:
                return stop, [stop]
        for stop in stops:
            if _clean(stop.get("stop_code")) == query:
                return stop, [stop]
        lowered = query.lower()
        exact_name = [s for s in stops if str(s.get("stop_name") or "").lower() == lowered]
        if exact_name:
            exact_name.sort(key=lambda s: str(s.get("stop_id")))
            return exact_name[0], exact_name
        matched = [s for s in stops if _match_tokens(query, s.get("stop_name"), s.get("stop_code"), s.get("stop_id"))]
        if not matched:
            raise UsTransitError(f"No stop matching {query!r} in the static GTFS feed.", reason="stop_not_found")
        matched.sort(key=lambda s: (str(s.get("stop_name")), str(s.get("stop_id"))))
        return matched[0], matched

    def transit_next(self, agency: Any, stop_query: Any, *, limit: Any = DEFAULT_NEXT_LIMIT, date_value: Any = None, refresh: bool = False) -> dict[str, Any]:
        agency_key, cfg = self.resolve_agency(agency)
        lim = _bounded_int(limit, DEFAULT_NEXT_LIMIT, 1, MAX_NEXT_LIMIT, "limit")
        feed = self._load_feed(agency_key, cfg, refresh=bool(refresh))
        stop, candidates = self._resolve_stop(feed, stop_query)
        stop_id = str(stop.get("stop_id"))
        timezone_name = self._feed_timezone(feed, cfg)
        selected = self._selected_date(date_value, timezone_name)
        tz = ZoneInfo(timezone_name)
        reference = self._reference_now(selected, timezone_name)
        trips: Mapping[str, Any] = feed.get("trips") or {}
        routes_by_id = {str(r.get("route_id")): r for r in feed.get("routes") or []}
        departures: list[dict[str, Any]] = []
        service_days = [selected - timedelta(days=1), selected]
        active_cache: dict[tuple[str, date_cls], bool] = {}
        for row in self._iter_stop_times(feed):
            if _clean(row.get("stop_id")) != stop_id:
                continue
            trip_id = _clean(row.get("trip_id"))
            trip = trips.get(trip_id or "", {}) if trip_id else {}
            service_id = trip.get("service_id")
            seconds = _gtfs_time_seconds(row.get("departure_time") or row.get("arrival_time"))
            if seconds is None or not service_id:
                continue
            for service_day in service_days:
                key = (str(service_id), service_day)
                if key not in active_cache:
                    active_cache[key] = self._service_active(feed, str(service_id), service_day)
                if not active_cache[key]:
                    continue
                dep_dt = datetime.combine(service_day, dt_time.min, tzinfo=tz) + timedelta(seconds=seconds)
                if dep_dt < reference:
                    continue
                route = routes_by_id.get(str(trip.get("route_id"))) or {}
                departures.append(
                    {
                        "trip_id": trip_id,
                        "route_id": trip.get("route_id"),
                        "route_short_name": route.get("route_short_name"),
                        "route_long_name": route.get("route_long_name"),
                        "trip_headsign": trip.get("trip_headsign"),
                        "direction_id": trip.get("direction_id"),
                        "service_id": service_id,
                        "service_date": service_day.isoformat(),
                        "scheduled_departure": dep_dt.strftime("%Y-%m-%dT%H:%M:%S%z"),
                        "scheduled_time_local": dep_dt.strftime("%H:%M:%S"),
                        "arrival_time": _clean(row.get("arrival_time")),
                        "departure_time": _clean(row.get("departure_time")),
                        "stop_sequence": _clean(row.get("stop_sequence")),
                        "in_minutes": round((dep_dt - reference).total_seconds() / 60.0, 1) if selected == reference.date() else None,
                    }
                )
        departures.sort(key=lambda d: (d["scheduled_departure"], str(d.get("route_short_name")), str(d.get("trip_id"))))
        note = (
            f"Scheduled departures from calendar.txt/calendar_dates.txt for the {timezone_name} service day "
            "(previous service day included for trips past midnight scheduled at 24:00+). "
            "Not realtime-adjusted; see transit_realtime for live vehicles."
        )
        if feed.get("has_frequencies"):
            note += " This feed also contains frequencies.txt (headway-based trips) which are not expanded here — only explicit stop_times entries are listed."
        return {
            "ok": True,
            "agency": agency_key,
            "label": cfg.get("label"),
            "source": feed.get("source_url"),
            "feed": self._feed_summary(feed, cfg),
            "stop": stop,
            "matched_stops": candidates if len(candidates) > 1 else None,
            "matched_stop_count": len(candidates),
            "date": selected.isoformat(),
            "timezone": timezone_name,
            "reference_now": reference.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "count": len(departures[:lim]),
            "limit": lim,
            "departures": departures[:lim],
            "note": note,
        }

    def transit_route_detail(self, agency: Any, route_query: Any, *, date_value: Any = None, refresh: bool = False) -> dict[str, Any]:
        agency_key, cfg = self.resolve_agency(agency)
        query = _clean(route_query)
        if not query:
            raise UsTransitError("route is required (route_id, short name or long name).", reason="invalid_route")
        feed = self._load_feed(agency_key, cfg, refresh=bool(refresh))
        routes = feed.get("routes") or []
        route: dict[str, Any] | None = None
        candidates: list[dict[str, Any]] = []
        for candidate in routes:
            if str(candidate.get("route_id")) == query:
                route, candidates = candidate, [candidate]
                break
        if route is None:
            for candidate in routes:
                if _clean(candidate.get("route_short_name")) == query:
                    route, candidates = candidate, [candidate]
                    break
        if route is None:
            for candidate in routes:
                if (_clean(candidate.get("route_long_name")) or "").lower() == query.lower():
                    route, candidates = candidate, [candidate]
                    break
        if route is None:
            matched = [r for r in routes if _match_tokens(query, r.get("route_id"), r.get("route_short_name"), r.get("route_long_name"))]
            if not matched:
                raise UsTransitError(f"No route matching {query!r} in the static GTFS feed.", reason="route_not_found")
            matched.sort(key=lambda r: (str(r.get("route_short_name")), str(r.get("route_id"))))
            route, candidates = matched[0], matched
        route_id = str(route.get("route_id"))
        trips = feed.get("trips") or {}
        route_trip_ids = {tid for tid, t in trips.items() if str(t.get("route_id")) == route_id}
        by_trip: dict[str, list[dict[str, Any]]] = {tid: [] for tid in route_trip_ids}
        for row in self._iter_stop_times(feed):
            trip_id = _clean(row.get("trip_id"))
            if trip_id in by_trip:
                by_trip[trip_id].append(row)
        timezone_name = self._feed_timezone(feed, cfg)
        selected = self._selected_date(date_value, timezone_name)
        active_trips = [tid for tid in route_trip_ids if by_trip.get(tid) and self._service_active(feed, str((trips.get(tid) or {}).get("service_id")), selected)]
        pool = active_trips or [tid for tid in route_trip_ids if by_trip.get(tid)]
        chosen_trip_id: str | None = None
        chosen_rows: list[dict[str, Any]] = []
        if pool:
            chosen_trip_id = sorted(pool, key=lambda tid: (-len(by_trip[tid]), tid))[0]
            chosen_rows = by_trip[chosen_trip_id]
        stops_by_id = {str(s.get("stop_id")): s for s in feed.get("stops") or []}

        def seq_key(row: Mapping[str, Any]) -> tuple[int, str]:
            seq = _clean(row.get("stop_sequence"))
            try:
                return (int(seq), "")
            except (TypeError, ValueError):
                return (10**9, str(seq or ""))

        chosen_rows = sorted(chosen_rows, key=seq_key)
        stops_out: list[dict[str, Any]] = []
        for row in chosen_rows:
            sid = _clean(row.get("stop_id"))
            stop = stops_by_id.get(sid or "", {})
            stops_out.append(
                {
                    "stop_sequence": _clean(row.get("stop_sequence")),
                    "stop_id": sid,
                    "stop_name": stop.get("stop_name"),
                    "stop_code": stop.get("stop_code"),
                    "latitude": stop.get("latitude"),
                    "longitude": stop.get("longitude"),
                    "arrival_time": _clean(row.get("arrival_time")),
                    "departure_time": _clean(row.get("departure_time")),
                }
            )
        trip_info = trips.get(chosen_trip_id or "", {}) if chosen_trip_id else {}
        return {
            "ok": True,
            "agency": agency_key,
            "label": cfg.get("label"),
            "source": feed.get("source_url"),
            "feed": self._feed_summary(feed, cfg),
            "route": route,
            "matched_routes": candidates if len(candidates) > 1 else None,
            "date": selected.isoformat(),
            "timezone": timezone_name,
            "trip_id": chosen_trip_id,
            "trip_headsign": trip_info.get("trip_headsign"),
            "direction_id": trip_info.get("direction_id"),
            "service_id": trip_info.get("service_id"),
            "trip_active_on_date": chosen_trip_id in active_trips if chosen_trip_id else False,
            "count": len(stops_out),
            "stops": stops_out,
            "note": "Stops are for one representative trip of this route (the longest trip active on the selected date, else the longest trip in the feed), in stop_sequence order.",
        }

    # -- GTFS-Realtime ------------------------------------------------------------

    def _auth_info(self, setting: str) -> dict[str, Any]:
        status = self._key_status(setting)
        if setting in RT_AUTH_HEADER:
            auth_type = "api_key_header"
        elif setting in OPTIONAL_RT_AUTH:
            auth_type = "optional_api_key_param"
        else:
            auth_type = "api_key_param"
        return {"type": auth_type, "setting": status["setting"], "environment": status["environment"], "present": status["present"], "source": status["source"], "required": setting not in OPTIONAL_RT_AUTH}

    def _rt_auth_info(self, cfg: Mapping[str, Any]) -> dict[str, Any] | None:
        auth = cfg.get("rt_auth")
        if not auth:
            return {"type": "none", "setting": None, "environment": None, "present": True, "source": None, "required": False}
        return self._auth_info(str(auth))

    def _rt_key_missing(self, cfg: Mapping[str, Any]) -> tuple[str, str, str] | None:
        """(setting, env_name, kind) when a required key is absent, else None.

        MBTA's key is optional (keyless standard .pb feeds), so it never
        produces a key-missing result.
        """
        auth = cfg.get("rt_auth")
        if not auth or str(auth) in OPTIONAL_RT_AUTH:
            return None
        value, _source = self._api_key(str(auth))
        if value:
            return None
        return str(auth), KEY_SETTINGS[str(auth)], RT_AUTH_KIND.get(str(auth), "api_key")

    def _rt_fetch_url(self, cfg: Mapping[str, Any], url: str) -> tuple[str, str, dict[str, str]]:
        """Return (real_url, display_url, headers) applying any required/optional key.

        The real URL/headers carry the secret; the display URL never does.
        """
        headers: dict[str, str] = {}
        auth = cfg.get("rt_auth")
        if not auth:
            return url, url, headers
        auth = str(auth)
        value, _ = self._api_key(auth)
        if auth in RT_AUTH_HEADER:
            if value:
                headers[RT_AUTH_HEADER[auth]] = value
            return url, url, headers
        param = RT_AUTH_PARAM.get(auth)
        if param and value:
            parsed = urllib.parse.urlsplit(url)
            query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            query = [(k, v) for k, v in query if k.lower() != param.lower()]
            real_query = urllib.parse.urlencode(query + [(param, value)])
            display_query = urllib.parse.urlencode(query + [(param, "***")], safe="*")
            real_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, real_query, parsed.fragment))
            display_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, display_query, parsed.fragment))
            return real_url, display_url, headers
        return url, url, headers

    def _rt_health(self, agency_key: str, cfg: Mapping[str, Any], kind: str, url: str | None) -> dict[str, Any]:
        field = {"vehiclepositions": "rt_vehiclepositions", "tripupdates": "rt_tripupdates", "alerts": "rt_alerts"}[kind]
        configured_url = str(url) if url else (str(cfg.get(field)) if cfg.get(field) else None)
        if configured_url is None:
            return {"endpoint": None, "ok": False, "status": None, "bytes": None, "entities": None, "error": None, "reason": "not_configured"}
        missing = self._rt_key_missing(cfg)
        real_url, display_url, headers = self._rt_fetch_url(cfg, configured_url)
        if missing is not None:
            return {"endpoint": display_url, "ok": False, "status": None, "bytes": None, "entities": None, "error": f"API key missing (set the {missing[0]} setting or {missing[1]} environment variable).", "reason": "key_missing"}
        try:
            body = self._fetch_bytes(
                f"{cfg.get('label')} GTFS-Realtime {kind}",
                real_url,
                allowed_hosts=_hosts_for(cfg),
                accept="application/x-protobuf, */*;q=0.5",
                max_bytes=MAX_RT_BYTES,
                headers_extra=headers,
                redirect_suffixes=tuple(cfg.get("redirect_suffixes") or ()),
            )
        except UsTransitError as exc:
            return {"endpoint": display_url, "ok": False, "status": exc.status, "bytes": None, "entities": None, "error": self._scrub(str(exc)), "reason": exc.reason}
        try:
            entities = gtfsrt.count_entities(body)
            version = gtfsrt.feed_header_version(body)
        except gtfsrt.ProtobufError as exc:
            return {"endpoint": display_url, "ok": False, "status": 200, "bytes": len(body), "entities": None, "gtfs_realtime_version": None, "error": f"protobuf decode failed: {exc}", "reason": "bad_upstream_response"}
        health: dict[str, Any] = {"endpoint": display_url, "ok": True, "status": 200, "bytes": len(body), "entities": entities, "gtfs_realtime_version": version, "error": None}
        if kind == "vehiclepositions":
            try:
                vehicles, skipped = gtfsrt.decode_vehicle_positions(body)
                health["decoded_vehicles"] = len(vehicles)
                health["skipped"] = skipped
            except gtfsrt.ProtobufError:
                pass
        return health

    def transit_realtime(
        self,
        agency: Any,
        lat: Any = None,
        lon: Any = None,
        *,
        radius_km: Any = None,
        route: Any = None,
        limit: Any = DEFAULT_REALTIME_LIMIT,
    ) -> dict[str, Any]:
        agency_key, cfg = self.resolve_agency(agency)
        lim = _bounded_int(limit, DEFAULT_REALTIME_LIMIT, 1, MAX_REALTIME_LIMIT, "limit")
        near: tuple[float, float, float] | None = None
        if lat is not None or lon is not None:
            if lat is None or lon is None:
                raise UsTransitError("lat and lon must be provided together.", reason="invalid_coordinates")
            lat_f, lon_f = self._validate_lat_lon(lat, lon)
            if radius_km is None or radius_km == "":
                radius_f = 2.0
            elif isinstance(radius_km, bool):
                raise UsTransitError("radius_km must be a number.", reason="invalid_radius_km")
            else:
                try:
                    radius_f = float(radius_km)
                except (TypeError, ValueError) as exc:
                    raise UsTransitError("radius_km must be a number.", reason="invalid_radius_km") from exc
            if not math.isfinite(radius_f) or radius_f <= 0 or radius_f > 50:
                raise UsTransitError("radius_km must be between 0 and 50.", reason="invalid_radius_km")
            near = (lat_f, lon_f, radius_f)
        route_query = _clean(route)
        now_ts = float(self._clock())
        base = {
            "ok": True,
            "agency": agency_key,
            "label": cfg.get("label"),
            "fetched_at": iso_utc(now_ts),
            "realtime_auth": self._rt_auth_info(cfg),
            "route": route_query,
            "near": {"latitude": near[0], "longitude": near[1], "radius_km": near[2]} if near else None,
            "total": 0,
            "skipped": 0,
            "count": 0,
            "limit": lim,
            "vehicles": [],
            "caveats": list(CAVEATS),
        }

        if cfg.get("licence_gated"):
            return {
                **base,
                "decoded": False,
                "mode": "licence_gated",
                "source": None,
                "gtfs_realtime_version": None,
                "vehiclepositions": {"endpoint": None, "ok": False, "status": None, "bytes": None, "entities": None, "error": "Licence-gated feed (see page_url); not auto-fetched.", "reason": "licence_gated"},
                "tripupdates": {"endpoint": None, "ok": False, "status": None, "bytes": None, "entities": None, "error": None, "reason": "licence_gated"},
                "alerts": {"endpoint": None, "ok": False, "status": None, "bytes": None, "entities": None, "error": None, "reason": "licence_gated"},
                "page_url": cfg.get("page_url"),
                "note": "This agency's realtime feed is licence-gated behind the agency acceptance page; this plugin does not bypass that gate and invents no positions.",
            }

        missing = self._rt_key_missing(cfg)
        if missing is not None:
            setting, env_name, kind = missing
            vp_url = cfg.get("rt_vehiclepositions")
            _real, display_url, _headers = self._rt_fetch_url(cfg, str(vp_url)) if vp_url else (None, None, {})
            health = {"endpoint": display_url, "ok": False, "status": None, "bytes": None, "entities": None, "error": f"API key missing (set the {setting} setting or {env_name} environment variable).", "reason": "key_missing"}
            return {
                **base,
                "decoded": False,
                "mode": "key_missing",
                "source": display_url,
                "gtfs_realtime_version": None,
                "vehiclepositions": health,
                "tripupdates": {**health, "endpoint": self._rt_fetch_url(cfg, str(cfg.get("rt_tripupdates")))[1] if cfg.get("rt_tripupdates") else None},
                "alerts": {**health, "endpoint": self._rt_fetch_url(cfg, str(cfg.get("rt_alerts")))[1] if cfg.get("rt_alerts") else None},
                "note": f"This agency's GTFS-Realtime feed requires a free API key sent as the {kind}. No key is configured (set {setting} in plugin settings or {env_name} in the environment — never echoed here), so the endpoint was not called and no positions are invented.",
            }

        tu_health = self._rt_health(agency_key, cfg, "tripupdates", None)
        alerts_health = self._rt_health(agency_key, cfg, "alerts", None)

        if cfg.get("rt_health_only") or not cfg.get("rt_vehiclepositions"):
            if cfg.get("rt_vehiclepositions"):
                # Health-only agency with a configured VP URL (e.g. LA Metro
                # Swiftly 401s): probe it so the failure stays visible.
                vp_health = self._rt_health(agency_key, cfg, "vehiclepositions", None)
            else:
                vp_health = {"endpoint": None, "ok": False, "status": None, "bytes": None, "entities": None, "error": "No vehiclepositions endpoint configured for this agency.", "reason": "not_configured"}
            return {
                **base,
                "decoded": False,
                "mode": "health_only",
                "source": None,
                "gtfs_realtime_version": None,
                "vehiclepositions": vp_health,
                "tripupdates": tu_health,
                "alerts": alerts_health,
                "note": "Health-only agency: " + str(cfg.get("verification_rt") or "No GTFS-Realtime vehiclepositions endpoint is configured; no positions are invented."),
            }

        vp_url = str(cfg.get("rt_vehiclepositions"))
        real_url, display_url, headers = self._rt_fetch_url(cfg, vp_url)
        try:
            body = self._fetch_bytes(
                f"{cfg.get('label')} GTFS-Realtime vehiclepositions",
                real_url,
                allowed_hosts=_hosts_for(cfg),
                accept="application/x-protobuf, */*;q=0.5",
                max_bytes=MAX_RT_BYTES,
                headers_extra=headers,
                redirect_suffixes=tuple(cfg.get("redirect_suffixes") or ()),
            )
        except UsTransitError as exc:
            health = {"endpoint": display_url, "ok": False, "status": exc.status, "bytes": None, "entities": None, "error": self._scrub(str(exc)), "reason": exc.reason}
            return {
                **base,
                "decoded": False,
                "mode": "unavailable",
                "source": display_url,
                "gtfs_realtime_version": None,
                "vehiclepositions": health,
                "tripupdates": tu_health,
                "alerts": alerts_health,
                "note": "Vehiclepositions endpoint could not be fetched; reporting health only, no positions invented.",
            }

        vehicles: list[dict[str, Any]] = []
        skipped = 0
        decoded = True
        decode_error: str | None = None
        version: str | None = None
        entities_total: int | None = None
        try:
            version = gtfsrt.feed_header_version(body)
            entities_total = gtfsrt.count_entities(body)
            vehicles, skipped = gtfsrt.decode_vehicle_positions(body)
        except gtfsrt.ProtobufError as exc:
            decoded = False
            decode_error = str(exc)
            vehicles, skipped = [], 0

        enriched: list[dict[str, Any]] = []
        for vehicle in vehicles:
            item = dict(vehicle)
            ts = item.get("timestamp")
            item["timestamp_iso"] = iso_utc(ts) if isinstance(ts, (int, float)) else None
            item["age_seconds"] = int(now_ts - ts) if isinstance(ts, (int, float)) else None
            if near is not None:
                dist = haversine_km(near[0], near[1], float(item["latitude"]), float(item["longitude"]))
                if dist > near[2]:
                    continue
                item["distance_km"] = round(dist, 3)
            if route_query and not _match_tokens(route_query, item.get("route_id"), item.get("trip_id")):
                if str(item.get("route_id")) != route_query:
                    continue
            enriched.append(item)
        if near is not None:
            enriched.sort(key=lambda v: (v.get("distance_km") if v.get("distance_km") is not None else 1e18, str(v.get("vehicle_id"))))
        total_before_limit = len(enriched)
        page = enriched[:lim]
        if cfg.get("rt_note"):
            rt_note_suffix = " " + str(cfg.get("rt_note"))
        else:
            rt_note_suffix = ""
        if decoded:
            note = "Vehicle positions decoded with the minimal protobuf wire parser (FeedEntity.vehicle -> VehiclePosition position/timestamp/vehicle, TripDescriptor route_id field 5). Trip-updates and alerts endpoints are health-only (bytes + entity counts). Entities without a plausible position are counted as skipped." + rt_note_suffix
            if entities_total == 0:
                note = "Vehiclepositions endpoint answered with a header-only feed (0 entities) at fetch time, so no vehicles are shown — an empty upstream feed, reported honestly rather than filled with invented positions. Trip-updates/alerts health is shown alongside."
        else:
            note = f"Vehiclepositions protobuf could not be decoded reliably ({decode_error}); reporting endpoint health and byte counts only — no positions invented." + rt_note_suffix
        return {
            **base,
            "decoded": decoded,
            "mode": "decoded" if decoded else "unavailable",
            "source": display_url,
            "gtfs_realtime_version": version,
            "vehiclepositions": {"endpoint": display_url, "ok": decoded, "status": 200, "bytes": len(body), "entities": entities_total, "error": decode_error},
            "tripupdates": tu_health,
            "alerts": alerts_health,
            "total": total_before_limit,
            "skipped": skipped,
            "count": len(page),
            "vehicles": page,
            "note": note,
        }

    # -- status ---------------------------------------------------------------------

    def _agency_entry(self, agency_key: str, cfg: Mapping[str, Any]) -> dict[str, Any]:
        auth = cfg.get("rt_auth")
        if cfg.get("licence_gated"):
            mode = "licence_gated"
        elif auth and str(auth) not in OPTIONAL_RT_AUTH:
            mode = "api_key_required"
        elif cfg.get("rt_health_only") or not cfg.get("rt_vehiclepositions"):
            mode = "health_only"
        else:
            mode = "keyless"
        return {
            "agency": agency_key,
            "label": cfg.get("label"),
            "short_name": cfg.get("short_name"),
            "timezone_default": cfg.get("timezone"),
            "page_url": cfg.get("page_url"),
            "static": {
                "configured": bool(cfg.get("static_urls")),
                "urls": list(cfg.get("static_urls") or []),
                "probe_urls": list(cfg.get("static_probe_urls") or []),
                "provenance": cfg.get("static_provenance"),
                "verification": cfg.get("verification_static"),
                "licence_gated": bool(cfg.get("licence_gated")),
                "static_unavailable": bool(cfg.get("static_unavailable")),
                "auth": self._auth_info(str(cfg["static_auth"])) if cfg.get("static_auth") else {"type": "none", "setting": None, "environment": None, "present": True, "source": None, "required": False},
                "gated_urls": list(cfg.get("licence_gated_urls") or []),
                "cache": self._cache_info(agency_key),
            },
            "realtime": {
                "mode": mode,
                "auth": self._rt_auth_info(cfg),
                "vehiclepositions_url": self._rt_fetch_url(cfg, str(cfg["rt_vehiclepositions"]))[1] if cfg.get("rt_vehiclepositions") else None,
                "tripupdates_url": self._rt_fetch_url(cfg, str(cfg["rt_tripupdates"]))[1] if cfg.get("rt_tripupdates") else None,
                "alerts_url": self._rt_fetch_url(cfg, str(cfg["rt_alerts"]))[1] if cfg.get("rt_alerts") else None,
                "verification": cfg.get("verification_rt"),
            },
        }

    def status(self, agency: Any = None, *, probe: bool = True) -> dict[str, Any]:
        selected_key: str | None = None
        selected_cfg: Mapping[str, Any] | None = None
        if agency is not None and not (isinstance(agency, str) and not agency.strip()):
            selected_key, selected_cfg = self.resolve_agency(agency)
        pairs = [(selected_key, selected_cfg)] if selected_key else sorted(AGENCIES.items())
        agencies = [self._agency_entry(key, cfg) for key, cfg in pairs]
        result: dict[str, Any] = {
            "ok": True,
            "plugin": "us-transit-desk",
            "version": VERSION,
            "checked_at": iso_utc(self._clock()),
            "toolset": "us-transit",
            "verified": True,
            "verified_at": VERIFIED_AT,
            "settings": self.settings(),
            "settings_errors": [],
            "agency": selected_key,
            "agencies": agencies,
            "agency_count": len(agencies),
            "allowed_hosts": sorted(ALLOWED_HOSTS),
            "fallbacks": [
                {
                    "name": "NJ Transit (intentionally omitted)",
                    "url": None,
                    "verification": NJ_TRANSIT_NOTE + " 2027-01-02 probes: guessed static zip URLs on www.njtransit.com returned HTTP 404; no agency entry is configured for nj-transit, so no fabricated NJ Transit data is served.",
                }
            ],
            "caveats": list(CAVEATS),
            "probes": [],
        }
        if not probe:
            result["note"] = (
                "probe=False: no network calls made; per-agency verification strings reflect the live "
                "2027-01-02 probes recorded in each agency entry, and cache state is from profile plugin state."
            )
            return result

        probes: list[dict[str, Any]] = []
        targets: list[tuple[str, Mapping[str, Any]]] = [(selected_key, selected_cfg)] if selected_key and selected_cfg else sorted(AGENCIES.items())
        for agency_key, cfg in targets:
            if selected_key:
                # Single-agency probe also loads static GTFS (download if cold).
                if cfg.get("licence_gated"):
                    probes.append({"name": f"{agency_key}:static_gtfs", "ok": False, "reason": "licence_gated", "error": "Licence-gated feed; not fetched. See page_url."})
                elif cfg.get("static_unavailable"):
                    probes.append({"name": f"{agency_key}:static_gtfs", "ok": False, "reason": "static_unavailable", "urls": list(cfg.get("static_probe_urls") or []), "error": str(cfg.get("verification_static") or "No verified static feed configured.")})
                elif cfg.get("static_urls"):
                    try:
                        feed = self._load_feed(agency_key, cfg)
                        probes.append({"name": f"{agency_key}:static_gtfs", "ok": True, "source_url": feed.get("source_url"), "zip_bytes": feed.get("zip_bytes"), "counts": feed.get("counts"), "cached": bool(feed.get("cached")), "fetched_at": feed.get("fetched_at"), "timezone": self._feed_timezone(feed, cfg)})
                    except UsTransitError as exc:
                        probes.append({"name": f"{agency_key}:static_gtfs", "ok": False, "error": str(exc), "reason": exc.reason})
            # Realtime health probes (no static downloads in all-agency mode).
            if cfg.get("licence_gated"):
                probes.append({"name": f"{agency_key}:vehiclepositions", "ok": False, "reason": "licence_gated", "endpoint": None, "error": "Licence-gated feed; not fetched."})
                continue
            missing = self._rt_key_missing(cfg)
            if missing is not None:
                probes.append({"name": f"{agency_key}:vehiclepositions", "ok": False, "reason": "key_missing", "endpoint": self._rt_fetch_url(cfg, str(cfg.get("rt_vehiclepositions")))[1] if cfg.get("rt_vehiclepositions") else None, "error": f"API key missing (set the {missing[0]} setting or {missing[1]} environment variable); endpoint not called."})
                continue
            for kind in ("vehiclepositions", "tripupdates", "alerts"):
                field = {"vehiclepositions": "rt_vehiclepositions", "tripupdates": "rt_tripupdates", "alerts": "rt_alerts"}[kind]
                if not cfg.get(field):
                    continue
                health = self._rt_health(agency_key, cfg, kind, None)
                probes.append({"name": f"{agency_key}:{kind}", **health})
        result["probes"] = probes
        # Refresh cache info in agency entries after any downloads.
        result["agencies"] = [self._agency_entry(key, cfg) for key, cfg in pairs]
        result["note"] = (
            "Live probes attempted per agency (single-agency probe includes the static GTFS download/cache path; "
            "all-agency probe checks realtime health + cache state only and does not download static feeds). "
            "Failures are reported per-probe (ok=false) rather than failing the whole call."
        )
        return result
