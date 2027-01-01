"""FRED release-dates helpers: friendly release names, parsing, error mapping.

The only FRED endpoint this plugin uses is ``fred/releases/dates``
(https://fred.stlouisfed.org/docs/api/fred/releases_dates.html), which returns a JSON
envelope ``{realtime_start, realtime_end, order_by, sort_order, count, offset, limit,
release_dates: [{release_id, release_name, release_date}]}``. Future release dates are
only included when ``include_release_dates_with_no_data=true``.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

FRED_KEY_ENV = "EVA_FINANCE_FRED_API_KEY"
RELEASES_DATES_URL = "https://api.stlouisfed.org/fred/releases/dates"
RELEASES_DOC_URL = "https://fred.stlouisfed.org/docs/api/fred/releases_dates.html"
API_KEY_DOC_URL = "https://fred.stlouisfed.org/docs/api/api_key.html"

# Friendly labels for the releases US market watchers ask about most. ``release_id`` is
# FRED's documented id; matching is by id first, then by release-name text.
FRIENDLY_RELEASES: tuple[dict[str, Any], ...] = (
    {
        "label": "CPI",
        "release_id": 10,
        "release_name": "Consumer Price Index",
        "category": "inflation",
        "aliases": ("cpi", "inflation", "consumer price index", "consumer prices"),
    },
    {
        "label": "PPI",
        "release_id": 46,
        "release_name": "Producer Price Index",
        "category": "inflation",
        "aliases": ("ppi", "producer price index", "producer prices"),
    },
    {
        "label": "JOBS",
        "release_id": 50,
        "release_name": "Employment Situation",
        "category": "employment",
        "aliases": (
            "jobs",
            "nfp",
            "payrolls",
            "nonfarm payrolls",
            "employment situation",
            "employment report",
        ),
    },
    {
        "label": "FOMC",
        "release_id": 101,
        "release_name": "FOMC Press Release",
        "category": "rates",
        "aliases": ("fomc", "fed", "fomc statement", "fomc meeting", "fomc press release"),
    },
    {
        "label": "GDP",
        "release_id": 53,
        "release_name": "Gross Domestic Product",
        "category": "growth",
        "aliases": ("gdp", "gross domestic product"),
    },
    {
        "label": "PCE",
        "release_id": 54,
        "release_name": "Personal Income and Outlays",
        "category": "inflation",
        "aliases": (
            "pce",
            "core pce",
            "personal income",
            "personal income and outlays",
            "personal spending",
        ),
    },
    {
        "label": "JOLTS",
        "release_id": 192,
        "release_name": "Job Openings and Labor Turnover Survey",
        "category": "employment",
        "aliases": ("jolts", "job openings", "job openings and labor turnover survey"),
    },
    {
        "label": "RETAIL",
        "release_id": 9,
        "release_name": "Advance Monthly Sales for Retail and Food Services",
        "category": "consumer",
        "aliases": ("retail", "retail sales", "advance retail sales", "retail trade"),
    },
    {
        "label": "CLAIMS",
        "release_id": 180,
        "release_name": "Unemployment Insurance Weekly Claims Report",
        "category": "employment",
        "aliases": (
            "claims",
            "jobless claims",
            "initial claims",
            "weekly claims",
            "unemployment claims",
        ),
    },
    {
        "label": "TRADE",
        "release_id": 51,
        "release_name": "U.S. International Trade in Goods and Services",
        "category": "trade",
        "aliases": ("trade", "trade balance", "international trade"),
    },
    {
        "label": "IMPORT_EXPORT_PRICES",
        "release_id": 188,
        "release_name": "U.S. Import and Export Price Indexes",
        "category": "inflation",
        "aliases": (
            "import export prices",
            "import prices",
            "export prices",
            "import/export prices",
        ),
    },
)

_BY_ID = {entry["release_id"]: entry for entry in FRIENDLY_RELEASES}
_ALIASES: dict[str, dict[str, Any]] = {}
for _entry in FRIENDLY_RELEASES:
    _ALIASES[_entry["label"].lower()] = _entry
    _ALIASES[_entry["release_name"].lower()] = _entry
    for _alias in _entry["aliases"]:
        _ALIASES[_alias.lower()] = _entry


class FredError(RuntimeError):
    """A FRED request that did not produce usable release dates."""

    def __init__(self, message: str, *, reason: str = "unavailable") -> None:
        super().__init__(message)
        self.reason = reason


def scrub_secret(text: str, secret: str = "") -> str:
    """Remove the API key and any ``api_key=`` value from text safe to show."""

    out = str(text or "")
    secret = str(secret or "")
    if secret:
        out = out.replace(secret, "[REDACTED]")
    out = re.sub(r"(api_key=)[^&\s\"']+", r"\1[REDACTED]", out)
    return out


def normalize(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).lower()


def classify_release(release_id: Any, release_name: Any) -> dict[str, str | None]:
    """Return ``{label, category}`` for a FRED release (label None when unrecognised)."""

    try:
        numeric_id = int(release_id)
    except (TypeError, ValueError):
        numeric_id = None
    if numeric_id is not None and numeric_id in _BY_ID:
        entry = _BY_ID[numeric_id]
        return {"label": entry["label"], "category": entry["category"]}
    name = normalize(release_name)
    if name:
        entry = _ALIASES.get(name)
        if entry is not None:
            return {"label": entry["label"], "category": entry["category"]}
        for candidate in FRIENDLY_RELEASES:
            canonical = candidate["release_name"].lower()
            if canonical in name or name in canonical:
                return {"label": candidate["label"], "category": candidate["category"]}
    return {"label": None, "category": "other"}


def resolve_alias(query: Any) -> str | None:
    """Return the friendly label an alias refers to (``cpi`` -> ``CPI``), else None."""

    text = normalize(query)
    if not text:
        return None
    entry = _ALIASES.get(text)
    if entry is not None:
        return str(entry["label"])
    for candidate in FRIENDLY_RELEASES:
        if text == str(candidate["release_id"]):
            return str(candidate["label"])
    return None


def matches_filter(row: dict[str, Any], query: Any) -> bool:
    """Whether a normalised release row matches a friendly alias, id or name substring."""

    text = normalize(query)
    if not text:
        return True
    label = resolve_alias(text)
    if label is not None:
        if row.get("label") == label:
            return True
        # A label like FOMC maps to one canonical name; keep name fallthrough too.
    if text.isdigit() and str(row.get("release_id")) == text:
        return True
    release_name = normalize(row.get("release_name"))
    if text in release_name:
        return True
    return bool(row.get("label") and text == str(row["label"]).lower())


def _validate_date(value: Any) -> str:
    text = str(value or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise FredError(f"FRED returned an invalid release_date: {text!r}", reason="parse")
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise FredError(f"FRED returned an invalid release_date: {text!r}", reason="parse") from exc
    return text


def parse_release_dates(payload: Any) -> list[dict[str, Any]]:
    """Normalise a ``fred/releases/dates`` JSON payload into release rows."""

    if not isinstance(payload, dict):
        raise FredError("FRED returned a response that was not a JSON object", reason="parse")
    if "error_code" in payload or "error_message" in payload:
        raise FredError(
            f"FRED error: {payload.get('error_message') or payload.get('error_code')}",
            reason="bad_request",
        )
    items = payload.get("release_dates")
    if not isinstance(items, list):
        raise FredError(
            "FRED response did not contain a release_dates list", reason="parse"
        )
    rows: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        release_date = _validate_date(item.get("release_date"))
        release_id_raw = item.get("release_id")
        try:
            release_id = int(release_id_raw)
        except (TypeError, ValueError):
            release_id = None
        release_name = re.sub(
            r"\s+", " ", str(item.get("release_name") or "").strip()
        )
        if not release_name or release_id is None:
            continue
        classified = classify_release(release_id, release_name)
        rows.append(
            {
                "date": release_date,
                "release_id": release_id,
                "release_name": release_name,
                "label": classified["label"],
                "category": classified["category"],
            }
        )
    return rows


def error_from_response(status: int, text: str, secret: str = "") -> FredError:
    """Map a non-200 FRED response to a :class:`FredError` with the key scrubbed."""

    message = ""
    reason = "unavailable"
    try:
        payload = json.loads(text or "")
    except (ValueError, TypeError):
        payload = None
    if isinstance(payload, dict):
        message = str(payload.get("error_message") or "").strip()
        code = payload.get("error_code")
        if code is not None:
            try:
                status = int(code)
            except (TypeError, ValueError):
                pass
    lowered = message.lower()
    if "api_key" in lowered or "api key" in lowered:
        reason = "invalid_api_key"
        message = (
            "FRED rejected the API key (EVA_FINANCE_FRED_API_KEY). Check that it is a "
            "32-character lowercase key from https://fred.stlouisfed.org/docs/api/api_key.html"
        )
    elif status == 429:
        reason = "rate_limited"
        message = message or "FRED rate limit reached (HTTP 429); try again later"
    elif status == 400:
        reason = "bad_request"
        message = message or "FRED rejected the request (HTTP 400)"
    elif status in (401, 403):
        reason = "invalid_api_key"
        message = message or "FRED refused the request (HTTP 403); check EVA_FINANCE_FRED_API_KEY"
    elif status >= 500:
        reason = "unavailable"
        message = message or f"FRED is unavailable (HTTP {status})"
    elif not message:
        message = f"FRED returned HTTP {status}"
    return FredError(scrub_secret(message, secret), reason=reason)
