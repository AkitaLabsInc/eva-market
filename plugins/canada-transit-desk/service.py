"""Canada Transit Desk service: per-agency static GTFS + GTFS-Realtime.

Generalizes the niagara-region-desk GTFS engine (stdlib csv/zipfile static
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
- API keys (STM ``apiKey`` header, TransLink ``apikey`` query param) are read
  from plugin settings first, then the ``STM_API_KEY`` / ``TRANSLINK_API_KEY``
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

STATCAN_FALLBACK_URL = "https://www150.statcan.gc.ca/n1/pub/23-26-0003/2025001/zip/canadian_public_transit_network_database.zip"

DEFAULT_CACHE_TTL = 86400
DEFAULT_TIMEOUT = 30
MAX_GTFS_ZIP_BYTES = 160 * 1024 * 1024  # STM's verified zip alone is ~74 MB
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
    "GTFS-Realtime vehicle positions are decoded with a minimal protobuf wire parser; entities without a plausible position are skipped and counted, never invented. Trip-updates and alerts endpoints are health-only here (bytes + entity counts). Where a vehiclepositions feed is empty (header only), or no key is configured for a key-required agency, transit_realtime says so explicitly.",
    "Barrie Transit GTFS is licence-gated behind the City of Barrie's acceptance form (with CAPTCHA); this plugin does not bypass that gate. Direct feed URLs found behind it are recorded in the barrie agency entry for status transparency, and its tools return licence_gated until/unless the City publishes an ungated feed.",
    "Statistics Canada's Canadian Public Transit Network Database zip is the documented fallback for agencies without a verified direct feed: https://www150.statcan.gc.ca/n1/pub/23-26-0003/2025001/zip/canadian_public_transit_network_database.zip — it returned a Cloudflare 403 challenge when probed on 2027-01-02 and was not needed (every agency below has a direct feed or licence/status-only handling), so no StatCan download is attempted.",
    "Public transit information only; schedules and realtime positions can lag or be wrong and are not for safety-critical use.",
]

# ---------------------------------------------------------------------------
# Per-agency configuration. Counts in ``verification_*`` are parsed data rows
# (header excluded) from the zips actually downloaded on 2027-01-02.
# ---------------------------------------------------------------------------

TTC_STATIC_URL = "https://ckan0.cf.opendata.inter.prod-toronto.ca/dataset/7795b45e-e65a-4465-81fc-c36b9dfff169/resource/cfb6b2b8-6191-41e3-bda1-b175c51148cb/download/opendata_ttc_schedules.zip"

AGENCIES: dict[str, dict[str, Any]] = {
    "ttc": {
        "label": "Toronto Transit Commission (TTC)",
        "short_name": "TTC",
        "timezone": "America/Toronto",
        "page_url": "https://open.toronto.ca/dataset/ttc-gtfs/",
        "static_urls": [TTC_STATIC_URL],
        "static_provenance": "direct agency feed via Toronto Open Data CKAN (the open.toronto.ca dataset backend, package ttc-routes-and-schedules)",
        "verification_static": "2027-01-02: HTTP 200 application/zip, 28866841 bytes; parsed 230 routes / 9354 stops / 102184 trips / 3324924 stop_times. (All-modes feed incl. subway; the surface-only BusTime variant was not used.)",
        "verification_rt": "2027-01-02: keyless https://bustime.ttc.ca/gtfsrt/vehicles HTTP 200, 99523 bytes; minimal wire parser decoded 1392 vehicles. trips HTTP 200 (1797 entities) and alerts HTTP 200 (17 entities) health-only. Bus/streetcar only per TTC — no subway vehiclepositions endpoint.",
        "rt_vehiclepositions": "https://bustime.ttc.ca/gtfsrt/vehicles",
        "rt_tripupdates": "https://bustime.ttc.ca/gtfsrt/trips",
        "rt_alerts": "https://bustime.ttc.ca/gtfsrt/alerts",
        "rt_auth": None,
    },
    "stm": {
        "label": "Société de transport de Montréal (STM)",
        "short_name": "STM",
        "timezone": "America/Montreal",
        "page_url": "https://www.stm.info/en/developers",
        "static_urls": ["https://www.stm.info/sites/default/files/gtfs/gtfs_stm.zip"],
        "static_provenance": "direct agency feed (public zip; redirects within www.stm.info to its getcontentasset URL)",
        "verification_static": "2027-01-02: HTTP 200 application/zip, 74181968 bytes; parsed 207 routes / 8843 stops / 254608 trips / 9117465 stop_times. The largest feed in this plugin (160 MB download cap).",
        "verification_rt": "2027-01-02: https://api.stm.info/pub/od/gtfs-rt/ic/v2/vehiclePositions without a key returned HTTP 400 'Invalid API Key' (tripUpdates and alerts likewise). RT v2 needs a free apiKey header from the STM developer portal — set stm_api_key (or STM_API_KEY env); without it transit_realtime returns the labelled key-missing result and never calls the endpoint.",
        "rt_vehiclepositions": "https://api.stm.info/pub/od/gtfs-rt/ic/v2/vehiclePositions",
        "rt_tripupdates": "https://api.stm.info/pub/od/gtfs-rt/ic/v2/tripUpdates",
        "rt_alerts": "https://api.stm.info/pub/od/gtfs-rt/ic/v2/alerts",
        "rt_auth": "stm_api_key",
    },
    "miway": {
        "label": "MiWay (Mississauga)",
        "short_name": "MiWay",
        "timezone": "America/Toronto",
        "page_url": "https://www.miway.ca/",
        "static_urls": ["https://www.miapp.ca/GTFS/google_transit.zip"],
        "static_provenance": "direct agency feed",
        "verification_static": "2027-01-02: HTTP 200, 12713142 bytes; parsed 67 routes / 4067 stops / 47302 trips / 1825325 stop_times.",
        "verification_rt": "2027-01-02: keyless VehiclePositions.pb HTTP 200; decoded 182 vehicles. TripUpdates.pb HTTP 200 (211 entities) health-only. No alerts endpoint verified at the parallel /Alert/Alerts.pb or /ServiceAlert/Alerts.pb paths (both 404), so alerts is not configured.",
        "rt_vehiclepositions": "https://www.miapp.ca/GTFS_RT/Vehicle/VehiclePositions.pb",
        "rt_tripupdates": "https://www.miapp.ca/GTFS_RT/TripUpdate/TripUpdates.pb",
        "rt_alerts": None,
        "rt_auth": None,
    },
    "brampton": {
        "label": "Brampton Transit",
        "short_name": "Brampton Transit",
        "timezone": "America/Toronto",
        "page_url": "https://geohub-brampton.opendata.arcgis.com/pages/brampton-transit",
        "static_urls": ["https://www.arcgis.com/sharing/rest/content/items/a355aabd5a8c490186bdce559c9c75fb/data"],
        "static_provenance": "direct agency feed via the ArcGIS item linked from Brampton GeoHub's Brampton Transit page (Transit API service links)",
        "verification_static": "2027-01-02: HTTP 200 application/zip, 12679189 bytes; parsed 71 routes / 2882 stops / 50750 trips / 1918523 stop_times. Feed agency_timezone is America/New_York (honoured over the America/Toronto default).",
        "verification_rt": "2027-01-02: keyless merged_VehiclePosition.pb HTTP 200; decoded 166 vehicles. merged_TripUpdate.pb 146 entities, merged_Alert.pb 0 entities — health-only.",
        "rt_vehiclepositions": "https://gtfs-rt-merge.prod.bt-cadavl.com/BramptonTransit/GTFS/merged_VehiclePosition.pb",
        "rt_tripupdates": "https://gtfs-rt-merge.prod.bt-cadavl.com/BramptonTransit/GTFS/merged_TripUpdate.pb",
        "rt_alerts": "https://gtfs-rt-merge.prod.bt-cadavl.com/BramptonTransit/GTFS/merged_Alert.pb",
        "rt_auth": None,
    },
    "translink": {
        "label": "TransLink (Metro Vancouver)",
        "short_name": "TransLink",
        "timezone": "America/Vancouver",
        "page_url": "https://www.translink.ca/about-us/doing-business-with-translink/app-developer-resources/gtfs/gtfs-data",
        "static_urls": ["https://gtfs-static.translink.ca/gtfs/google_transit.zip"],
        "static_provenance": "direct agency feed (public zip from TransLink's GTFS developer resources)",
        "verification_static": "2027-01-02: HTTP 200, 39967802 bytes; parsed 238 routes / 8952 stops / 126446 trips / 3705840 stop_times.",
        "verification_rt": "2027-01-02: https://gtfsapi.translink.ca/v3/gtfsposition with no key and with a dummy key both returned HTTP 403. RT v3 needs a free apikey query parameter — set translink_api_key (or TRANSLINK_API_KEY env); without it transit_realtime returns the labelled key-missing result and never calls the endpoint. The key is never echoed (endpoint URLs are shown with apikey=***).",
        "rt_vehiclepositions": "https://gtfsapi.translink.ca/v3/gtfsposition",
        "rt_tripupdates": "https://gtfsapi.translink.ca/v3/gtfsrealtime",
        "rt_alerts": "https://gtfsapi.translink.ca/v3/gtfsalerts",
        "rt_auth": "translink_api_key",
    },
    "calgary": {
        "label": "Calgary Transit",
        "short_name": "Calgary Transit",
        "timezone": "America/Edmonton",
        "page_url": "https://data.calgary.ca/Transportation-Transit/Calgary-Transit-Scheduling-Data/npk7-z3bj",
        "static_urls": ["https://data.calgary.ca/download/npk7-z3bj/application%2Fzip"],
        "static_provenance": "direct agency feed via Open Calgary (Socrata download endpoint npk7-z3bj, which 302-redirects to a presigned S3 object — redirect following is allow-listed to *.amazonaws.com for this agency only)",
        "verification_static": "2027-01-02: HTTP 200 after redirect, 21592837 bytes; parsed 522 routes / 6311 stops / 76368 trips / 2562711 stop_times.",
        "verification_rt": "2027-01-02: vehiclepositions download (am7c-qe3u) HTTP 200 but header-only (15 bytes, 0 entities) on repeated probes — configured, and transit_realtime reports the empty feed honestly rather than inventing positions. tripupdates (gs4m-mdc2) 1133 entities, alerts (jhgn-ynqj) 3 entities — health-only.",
        "rt_vehiclepositions": "https://data.calgary.ca/download/am7c-qe3u/application%2Foctet-stream",
        "rt_tripupdates": "https://data.calgary.ca/download/gs4m-mdc2/application%2Foctet-stream",
        "rt_alerts": "https://data.calgary.ca/download/jhgn-ynqj/application%2Foctet-stream",
        "rt_auth": None,
        "redirect_suffixes": (".amazonaws.com",),
    },
    "ets": {
        "label": "Edmonton Transit Service (ETS)",
        "short_name": "ETS",
        "timezone": "America/Edmonton",
        "page_url": "https://www.edmonton.ca/transit-residents",
        "static_urls": ["https://gtfs.edmonton.ca/TMGTFSRealTimeWebService/GTFS/GTFS.zip"],
        "static_provenance": "direct agency feed (regional export: ETS plus St. Albert, Strathcona County and connecting services in one zip)",
        "verification_static": "2027-01-02: HTTP 200, 19126885 bytes; parsed 240 routes / 6848 stops / 96062 trips / 3147890 stop_times across 7 agency rows.",
        "verification_rt": "2027-01-02: keyless VehiclePositions.pb over HTTPS HTTP 200; decoded 299 vehicles (the http:// form 301s to the same HTTPS feed). TripUpdates.pb 879 entities, Alerts.pb 8 entities — health-only.",
        "rt_vehiclepositions": "https://gtfs.edmonton.ca/TMGTFSRealTimeWebService/Vehicle/VehiclePositions.pb",
        "rt_tripupdates": "https://gtfs.edmonton.ca/TMGTFSRealTimeWebService/TripUpdate/TripUpdates.pb",
        "rt_alerts": "https://gtfs.edmonton.ca/TMGTFSRealTimeWebService/Alert/Alerts.pb",
        "rt_auth": None,
    },
    "rtc": {
        "label": "Réseau de transport de la capitale (RTC), Québec City",
        "short_name": "RTC",
        "timezone": "America/Montreal",
        "page_url": "https://www.rtcquebec.ca/donnees-ouvertes",
        "static_urls": ["https://cdn.rtcquebec.ca/Site_Internet/DonneesOuvertes/googletransit.zip"],
        "static_provenance": "direct agency feed (RTC open-data CDN)",
        "verification_static": "2027-01-02: HTTP 200, 18008374 bytes; parsed 150 routes / 8380 stops / 36975 trips / 1594920 stop_times. calendar.txt is header-only — service days come entirely from calendar_dates.txt (handled).",
        "verification_rt": "2027-01-02: no GTFS-Realtime endpoint published (consistent with the GTFS Scorecard RTC record). transit_realtime(rtc) is health-only by design and invents nothing.",
        "rt_vehiclepositions": None,
        "rt_tripupdates": None,
        "rt_alerts": None,
        "rt_auth": None,
        "rt_health_only": True,
    },
    "bctransit-victoria": {
        "label": "BC Transit — Victoria Regional Transit System",
        "short_name": "BC Transit Victoria",
        "timezone": "America/Vancouver",
        "page_url": "https://www.bctransit.com/open-data/",
        "static_urls": ["https://bct.tmix.se/Tmix.Cap.TdExport.WebApi/gtfs/?operatorIds=48"],
        "static_provenance": "direct operator feed linked from BC Transit's open-data page (Victoria operatorIds=48)",
        "verification_static": "2027-01-02: HTTP 200 application/zip, 11682661 bytes; parsed 69 routes / 2369 stops / 23820 trips / 920561 stop_times. No calendar.txt — services defined via calendar_dates.txt (handled).",
        "verification_rt": "2027-01-02: vehicleupdates.pb?operatorIds=48 HTTP 200 but header-only (15 bytes, 0 entities) on 3 consecutive probes — configured, reported honestly as an empty feed. tripupdates.pb 393 entities, alerts.pb 41 entities — health-only.",
        "rt_vehiclepositions": "https://bct.tmix.se/gtfs-realtime/vehicleupdates.pb?operatorIds=48",
        "rt_tripupdates": "https://bct.tmix.se/gtfs-realtime/tripupdates.pb?operatorIds=48",
        "rt_alerts": "https://bct.tmix.se/gtfs-realtime/alerts.pb?operatorIds=48",
        "rt_auth": None,
    },
    "bctransit-kamloops": {
        "label": "BC Transit — Kamloops Transit System",
        "short_name": "BC Transit Kamloops",
        "timezone": "America/Vancouver",
        "page_url": "https://www.bctransit.com/open-data/",
        "static_urls": ["https://bct.tmix.se/Tmix.Cap.TdExport.WebApi/gtfs/?operatorIds=46"],
        "static_provenance": "direct operator feed linked from BC Transit's open-data page (Kamloops operatorIds=46)",
        "verification_static": "2027-01-02: HTTP 200 application/zip, 1358167 bytes; parsed 26 routes / 595 stops / 4188 trips / 121189 stop_times. No calendar.txt — services via calendar_dates.txt (handled).",
        "verification_rt": "2027-01-02: vehicleupdates.pb?operatorIds=46 HTTP 200 but header-only (15 bytes, 0 entities) at probe time — configured, reported honestly. tripupdates.pb 88 entities, alerts.pb 11 entities — health-only.",
        "rt_vehiclepositions": "https://bct.tmix.se/gtfs-realtime/vehicleupdates.pb?operatorIds=46",
        "rt_tripupdates": "https://bct.tmix.se/gtfs-realtime/tripupdates.pb?operatorIds=46",
        "rt_alerts": "https://bct.tmix.se/gtfs-realtime/alerts.pb?operatorIds=46",
        "rt_auth": None,
    },
    "london": {
        "label": "London Transit Commission (London, ON)",
        "short_name": "London Transit",
        "timezone": "America/Toronto",
        "page_url": "https://www.londontransit.ca/",
        "static_urls": ["https://www.londontransit.ca/gtfsfeed/google_transit.zip"],
        "static_provenance": "direct agency feed",
        "verification_static": "2027-01-02: HTTP 200, 4773045 bytes; parsed 38 routes / 1946 stops / 14500 trips / 619098 stop_times.",
        "verification_rt": "2027-01-02: gtfs.ltconline.ca answers only over plain HTTP (HTTPS resets the connection; HTTP 200 file/download). VehiclePositions.pb decoded 100 vehicles; TripUpdate/TripUpdates.pb 514 entities, Alert/Alerts.pb 30 entities — health-only. A .json vehicle variant also exists but the protobuf feed is used. Plain HTTP is allow-listed for this host only.",
        "rt_vehiclepositions": "http://gtfs.ltconline.ca/Vehicle/VehiclePositions.pb",
        "rt_tripupdates": "http://gtfs.ltconline.ca/TripUpdate/TripUpdates.pb",
        "rt_alerts": "http://gtfs.ltconline.ca/Alert/Alerts.pb",
        "rt_auth": None,
    },
    "regina": {
        "label": "Regina Transit (City of Regina)",
        "short_name": "Regina Transit",
        "timezone": "America/Regina",
        "page_url": "https://regina.ca/",
        "static_urls": ["https://opengis.regina.ca/reginagtfs/google_transit.zip"],
        "static_provenance": "direct agency feed (City of Regina opengis directory listing)",
        "verification_static": "2027-01-02: HTTP 200, 2692974 bytes; parsed 44 routes / 1372 stops / 6392 trips / 345738 stop_times.",
        "verification_rt": "2027-01-02: only a service-alerts feed verified — https://transitlive.com/gtfs-rt/alerts.pb HTTP 200 (6 entities, health-only). vehiclepositions.pb / VehiclePositions.pb / tripupdates.pb guesses on the same host all 404'd, so no vehicle feed is configured; transit_realtime(regina) is health-only.",
        "rt_vehiclepositions": None,
        "rt_tripupdates": None,
        "rt_alerts": "https://transitlive.com/gtfs-rt/alerts.pb",
        "rt_auth": None,
        "rt_health_only": True,
    },
    "barrie": {
        "label": "Barrie Transit",
        "short_name": "Barrie Transit",
        "timezone": "America/Toronto",
        "page_url": "https://www.barrie.ca/services-payments/transportation-parking/barrie-transit/barrie-gtfs",
        "static_urls": [],
        "static_provenance": "licence-gated: the City of Barrie serves GTFS only after licence acceptance on its Barrie GTFS page (form + CAPTCHA). This plugin does not bypass that gate, so no feed URL is auto-fetched for barrie.",
        "verification_static": "2027-01-02 probe (not configured for auto-fetch): the licence page links http://www.myridebarrie.ca/gtfs/ whose directory listing exposes google_transit.zip (1748070 bytes; parsed 14 routes / 562 stops / 2643 trips / 104774 stop_times; feed agency_timezone America/New_York). Because access is licence-gated on the City page, barrie tools return licence_gated with the page link instead of silently downloading around the acceptance.",
        "verification_rt": "2027-01-02 probe (not configured): GTFS_VehiclePositions.pb in the same gated directory decoded 29 vehicles. Not auto-fetched for the same licence reason; transit_realtime(barrie) returns the labelled licence_gated result.",
        "rt_vehiclepositions": None,
        "rt_tripupdates": None,
        "rt_alerts": None,
        "rt_auth": None,
        "licence_gated": True,
        "licence_gated_urls": [
            "http://www.myridebarrie.ca/gtfs/google_transit.zip",
            "http://www.myridebarrie.ca/gtfs/GTFS_VehiclePositions.pb",
        ],
    },
    "sarnia": {
        "label": "Sarnia Transit",
        "short_name": "Sarnia Transit",
        "timezone": "America/Toronto",
        "page_url": "https://www.sarnia.ca/",
        "static_urls": ["https://metrolinx.tmix.se/gtfs/gtfs-sarnia.zip"],
        "static_provenance": "direct agency feed via the Metrolinx/Consat tmix host (the http:// form 301-redirects to this HTTPS URL)",
        "verification_static": "2027-01-02: HTTP 200, 702024 bytes; parsed 18 routes / 397 stops / 528 trips / 19115 stop_times.",
        "verification_rt": "2027-01-02: Transitland's f-sarnia~on~ca~rt record lists tripupdates.pb as the vehicle-positions URL, but that file decodes as trip updates (270 entities, 0 vehicles). The actual vehicle feed at the parallel vehicleupdates.pb path decoded 88 vehicles near 42.97/-82.36 on 2027-01-02 and is what is configured. alerts.pb 0 entities — health-only.",
        "rt_vehiclepositions": "https://metrolinx.tmix.se/gtfs-realtime-sarnia/vehicleupdates.pb",
        "rt_tripupdates": "https://metrolinx.tmix.se/gtfs-realtime-sarnia/tripupdates.pb",
        "rt_alerts": "https://metrolinx.tmix.se/gtfs-realtime-sarnia/alerts.pb",
        "rt_auth": None,
    },
    "milton": {
        "label": "Milton Transit",
        "short_name": "Milton Transit",
        "timezone": "America/Toronto",
        "page_url": "https://www.milton.ca/en/living-in-milton/transit.aspx",
        "static_urls": ["https://metrolinx.tmix.se/gtfs/gtfs-milton.zip"],
        "static_provenance": "direct agency feed via the Metrolinx/Consat tmix host (Town of Milton GTFS)",
        "verification_static": "2027-01-02: HTTP 200, 442076 bytes; parsed 20 routes / 422 stops / 1903 trips / 64747 stop_times.",
        "verification_rt": "2027-01-02: Transitland's f-milton~on~ca~rt record lists only tripupdates.pb + alerts.pb under gtfs-realtime-milton/. Probing vehicleupdates.pb there returned decoded positions near 42.97/-82.36 — Sarnia, not Milton (same vehicle id as Sarnia's feed), i.e. the milton realtime path serves Sarnia's data. No Milton vehicle feed is therefore configured; transit_realtime(milton) probes the listed tripupdates/alerts endpoints health-only and invents no Milton positions.",
        "rt_vehiclepositions": None,
        "rt_tripupdates": "https://metrolinx.tmix.se/gtfs-realtime-milton/tripupdates.pb",
        "rt_alerts": "https://metrolinx.tmix.se/gtfs-realtime-milton/alerts.pb",
        "rt_auth": None,
        "rt_health_only": True,
    },
    "yellowknife": {
        "label": "Yellowknife Transit",
        "short_name": "Yellowknife Transit",
        "timezone": "America/Yellowknife",
        "page_url": "https://www.yellowknife.ca/transit",
        "static_urls": ["https://passio3.com/yellowknife/passioTransit/gtfs/google_transit.zip"],
        "static_provenance": "vendor-hosted agency feed (Passio Technologies, the City of Yellowknife's transit vendor; Transitland f-yellowknife~transit current URL). The older cityexplorer.yellowknife.ca GTFS URL timed out on 2027-01-02 and is not used.",
        "verification_static": "2027-01-02: HTTP 200 application/zip, 77109 bytes; parsed 2 routes / 92 stops / 155 trips / 3154 stop_times. Feed agency_timezone is America/Edmonton (honoured over the America/Yellowknife default). No GTFS link was found on yellowknife.ca's transit pages themselves — the feed lives on the vendor host.",
        "verification_rt": "2027-01-02: no GTFS-Realtime protobuf endpoint found for Yellowknife Transit. transit_realtime(yellowknife) is health-only by design.",
        "rt_vehiclepositions": None,
        "rt_tripupdates": None,
        "rt_alerts": None,
        "rt_auth": None,
        "rt_health_only": True,
    },
    "whitehorse": {
        "label": "Whitehorse Transit",
        "short_name": "Whitehorse Transit",
        "timezone": "America/Whitehorse",
        "page_url": "https://www.whitehorse.ca/departments/public-transit",
        "static_urls": ["https://data.whitehorse.ca/Google_transit_Feed_Docs.zip"],
        "static_provenance": "direct agency feed (City of Whitehorse data host producer URL, also catalogued by MobilityData mdb-689)",
        "verification_static": "2027-01-02: HTTP 200, 355486 bytes; parsed 11 routes / 192 stops / 380 trips / 15504 stop_times. Feed contains frequencies.txt (headway trips flagged in feed summaries; transit_next lists explicit stop_times only). Feed agency_timezone is America/Los_Angeles (honoured over the America/Whitehorse default).",
        "verification_rt": "2027-01-02: Whitehorse realtime is TransLoc JSON (whitehorse.transloc.com JSONPRelay), not GTFS-Realtime protobuf — not decoded here. transit_realtime(whitehorse) is health-only by design and invents no positions.",
        "rt_vehiclepositions": None,
        "rt_tripupdates": None,
        "rt_alerts": None,
        "rt_auth": None,
        "rt_health_only": True,
    },
}

AGENCY_ALIASES = {
    "toronto": "ttc",
    "montreal": "stm",
    "mississauga": "miway",
    "vancouver": "translink",
    "calgary-transit": "calgary",
    "edmonton": "ets",
    "edmonton-transit": "ets",
    "quebec": "rtc",
    "quebec-city": "rtc",
    "victoria": "bctransit-victoria",
    "bc-victoria": "bctransit-victoria",
    "kamloops": "bctransit-kamloops",
    "bc-kamloops": "bctransit-kamloops",
    "london-ontario": "london",
    "ltc": "london",
    "regina-transit": "regina",
    "barrie-transit": "barrie",
    "sarnia-transit": "sarnia",
    "milton-transit": "milton",
    "yellowknife-transit": "yellowknife",
    "whitehorse-transit": "whitehorse",
}

KEY_SETTINGS = {
    "stm_api_key": "STM_API_KEY",
    "translink_api_key": "TRANSLINK_API_KEY",
}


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


class CanadaTransitError(RuntimeError):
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
        raise CanadaTransitError("date is required (YYYY-MM-DD).", reason="invalid_date")
    try:
        return datetime.strptime(cleaned, "%Y-%m-%d").date()
    except ValueError as exc:
        raise CanadaTransitError(f"date must be YYYY-MM-DD, got {cleaned!r}.", reason="invalid_date") from exc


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
        raise CanadaTransitError(f"{label} must be an integer.", reason=f"invalid_{label}")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise CanadaTransitError(f"{label} must be an integer.", reason=f"invalid_{label}") from exc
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


class CanadaTransitService:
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
            raise CanadaTransitError(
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
        raise CanadaTransitError(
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
            "stm_api_key": self._key_status("stm_api_key"),
            "translink_api_key": self._key_status("translink_api_key"),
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
            except CanadaTransitError:
                raise
            except Exception as exc:  # injected transport boundary
                raise CanadaTransitError(f"{provider}: request failed ({type(exc).__name__}).", reason="network") from exc
            if isinstance(payload, (bytes, bytearray)):
                body = bytes(payload)
            elif isinstance(payload, str):
                body = payload.encode("utf-8")
            elif isinstance(payload, (dict, list)):
                body = json.dumps(payload).encode("utf-8")
            else:
                raise CanadaTransitError(f"{provider}: unexpected fetcher payload ({type(payload).__name__}).", reason="bad_upstream_response")
            if len(body) > max_bytes:
                raise CanadaTransitError(f"{provider}: response too large.", reason="too_large")
            return body
        try:
            _, _, body = self._transport().get_bytes(
                provider, url, headers=headers, allowed_hosts=set(allowed_hosts),
                redirect_suffixes=redirect_suffixes, max_bytes=max_bytes,
            )
        except FetchError as exc:
            kind = exc.kind or "network"
            reason = {"rate_limit": "rate_limited", "too_large": "too_large", "parse": "bad_upstream_response"}.get(kind, kind)
            raise CanadaTransitError(self._scrub(str(exc)), reason=reason, status=exc.status) from exc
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
        return str(cfg.get("timezone") or "America/Toronto")

    def _parse_feed_zip(self, blob: bytes, source_url: str, cfg: Mapping[str, Any]) -> dict[str, Any]:
        label = str(cfg.get("label") or "GTFS")
        try:
            archive = zipfile.ZipFile(io.BytesIO(blob))
        except (zipfile.BadZipFile, OSError) as exc:
            raise CanadaTransitError(f"{label} GTFS: response was not a valid zip archive.", reason="bad_upstream_response") from exc
        names = {name.rsplit("/", 1)[-1]: name for name in archive.namelist()}

        def read_csv(key: str, *, required: bool = False) -> list[dict[str, Any]]:
            member = names.get(key)
            if member is None:
                if required:
                    raise CanadaTransitError(f"{label} GTFS: archive is missing {key}.", reason="bad_upstream_response")
                return []
            try:
                text = archive.read(member).decode("utf-8-sig", "replace")
            except (OSError, RuntimeError) as exc:
                raise CanadaTransitError(f"{label} GTFS: could not read {key}.", reason="bad_upstream_response") from exc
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
            raise CanadaTransitError(f"{label} GTFS: archive is missing stop_times.txt.", reason="bad_upstream_response")
        try:
            stop_times_text = archive.read(stop_times_member).decode("utf-8-sig", "replace")
        except (OSError, RuntimeError) as exc:
            raise CanadaTransitError(f"{label} GTFS: could not read stop_times.txt.", reason="bad_upstream_response") from exc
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
        last_exc: CanadaTransitError | None = None
        for url in cfg.get("static_urls") or []:
            try:
                blob = self._fetch_bytes(
                    f"{label} GTFS",
                    str(url),
                    allowed_hosts=hosts,
                    accept="application/zip, */*;q=0.5",
                    max_bytes=MAX_GTFS_ZIP_BYTES,
                    redirect_suffixes=suffixes,
                )
                feed = self._parse_feed_zip(blob, str(url), cfg)
                feed["cached"] = False
                feed["cache_age_seconds"] = 0
                self._persist_feed(agency, feed)
                self._memory_feeds[agency] = feed
                return feed
            except CanadaTransitError as exc:
                last_exc = exc
                errors.append(f"{url}: {exc}")
                continue
        detail = "; ".join(errors)
        raise CanadaTransitError(f"{label} GTFS: download failed. {detail}", reason=(last_exc.reason if last_exc else "network")) from last_exc

    def _load_feed(self, agency: str, cfg: Mapping[str, Any], *, refresh: bool = False) -> dict[str, Any]:
        if cfg.get("licence_gated"):
            raise CanadaTransitError(
                f"{cfg.get('label')}: static GTFS is licence-gated behind the City of Barrie acceptance page "
                f"({cfg.get('page_url')}); this plugin does not bypass the gate. Accept the licence there to download the feed directly.",
                reason="licence_gated",
            )
        if not cfg.get("static_urls"):
            raise CanadaTransitError(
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
                raise CanadaTransitError("Cached stop_times.txt could not be read.", reason="bad_upstream_response") from exc
        text = feed.get("stop_times_text")
        if text is None:
            raise CanadaTransitError("stop_times cache is unavailable; retry (it will re-download).", reason="bad_upstream_response")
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
            raise CanadaTransitError("radius_km must be a number.", reason="invalid_radius_km")
        else:
            try:
                radius = float(radius_km)
            except (TypeError, ValueError) as exc:
                raise CanadaTransitError("radius_km must be a number.", reason="invalid_radius_km") from exc
        if not math.isfinite(radius) or radius <= 0 or radius > 50:
            raise CanadaTransitError("radius_km must be between 0 and 50.", reason="invalid_radius_km")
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
            raise CanadaTransitError("lat and lon must be numbers.", reason="invalid_coordinates")
        try:
            lat_f, lon_f = float(lat), float(lon)
        except (TypeError, ValueError) as exc:
            raise CanadaTransitError("lat and lon must be numbers.", reason="invalid_coordinates") from exc
        if not (math.isfinite(lat_f) and -90 <= lat_f <= 90 and math.isfinite(lon_f) and -180 <= lon_f <= 180):
            raise CanadaTransitError("lat must be -90..90 and lon -180..180.", reason="invalid_coordinates")
        return lat_f, lon_f

    def _resolve_stop(self, feed: Mapping[str, Any], stop_query: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        query = _clean(stop_query)
        if not query:
            raise CanadaTransitError("stop is required (stop_id, stop_code or stop name).", reason="invalid_stop")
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
            raise CanadaTransitError(f"No stop matching {query!r} in the static GTFS feed.", reason="stop_not_found")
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
            raise CanadaTransitError("route is required (route_id, short name or long name).", reason="invalid_route")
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
                raise CanadaTransitError(f"No route matching {query!r} in the static GTFS feed.", reason="route_not_found")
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

    def _rt_auth_info(self, cfg: Mapping[str, Any]) -> dict[str, Any] | None:
        auth = cfg.get("rt_auth")
        if not auth:
            return {"type": "none", "setting": None, "environment": None, "present": True, "source": None}
        status = self._key_status(str(auth))
        auth_type = "api_key_header" if auth == "stm_api_key" else "api_key_param"
        return {"type": auth_type, "setting": status["setting"], "environment": status["environment"], "present": status["present"], "source": status["source"]}

    def _rt_key_missing(self, cfg: Mapping[str, Any]) -> tuple[str, str, str] | None:
        """(setting, env_name, kind) when a required key is absent, else None."""
        auth = cfg.get("rt_auth")
        if not auth:
            return None
        value, _source = self._api_key(str(auth))
        if value:
            return None
        kind = "apiKey header" if auth == "stm_api_key" else "apikey query parameter"
        return str(auth), KEY_SETTINGS[str(auth)], kind

    def _rt_fetch_url(self, cfg: Mapping[str, Any], url: str) -> tuple[str, str, dict[str, str]]:
        """Return (real_url, display_url, headers) applying any required key.

        The real URL/headers carry the secret; the display URL never does.
        """
        headers: dict[str, str] = {}
        auth = cfg.get("rt_auth")
        if auth == "stm_api_key":
            value, _ = self._api_key("stm_api_key")
            if value:
                headers["apiKey"] = value
            return url, url, headers
        if auth == "translink_api_key":
            value, _ = self._api_key("translink_api_key")
            if value:
                parsed = urllib.parse.urlsplit(url)
                query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
                query = [(k, v) for k, v in query if k.lower() != "apikey"]
                real_query = urllib.parse.urlencode(query + [("apikey", value)])
                display_query = urllib.parse.urlencode(query + [("apikey", "***")], safe="*")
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
        except CanadaTransitError as exc:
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
                raise CanadaTransitError("lat and lon must be provided together.", reason="invalid_coordinates")
            lat_f, lon_f = self._validate_lat_lon(lat, lon)
            if radius_km is None or radius_km == "":
                radius_f = 2.0
            elif isinstance(radius_km, bool):
                raise CanadaTransitError("radius_km must be a number.", reason="invalid_radius_km")
            else:
                try:
                    radius_f = float(radius_km)
                except (TypeError, ValueError) as exc:
                    raise CanadaTransitError("radius_km must be a number.", reason="invalid_radius_km") from exc
            if not math.isfinite(radius_f) or radius_f <= 0 or radius_f > 50:
                raise CanadaTransitError("radius_km must be between 0 and 50.", reason="invalid_radius_km")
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
                "note": "Barrie Transit realtime is licence-gated behind the City of Barrie acceptance form (with CAPTCHA); this plugin does not bypass that gate and invents no positions. Accept the licence on the Barrie GTFS page to use the feed directly.",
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
        except CanadaTransitError as exc:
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
        if decoded:
            note = "Vehicle positions decoded with the minimal protobuf wire parser (FeedEntity.vehicle -> VehiclePosition position/timestamp/vehicle, TripDescriptor route_id field 5). Trip-updates and alerts endpoints are health-only (bytes + entity counts). Entities without a plausible position are counted as skipped."
            if entities_total == 0:
                note = "Vehiclepositions endpoint answered with a header-only feed (0 entities) at fetch time, so no vehicles are shown — an empty upstream feed, reported honestly rather than filled with invented positions. Trip-updates/alerts health is shown alongside."
        else:
            note = f"Vehiclepositions protobuf could not be decoded reliably ({decode_error}); reporting endpoint health and byte counts only — no positions invented."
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
        elif auth:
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
                "provenance": cfg.get("static_provenance"),
                "verification": cfg.get("verification_static"),
                "licence_gated": bool(cfg.get("licence_gated")),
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
            "plugin": "canada-transit-desk",
            "version": VERSION,
            "checked_at": iso_utc(self._clock()),
            "toolset": "canada-transit",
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
                    "name": "Statistics Canada Canadian Public Transit Network Database (zip of per-agency GTFS folders)",
                    "url": STATCAN_FALLBACK_URL,
                    "verification": "2027-01-02: HEAD and ranged GET both returned HTTP 403 (Cloudflare challenge). Not used: every configured agency has a verified direct feed, a licence-gated page (barrie), or status/health-only handling, so no StatCan download is attempted. Recorded here as the documented fallback if a direct feed disappears.",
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
                elif cfg.get("static_urls"):
                    try:
                        feed = self._load_feed(agency_key, cfg)
                        probes.append({"name": f"{agency_key}:static_gtfs", "ok": True, "source_url": feed.get("source_url"), "zip_bytes": feed.get("zip_bytes"), "counts": feed.get("counts"), "cached": bool(feed.get("cached")), "fetched_at": feed.get("fetched_at"), "timezone": self._feed_timezone(feed, cfg)})
                    except CanadaTransitError as exc:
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
