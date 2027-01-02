"""Avalanche Canada forecasts and mountain weather for the avalanche-watch plugin.

Sources (verified live on 2027-01-02):

- Avalanche Canada Products API, ``https://api.avalanche.ca/forecasts/en``.
  ``GET /areas`` returned a GeoJSON FeatureCollection (25 features, ~173 KB),
  ``GET /metadata`` returned 25 region metadata objects (~38 KB),
  ``GET /products`` returned 25 full forecasts (~205 KB) and
  ``GET /products/{slug}`` returned one forecast (~7 KB) — all HTTP 200 without a key.
  ``GET /products/point?lat={lat}&long={lon}`` also answered HTTP 200. The developer
  documentation host docs.avalanche.ca did not resolve from the Eva host on 2027-01-02,
  so the endpoints were verified directly. Payloads use ``report.dangerRatings``
  (alp/tln/btl), ``report.problems`` with graphic ``factors`` (elevation, aspect,
  likelihood, size), ``report.confidence`` and ``report.summaries``. Product payloads
  carry UUIDs in ``area.name``; display names come from ``/metadata``.
- Open-Meteo Forecast API, ``https://api.open-meteo.com/v1/forecast`` (keyless,
  attribution CC BY 4.0) — 3-day daily max/min temperature, snowfall sum and max wind,
  plus hourly ``freezing_level_height`` reduced to per-day maxima.

Production transport is stdlib ``urllib`` only: HTTPS, a per-request timeout, a
descriptive User-Agent and a response size cap. Tests inject a
``fetcher(method, url, headers, data)`` returning :class:`HttpResult`, or monkeypatch
``urllib.request.urlopen``, so no test touches the network.

Avalanche forecasts are guidance only and can change quickly. Always check the
current official forecast at avalanche.ca, carry a transceiver, probe and shovel, get
avalanche training, and treat weather output as context only — never as an avalanche
forecast or a substitute for training or professional advice.
"""
from __future__ import annotations

import gzip
import html
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

VERSION = "0.1.0"
USER_AGENT = "Eva Avalanche Watch/0.1 (contact@example.invalid)"

AVALANCHE_API = "https://api.avalanche.ca/forecasts/en"
AVALANCHE_SITE = "https://avalanche.ca/"
AVALANCHE_DOCS = "https://docs.avalanche.ca/"
AVALANCHE_TERMS = "https://avalanche.ca/data-sharing-policy"
AVALANCHE_DEV = "https://avalanche.ca/developers/docs"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_DOCS = "https://open-meteo.com/en/docs"
OPEN_METEO_ATTRIBUTION = "Weather data by Open-Meteo.com (CC BY 4.0)"
AVALANCHE_ATTRIBUTION = "Avalanche Canada — https://avalanche.ca"

MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_QUERY_CHARS = 128
MAX_HIGHLIGHTS_CHARS = 1200
MAX_SUMMARY_CHARS = 800
MAX_PROBLEM_CHARS = 800
MAX_TERRAIN_CHARS = 600
MAX_CHOICES = 12
WEATHER_DAYS = 3
DAILY_VARIABLES = (
    "temperature_2m_max",
    "temperature_2m_min",
    "snowfall_sum",
    "wind_speed_10m_max",
)
HOURLY_VARIABLES = ("freezing_level_height",)

SAFETY_DISCLAIMER = (
    "Avalanche forecasts are guidance only and can change quickly. Always check the "
    "current official forecast at avalanche.ca before heading out, carry a "
    "transceiver, probe and shovel, travel with trained partners, and get avalanche "
    "training. This tool is not a substitute for training, local observation or "
    "official advice."
)

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
}

Fetcher = Callable[[str, str, dict[str, str], bytes | None], "HttpResult"]


class AvalancheError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class HttpResult:
    """Decoded transport result returned by an injected fetcher."""

    status: int
    headers: Mapping[str, str]
    body: bytes


# -- small normalizers ---------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _first_text(row: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        text = _clean(row.get(key))
        if text:
            return text
    return None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _cap(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _strip_html(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        parts = [_strip_html(item) for item in value]
        joined = " ".join(part for part in parts if part)
        return joined or None
    text = re.sub(r"<[^>]+>", " ", str(value))
    text = html.unescape(text)
    text = re.sub(r"\s+([.,;:!?)])", r"\1", text)
    return " ".join(text.split()) or None


def _split_alt(value: str | None) -> list[str]:
    """Split an Avalanche Canada graphic alt string (``North, Northeast, ...``)."""
    if not value:
        return []
    out: list[str] = []
    for part in value.split(","):
        item = part.strip()
        if item and item not in out:
            out.append(item)
    return out


def _coordinate(value: Any, name: str, low: float, high: float) -> float:
    number = _num(value)
    if number is None:
        raise AvalancheError(
            f"{name} must be a number in [{low}, {high}].", reason="invalid_coordinates"
        )
    result = float(number)
    if not math.isfinite(result) or not (low <= result <= high):
        raise AvalancheError(
            f"{name} must be between {low} and {high}.", reason="invalid_coordinates"
        )
    return result


def _format_coordinate(value: float) -> str:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _decode_json(source: str, body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise AvalancheError(
                f"{source}: unreadable gzip response.", reason="bad_upstream_response"
            ) from exc
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise AvalancheError(
            f"{source}: response was not valid JSON.", reason="bad_upstream_response"
        ) from exc


def normalize_region(item: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize one ``/metadata`` entry into the plugin's region shape."""
    product = item.get("product") if isinstance(item.get("product"), Mapping) else {}
    area = item.get("area") if isinstance(item.get("area"), Mapping) else {}
    owner = item.get("owner") if isinstance(item.get("owner"), Mapping) else {}
    highest = (
        item.get("highestDanger")
        if isinstance(item.get("highestDanger"), Mapping)
        else {}
    )
    centroid = item.get("centroid") if isinstance(item.get("centroid"), Mapping) else {}
    bbox = area.get("bbox")
    ratings: dict[str, Any] | None = None
    icons = item.get("icons")
    if isinstance(icons, list):
        for icon in icons:
            if not isinstance(icon, Mapping):
                continue
            raw = icon.get("ratings")
            if isinstance(raw, Mapping):
                ratings = {
                    "alpine": _clean(raw.get("alp")),
                    "treeline": _clean(raw.get("tln")),
                    "below_treeline": _clean(raw.get("btl")),
                }
                break
    return {
        "id": _clean(area.get("id")),
        "slug": _clean(product.get("slug") or product.get("id")),
        "name": _clean(area.get("name") or product.get("title")),
        "province": None,
        "agency": _clean(owner.get("display")),
        "owner": _clean(owner.get("value")),
        "url": _clean(item.get("url")),
        "highest_danger": _clean(highest.get("value")),
        "highest_danger_display": _clean(highest.get("display")),
        "ratings": ratings,
        "centroid": (
            {
                "latitude": _num(centroid.get("latitude")),
                "longitude": _num(centroid.get("longitude")),
            }
            if centroid
            else None
        ),
        "bbox": bbox if isinstance(bbox, list) and len(bbox) == 4 else None,
        "source": "Avalanche Canada",
    }


def normalize_problem(problem: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize one avalanche problem entry (type + graphic factors + comment)."""
    ptype = problem.get("type") if isinstance(problem.get("type"), Mapping) else {}
    factors = problem.get("factors")
    factor_list = factors if isinstance(factors, list) else []

    def factor_alt(kind: str) -> str | None:
        for factor in factor_list:
            if not isinstance(factor, Mapping):
                continue
            ftype = factor.get("type") if isinstance(factor.get("type"), Mapping) else {}
            if _clean(ftype.get("value")) == kind:
                graphic = (
                    factor.get("graphic")
                    if isinstance(factor.get("graphic"), Mapping)
                    else {}
                )
                return _clean(graphic.get("alt"))
        return None

    return {
        "type": _clean(ptype.get("display")) or _clean(ptype.get("value")),
        "type_value": _clean(ptype.get("value")),
        "likelihood": factor_alt("likelihood"),
        "size": factor_alt("size"),
        "aspects": _split_alt(factor_alt("aspect")),
        "elevation": _split_alt(factor_alt("elevation")),
        "description": _cap(_strip_html(problem.get("comment")), MAX_PROBLEM_CHARS),
    }


def normalize_forecast(
    product: Mapping[str, Any], *, region: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Normalize one Avalanche Canada product payload into the stable forecast shape."""
    report = product.get("report") if isinstance(product.get("report"), Mapping) else {}
    area = product.get("area") if isinstance(product.get("area"), Mapping) else {}
    owner = product.get("owner") if isinstance(product.get("owner"), Mapping) else {}

    danger_days: list[dict[str, Any]] = []
    raw_days = report.get("dangerRatings")
    for day in raw_days if isinstance(raw_days, list) else []:
        if not isinstance(day, Mapping):
            continue
        ratings = day.get("ratings") if isinstance(day.get("ratings"), Mapping) else {}

        def rating(key: str) -> str | None:
            entry = ratings.get(key)
            if not isinstance(entry, Mapping):
                return None
            value = entry.get("rating")
            if not isinstance(value, Mapping):
                return None
            return _clean(value.get("value"))

        date = day.get("date") if isinstance(day.get("date"), Mapping) else {}
        danger_days.append(
            {
                "date": _clean(date.get("value")),
                "day": _clean(date.get("display")),
                "alpine": rating("alp"),
                "treeline": rating("tln"),
                "below_treeline": rating("btl"),
            }
        )
    today = danger_days[0] if danger_days else {}
    danger = {
        "alpine": today.get("alpine"),
        "treeline": today.get("treeline"),
        "below_treeline": today.get("below_treeline"),
    }

    problems: list[dict[str, Any]] = []
    raw_problems = report.get("problems")
    for problem in raw_problems if isinstance(raw_problems, list) else []:
        if isinstance(problem, Mapping):
            problems.append(normalize_problem(problem))

    confidence = (
        report.get("confidence")
        if isinstance(report.get("confidence"), Mapping)
        else {}
    )
    c_rating = (
        confidence.get("rating")
        if isinstance(confidence.get("rating"), Mapping)
        else {}
    )
    statements_raw = confidence.get("statements")
    statements = [
        text for text in (_clean(item) for item in statements_raw or []) if text
    ] if isinstance(statements_raw, list) else []

    summaries: list[dict[str, Any]] = []
    raw_summaries = report.get("summaries")
    for summary in raw_summaries if isinstance(raw_summaries, list) else []:
        if not isinstance(summary, Mapping):
            continue
        stype = summary.get("type") if isinstance(summary.get("type"), Mapping) else {}
        content = _cap(_strip_html(summary.get("content")), MAX_SUMMARY_CHARS)
        if content:
            summaries.append(
                {
                    "type": _clean(stype.get("value")),
                    "title": _clean(stype.get("display")),
                    "content": content,
                }
            )

    terrain_advice: list[str] = []
    raw_terrain = report.get("terrainAndTravelAdvice")
    terrain_items = raw_terrain if isinstance(raw_terrain, list) else [raw_terrain]
    for item in terrain_items:
        text = _cap(_strip_html(item), MAX_TERRAIN_CHARS)
        if text:
            terrain_advice.append(text)

    region = region or {}
    name = _clean(region.get("name")) or _clean(area.get("name"))
    if not name or re.fullmatch(r"[0-9a-fA-F_-]{32,}", name):
        name = _clean(report.get("title")) or name
    url = _clean(product.get("url")) or _clean(region.get("url"))

    return {
        "ok": True,
        "region": {
            "id": _clean(region.get("id")) or _clean(area.get("id")),
            "slug": _clean(region.get("slug")) or _clean(product.get("slug")),
            "name": name,
            "agency": _clean(region.get("agency")) or _clean(owner.get("display")),
            "url": _clean(region.get("url")) or url,
        },
        "issued": _clean(report.get("dateIssued")),
        "valid_until": _clean(report.get("validUntil")),
        "timezone": _clean(report.get("timezone")),
        "forecaster": _clean(report.get("forecaster")),
        "danger": danger,
        "danger_days": danger_days,
        "problems": problems,
        "confidence": {
            "rating": _clean(c_rating.get("value")),
            "display": _clean(c_rating.get("display")),
            "statements": statements,
        },
        "highlights": _cap(_strip_html(report.get("highlights")), MAX_HIGHLIGHTS_CHARS),
        "summaries": summaries,
        "terrain_advice": terrain_advice,
        "url": url,
        "source": "Avalanche Canada",
        "attribution": AVALANCHE_ATTRIBUTION,
        "safety": SAFETY_DISCLAIMER,
    }


class AvalancheStore:
    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._settings.get(key))
        if raw is None or not float(raw).is_integer():
            return default
        return max(low, min(high, int(raw)))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    # -- HTTP -----------------------------------------------------------------

    def _fetch(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        data: bytes | None = None,
        max_bytes: int = MAX_JSON_BYTES,
        source: str = "request",
    ) -> HttpResult:
        merged: dict[str, str] = {"User-Agent": USER_AGENT}
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items() if v is not None})
        if self._fetcher is not None:
            try:
                result = self._fetcher(method, url, dict(merged), data)
            except AvalancheError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise AvalancheError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
            status = int(getattr(result, "status", 200) or 0)
            body = bytes(getattr(result, "body", b"") or b"")
            resp_headers = {
                str(k).lower(): str(v)
                for k, v in dict(getattr(result, "headers", {}) or {}).items()
            }
            if status >= 400:
                raise _http_error(source, status)
            if len(body) > max_bytes:
                raise AvalancheError(f"{source}: response too large", reason="too_large")
            return HttpResult(status=status, headers=resp_headers, body=body)

        request = urllib.request.Request(url, data=data, headers=merged, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise AvalancheError(
                        f"{source}: response too large", reason="too_large"
                    )
                status = int(getattr(response, "status", 200) or 200)
                resp_headers = {
                    str(k).lower(): str(v)
                    for k, v in dict(getattr(response, "headers", {}) or {}).items()
                }
                return HttpResult(status=status, headers=resp_headers, body=body)
        except AvalancheError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            try:
                exc.close()
            except Exception:  # noqa: BLE001 - best effort close
                pass
            raise _http_error(source, code) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise AvalancheError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc

    def _get_json(self, source: str, url: str) -> Any:
        result = self._fetch(
            "GET",
            url,
            headers={"Accept": "application/json"},
            max_bytes=MAX_JSON_BYTES,
            source=source,
        )
        return _decode_json(source, result.body)

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "avalanche-watch",
            "version": VERSION,
            "keyless": True,
            "coverage": (
                "Canada — Avalanche Canada forecast regions (including Parks Canada, "
                "Kananaskis and Avalanche Québec areas). Mountain weather via "
                "Open-Meteo is global."
            ),
            "sources": {
                "avalanche_canada": {
                    "name": "Avalanche Canada Products API",
                    "base_url": AVALANCHE_API,
                    "endpoints": {
                        "areas": f"{AVALANCHE_API}/areas",
                        "metadata": f"{AVALANCHE_API}/metadata",
                        "products": f"{AVALANCHE_API}/products",
                        "product": f"{AVALANCHE_API}/products/{{slug}}",
                        "point": f"{AVALANCHE_API}/products/point?lat={{lat}}&long={{lon}}",
                    },
                    "auth": "none (public endpoints answered without a key on 2027-01-02)",
                    "docs": AVALANCHE_DOCS,
                    "developer_page": AVALANCHE_DEV,
                    "terms": AVALANCHE_TERMS,
                    "credit": (
                        "Credit Avalanche Canada and the issuing agency (e.g. Parks "
                        "Canada, Avalanche Québec, Kananaskis) and link avalanche.ca."
                    ),
                    "verified": (
                        "2027-01-02: /areas (25 features, ~173 KB), /metadata (25 "
                        "regions, ~38 KB), /products (25 forecasts, ~205 KB) and "
                        "/products/{slug} (~7 KB) answered HTTP 200 without a key; "
                        "docs.avalanche.ca did not resolve from the Eva host."
                    ),
                },
                "open_meteo": {
                    "name": "Open-Meteo Forecast API",
                    "endpoint": OPEN_METEO_URL,
                    "params": [
                        "latitude",
                        "longitude",
                        f"daily={','.join(DAILY_VARIABLES)}",
                        f"hourly={','.join(HOURLY_VARIABLES)}",
                        "timezone=auto",
                        f"forecast_days={WEATHER_DAYS}",
                    ],
                    "auth": "none",
                    "attribution": OPEN_METEO_ATTRIBUTION,
                    "docs": OPEN_METEO_DOCS,
                },
            },
            "timeout_seconds": self._timeout(),
            "limits": {
                "query_chars_max": MAX_QUERY_CHARS,
                "choices_max": MAX_CHOICES,
                "weather_forecast_days": WEATHER_DAYS,
                "highlights_chars_max": MAX_HIGHLIGHTS_CHARS,
                "summary_chars_max": MAX_SUMMARY_CHARS,
                "problem_chars_max": MAX_PROBLEM_CHARS,
                "json_bytes_max": MAX_JSON_BYTES,
            },
            "safety": SAFETY_DISCLAIMER,
            "disclaimers": [
                "Avalanche forecasts are guidance only; conditions change quickly — check the current official forecast at avalanche.ca.",
                "Carry a transceiver, probe and shovel; travel with trained partners; get avalanche training.",
                "This plugin is not a substitute for training, local observation or professional advice.",
                "Weather data is mountain context only — not an avalanche forecast.",
            ],
            "caveats": [
                "The Avalanche Canada API does not expose a province field; regions report `agency` (owner) and `name` instead, and `province` is always null.",
                "Region names in /metadata are hyphen-joined subregion names (e.g. 'Banff-East Side 93N-...'); match by slug or id for exact selection.",
                "Product payloads carry UUIDs in area.name; display names are resolved from /metadata.",
                "Forecasts expire (see valid_until); an out-of-season region may have no current product.",
                "Avalanche Canada's developer page mentions API keys/terms; the public forecast endpoints above answered keyless on 2027-01-02 — review the data-sharing policy and credit the issuing agency before heavy use.",
            ],
            "notes": [
                "Endpoints verified live on 2027-01-02: api.avalanche.ca/forecasts/en/areas, /metadata, /products and /products/{slug} all answered HTTP 200 without a key; /products/point?lat=&long= answered HTTP 200.",
                "docs.avalanche.ca did not resolve from the Eva host on 2027-01-02 (DNS); endpoint shapes were verified against the live API itself.",
                "Open-Meteo data is CC BY 4.0 — attribute 'Weather data by Open-Meteo.com'.",
                "No telemetry, subprocesses, extra dependencies or local files; requests go only to api.avalanche.ca and api.open-meteo.com over HTTPS.",
            ],
        }

    # -- regions --------------------------------------------------------------

    def _metadata(self) -> list[dict[str, Any]]:
        payload = self._get_json("Avalanche Canada", f"{AVALANCHE_API}/metadata")
        if not isinstance(payload, list):
            raise AvalancheError(
                "Avalanche Canada: unexpected metadata response format",
                reason="bad_upstream_response",
            )
        regions: list[dict[str, Any]] = []
        for item in payload:
            if isinstance(item, Mapping):
                region = normalize_region(item)
                if region["name"] or region["slug"]:
                    regions.append(region)
        if not regions:
            raise AvalancheError(
                "Avalanche Canada returned no forecast regions.",
                reason="bad_upstream_response",
            )
        return sorted(regions, key=lambda r: (r.get("name") or "").casefold())

    def regions(self, query: Any = None) -> dict[str, Any]:
        text = _clean(query)
        if text and len(text) > MAX_QUERY_CHARS:
            raise AvalancheError(
                f"Region query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        regions = self._metadata()
        if text:
            needle = text.casefold()
            regions = [
                region
                for region in regions
                if needle in (region.get("name") or "").casefold()
                or needle in (region.get("agency") or "").casefold()
                or needle in (region.get("owner") or "").casefold()
                or needle == (region.get("slug") or "").casefold()
                or needle == (region.get("id") or "").casefold()
            ]
            if not regions:
                raise AvalancheError(
                    f"No forecast region matched {text!r}.", reason="not_found"
                )
        return {
            "ok": True,
            "query": text,
            "count": len(regions),
            "regions": regions,
            "source": "Avalanche Canada",
            "url": AVALANCHE_API,
            "attribution": AVALANCHE_ATTRIBUTION,
            "note": (
                "The Avalanche Canada API does not publish a province field; use "
                "`agency` and `name` for regional context."
            ),
            "safety": SAFETY_DISCLAIMER,
        }

    # -- forecast -------------------------------------------------------------

    @staticmethod
    def _resolve_region(
        text: str, regions: list[dict[str, Any]]
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        needle = text.casefold()
        for region in regions:
            keys = {
                (region.get("id") or "").casefold(),
                (region.get("slug") or "").casefold(),
                (region.get("name") or "").casefold(),
            }
            if needle in keys:
                return region, []
        name_matches = [
            region
            for region in regions
            if needle in (region.get("name") or "").casefold()
        ]
        if name_matches:
            return (name_matches[0], []) if len(name_matches) == 1 else (None, name_matches)
        agency_matches = [
            region
            for region in regions
            if needle in (region.get("agency") or "").casefold()
            or needle in (region.get("owner") or "").casefold()
        ]
        if agency_matches:
            return (
                (agency_matches[0], [])
                if len(agency_matches) == 1
                else (None, agency_matches)
            )
        return None, []

    def forecast(self, region: Any) -> dict[str, Any]:
        text = _clean(region)
        if not text:
            raise AvalancheError(
                "Provide an Avalanche Canada region name, id or slug.",
                reason="invalid_region",
            )
        if len(text) > MAX_QUERY_CHARS:
            raise AvalancheError(
                f"Region query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_region",
            )
        regions = self._metadata()
        match, choices = self._resolve_region(text, regions)
        if match is None:
            if choices:
                return {
                    "ok": True,
                    "query": text,
                    "ambiguous": True,
                    "count": len(choices),
                    "choices": [
                        {
                            "id": item.get("id"),
                            "slug": item.get("slug"),
                            "name": item.get("name"),
                            "agency": item.get("agency"),
                            "url": item.get("url"),
                        }
                        for item in choices[:MAX_CHOICES]
                    ],
                    "note": (
                        f"{len(choices)} forecast regions match {text!r}. Pass an exact "
                        "name, id or slug (use avalanche_regions to list them)."
                    ),
                    "safety": SAFETY_DISCLAIMER,
                }
            raise AvalancheError(
                f"No forecast region matched {text!r}. Use avalanche_regions to list "
                "Avalanche Canada forecast regions.",
                reason="not_found",
            )
        slug = match.get("slug")
        if not slug:
            raise AvalancheError(
                f"Forecast region {match.get('name')!r} has no product slug.",
                reason="bad_upstream_response",
            )
        url = f"{AVALANCHE_API}/products/{urllib.parse.quote(str(slug), safe='')}"
        try:
            product = self._get_json("Avalanche Canada", url)
        except AvalancheError as exc:
            if exc.reason == "not_found":
                raise AvalancheError(
                    f"Avalanche Canada has no current forecast product for "
                    f"{match.get('name')!r} (it may be out of season or withdrawn).",
                    reason="not_found",
                ) from exc
            raise
        if not isinstance(product, Mapping):
            raise AvalancheError(
                "Avalanche Canada: unexpected forecast response format",
                reason="bad_upstream_response",
            )
        return normalize_forecast(product, region=match)

    # -- weather --------------------------------------------------------------

    def weather(self, lat: Any, lon: Any) -> dict[str, Any]:
        latitude = _coordinate(lat, "lat", -90.0, 90.0)
        longitude = _coordinate(lon, "lon", -180.0, 180.0)
        params = {
            "latitude": _format_coordinate(latitude),
            "longitude": _format_coordinate(longitude),
            "daily": ",".join(DAILY_VARIABLES),
            "hourly": ",".join(HOURLY_VARIABLES),
            "timezone": "auto",
            "forecast_days": WEATHER_DAYS,
        }
        url = f"{OPEN_METEO_URL}?{urllib.parse.urlencode(params)}"
        payload = self._get_json("Open-Meteo", url)
        if not isinstance(payload, Mapping):
            raise AvalancheError(
                "Open-Meteo: unexpected response format", reason="bad_upstream_response"
            )
        daily_raw = payload.get("daily")
        if not isinstance(daily_raw, Mapping):
            raise AvalancheError(
                "Open-Meteo: response did not include daily data",
                reason="bad_upstream_response",
            )
        days = daily_raw.get("time")
        if not isinstance(days, list) or not days:
            raise AvalancheError(
                "Open-Meteo: response did not include daily dates",
                reason="bad_upstream_response",
            )

        def series(key: str) -> list[Any]:
            value = daily_raw.get(key)
            return value if isinstance(value, list) else []

        tmax = series("temperature_2m_max")
        tmin = series("temperature_2m_min")
        snowfall = series("snowfall_sum")
        wind = series("wind_speed_10m_max")

        def at(values: list[Any], index: int) -> Any:
            return values[index] if index < len(values) else None

        daily: list[dict[str, Any]] = []
        for index, day in enumerate(days):
            daily.append(
                {
                    "date": _clean(day),
                    "tmax_c": _num(at(tmax, index)),
                    "tmin_c": _num(at(tmin, index)),
                    "snowfall_cm": _num(at(snowfall, index)),
                    "wind_max_kmh": _num(at(wind, index)),
                    "freezing_level_max_m": None,
                }
            )

        hourly = payload.get("hourly")
        freezing_by_day: dict[str, float | int] = {}
        if isinstance(hourly, Mapping):
            times = hourly.get("time")
            heights = hourly.get("freezing_level_height")
            if isinstance(times, list) and isinstance(heights, list):
                for stamp, height in zip(times, heights):
                    label = _clean(stamp)
                    value = _num(height)
                    if not label or value is None:
                        continue
                    day_key = label[:10]
                    previous = freezing_by_day.get(day_key)
                    freezing_by_day[day_key] = (
                        value if previous is None else max(previous, value)
                    )
        for item in daily:
            date = item.get("date")
            if date in freezing_by_day:
                item["freezing_level_max_m"] = freezing_by_day[date]

        overall = max(freezing_by_day.values()) if freezing_by_day else None
        return {
            "ok": True,
            "requested": {"latitude": latitude, "longitude": longitude},
            "latitude": _num(payload.get("latitude")),
            "longitude": _num(payload.get("longitude")),
            "elevation_m": _num(payload.get("elevation")),
            "timezone": _clean(payload.get("timezone")),
            "daily": daily,
            "freezing_level_max_m": overall,
            "freezing_level_by_day": freezing_by_day or None,
            "source": "Open-Meteo",
            "url": OPEN_METEO_URL,
            "attribution": OPEN_METEO_ATTRIBUTION,
            "note": (
                "Mountain weather context only — not an avalanche forecast. Pair with "
                "the regional avalanche forecast and carry avalanche safety gear."
            ),
            "safety": SAFETY_DISCLAIMER,
        }


def _http_error(source: str, status: int) -> AvalancheError:
    if status == 404:
        reason = "not_found"
    elif status in (401, 403):
        reason = "auth_failed"
    elif status == 429:
        reason = "rate_limited"
    elif status == 400:
        reason = "bad_request"
    else:
        reason = "http"
    return AvalancheError(f"{source}: HTTP {status}", reason=reason, status=status)
