"""Small geodesic helpers and shared limits for the flightradar plugin."""

from __future__ import annotations

import math

EARTH_RADIUS_KM = 6371.0088
NM_TO_KM = 1.852
MAX_ADSB_RADIUS_NM = 250
MAX_RADIUS_KM = MAX_ADSB_RADIUS_NM * NM_TO_KM  # 463.0 km, adsb.lol's /v2/point limit


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two WGS-84 points, in kilometres."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = phi2 - phi1
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def initial_bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float | None:
    """Initial great-circle bearing from point 1 to point 2, in [0, 360)."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlambda = math.radians(lon2 - lon1)
    y = math.sin(dlambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlambda)
    if x == 0.0 and y == 0.0:
        return None
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def radius_to_nm(radius_km: float) -> int:
    """Whole nautical miles to ask adsb.lol for, rounded up and clamped to its API limit."""
    nm = max(1, math.ceil(float(radius_km) / NM_TO_KM))
    return min(nm, MAX_ADSB_RADIUS_NM)


def bbox_around(lat: float, lon: float, radius_km: float) -> list[tuple[float, float, float, float]]:
    """Return one or two (lamin, lomin, lamax, lomax) boxes covering a circle.

    Two boxes are returned when the circle crosses the antimeridian, because an OpenSky
    bounding box cannot wrap past +/-180 degrees. Callers still apply an exact haversine
    radius check to the returned rows.
    """
    angle = float(radius_km) / EARTH_RADIUS_KM
    dlat = math.degrees(angle)
    lamin = max(-90.0, lat - dlat)
    lamax = min(90.0, lat + dlat)
    coslat = abs(math.cos(math.radians(lat)))
    if coslat < 1e-6:
        return [(lamin, -180.0, lamax, 180.0)]
    dlon = math.degrees(angle / coslat)
    lomin = lon - dlon
    lomax = lon + dlon
    if lomax - lomin >= 360.0:
        return [(lamin, -180.0, lamax, 180.0)]
    if lomin < -180.0:
        return [(lamin, -180.0, lamax, lomax), (lamin, lomin + 360.0, lamax, 180.0)]
    if lomax > 180.0:
        return [(lamin, lomin, lamax, 180.0), (lamin, -180.0, lamax, lomax - 360.0)]
    return [(lamin, lomin, lamax, lomax)]


def box_center_radius_nm(
    lamin: float, lomin: float, lamax: float, lomax: float
) -> tuple[float, float, int]:
    """Centre and smallest whole-nm circle radius that encloses a bounding box."""
    center_lat = (lamin + lamax) / 2.0
    center_lon = (lomin + lomax) / 2.0
    corners = (
        (lamin, lomin),
        (lamin, lomax),
        (lamax, lomin),
        (lamax, lomax),
    )
    radius_km = max(
        haversine_km(center_lat, center_lon, corner_lat, corner_lon)
        for corner_lat, corner_lon in corners
    )
    return center_lat, center_lon, max(1, math.ceil(radius_km / NM_TO_KM))
