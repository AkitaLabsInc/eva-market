"""Steam store data and Epic free-games promotions for the game-desk plugin.

Sources
-------
- Steam store (keyless, JSON):
  - ``GET https://store.steampowered.com/api/storesearch/?term=&cc=CA&l=en``
  - ``GET https://store.steampowered.com/api/appdetails?appids=620&cc=CA&l=en``
  - ``GET https://store.steampowered.com/api/featuredcategories?cc=CA&l=en``
- Steam Web API (keyless, JSON):
  - ``GET https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/``
  - ``GET https://api.steampowered.com/ISteamUserStats/GetNumberOfCurrentPlayers/v1/``
- Epic Games Store public storefront endpoint (keyless, undocumented):
  - ``GET https://store-site-backend-static-ipv4.ak.epicgames.com/freeGamesPromotions``
    ``?locale=en-US&country=CA&allowCountries=CA``

Verified live 2027-01-02
------------------------
- ``storesearch/?term=portal&cc=CA&l=en`` returned HTTP 200 with
  ``{"total": 10, "items": [...]}``; each item carried ``type`` ("app"),
  ``name``, ``id``, ``price`` ({currency: "CAD", initial: 1249, final: 249}),
  ``tiny_image``, ``metascore`` and ``platforms`` ({windows, mac, linux}).
  An empty ``term=`` also returned HTTP 200 with 10 items.
- ``appdetails?appids=620&cc=CA&l=en`` returned HTTP 200
  ``{"620": {"success": true, "data": {...}}}`` with ``price_overview``
  ``{currency: "CAD", initial: 1249, final: 249, discount_percent: 80}``,
  ``is_free: false``, ``developers``, ``publishers``, ``genres``,
  ``categories``, ``metacritic``, ``release_date`` and ``header_image``.
  ``appids=570`` returned ``is_free: true`` with no ``price_overview``;
  ``appids=999999999`` returned HTTP 200 ``{"999999999": {"success": false}}``.
- ``featuredcategories?cc=CA&l=en`` returned HTTP 200 with keys
  ``coming_soon, genres, new_releases, specials, status, top_sellers,
  trailerslideshow``. ``specials.items`` held 10 entries carrying ``id``,
  ``name``, ``discount_percent``, ``original_price``, ``final_price``
  (integer cents), ``currency`` ("CAD"), ``discount_expiration`` (Unix
  seconds) and ``header_image``.
- ``ISteamNews/GetNewsForApp/v2/?appid=620&count=5&maxlength=300&format=json``
  returned HTTP 200 with ``{"appnews": {"appid": 620, "count": 803,
  "newsitems": [...]}}``; items carried ``title``, ``url``, ``contents``,
  ``date`` (Unix seconds) and ``feedlabel``. An unknown appid returned ``{}``.
- ``ISteamUserStats/GetNumberOfCurrentPlayers/v1/?appid=620&format=json``
  returned HTTP 200 ``{"response": {"player_count": 4028, "result": 1}}``;
  an unknown appid returned ``{"response": {"result": 42}}``.
- ``freeGamesPromotions?locale=en-US&country=CA&allowCountries=CA`` returned
  HTTP 200 with ``{"data": {"Catalog": {"searchStore": {"elements": [...]}}}}``.
  On 2027-01-02 one element (PAYDAY 3) carried ``promotions.promotionalOffers``
  with a 2026-12-31..2027-01-07 window and ``discountSetting.discountPercentage``
  0, ``price.totalPrice`` {currencyCode: "CAD", originalPrice: 0,
  discountPrice: 0}, ``productSlug: "payday-3"`` and ``urlSlug``. This is an
  unofficial/undocumented public storefront endpoint: it can return 403 or
  change shape without notice, so game_freebies degrades gracefully when it
  is unavailable.

Transport
---------
Production uses only the Python standard library (``urllib`` over fixed HTTPS
URLs, ``urlencode``, timeouts, a descriptive User-Agent). The store accepts
an injected ``fetcher(url, headers)`` returning decoded JSON so offline tests
never touch the network. An optional Steam Web API key setting exists for
future keyed endpoints but no tool here requires or sends it; any key value
is redacted from error messages and never echoed. No files, cache, telemetry,
subprocesses or extra dependencies.
"""
from __future__ import annotations

import html
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

PLUGIN_NAME = "game-desk"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "game-desk"
USER_AGENT = "EvaGameDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"

STEAM_STORE_BASE = "https://store.steampowered.com"
STEAM_STORE_API = f"{STEAM_STORE_BASE}/api"
STEAM_API_BASE = "https://api.steampowered.com"
EPIC_FREEBIES_URL = (
    "https://store-site-backend-static-ipv4.ak.epicgames.com/freeGamesPromotions"
)
EPIC_STORE_BASE = "https://store.epicgames.com"
STEAM_KEY_SETTING = "steam_api_key"
STEAM_KEY_ENV = "STEAM_API_KEY"
STEAM_KEY_SIGNUP_URL = "https://steamcommunity.com/dev/apikey"
STEAM_STORE_TERMS_URL = "https://store.steampowered.com/legal/"
STEAM_API_TERMS_URL = "https://steamcommunity.com/dev/apiterms"
EPIC_TERMS_URL = "https://www.epicgames.com/site/en-US/tos"

MAX_BODY_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 120
DEFAULT_REGION = "CA"
REGION_CURRENCY: dict[str, str] = {"CA": "CAD", "US": "USD"}
MAX_QUERY_LENGTH = 100
MAX_APPID = 2_147_483_647
DEFAULT_NEWS_LIMIT = 5
MAX_NEWS_LIMIT = 10
NEWS_MAXLENGTH = 300
SHORT_TEXT_CHARS = 240
MAX_EPIC_SLUG_LENGTH = 150

DEFAULTS: dict[str, Any] = {
    "steam_api_key": "",
    "region": DEFAULT_REGION,
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
}

STEAM_PRICE_NOTE = (
    "Steam prices come from the regional store API, may lag the store page and can "
    "change; the final checkout price is authoritative. Integer cents are converted "
    "to the regional currency."
)
STEAM_PRICE_NULL_NOTE = (
    "Some results have no listed price for this region (free-to-play, unpriced, "
    "region-restricted or unavailable titles); check the Steam page before assuming "
    "a price."
)
EPIC_NOTE = (
    "Epic free games come from an unofficial, undocumented public storefront "
    "endpoint, not an official API: it can change, rate-limit or break without "
    "notice, and regional availability varies. Confirm the offer on the Epic "
    "Games Store before claiming it."
)
STEAM_ATTRIBUTION = (
    "Game data and prices from the Steam store and Steam Web API "
    "(https://store.steampowered.com/). Not affiliated with or endorsed by Valve."
)
EPIC_ATTRIBUTION = (
    "Epic free-game offers from the Epic Games Store "
    "(https://store.epicgames.com/). Not affiliated with or endorsed by Epic Games."
)

_STEAM_KEY_QUERY_RE = re.compile(r"([?&]key=)[^&\s'\"<>]+", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,150}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

Fetcher = Callable[[str, dict[str, str]], Any]


class GameDeskError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact(text: Any, *keys: str) -> str:
    """Strip Steam API key values and key= query parameters from visible text."""
    out = str(text)
    for key in keys:
        if not key:
            continue
        out = out.replace(key, "[redacted]")
        encoded = urllib.parse.quote(key, safe="")
        if encoded and encoded != key:
            out = out.replace(encoded, "[redacted]")
    return _STEAM_KEY_QUERY_RE.sub(r"\1[redacted]", out)


# -- small value helpers ------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _int(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _float(value: Any) -> float | None:
    number = _num(value)
    if number is None:
        return None
    return float(number)


def _url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    lowered = text.lower()
    if not (lowered.startswith("http://") or lowered.startswith("https://")):
        return None
    if any(ord(ch) < 32 for ch in text):
        return None
    return text


def _dollars(cents: Any) -> float | None:
    value = _int(cents)
    if value is None or value < 0:
        return None
    return round(value / 100.0, 2)


def _iso_from_unix(value: Any) -> str | None:
    seconds = _int(value)
    if seconds is None or seconds < 0:
        return None
    try:
        return iso_utc(seconds)
    except (OverflowError, OSError, ValueError):
        return None


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _iso_from_text(value: Any) -> str | None:
    parsed = _parse_datetime(value)
    if parsed is None:
        return None
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def _plain_text(value: Any) -> str | None:
    text = _clean(value)
    if text is None:
        return None
    text = html.unescape(text)
    text = _TAG_RE.sub(" ", text)
    return _clean(text)


def _short_text(value: Any, limit: int = SHORT_TEXT_CHARS) -> str | None:
    text = _clean(value)
    if text is None:
        return None
    if len(text) <= limit:
        return text
    cut = text[:limit].rstrip()
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,.;:") + "…"


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _names(raw: Any) -> list[str]:
    names: list[str] = []
    if isinstance(raw, list):
        for entry in raw:
            name = entry.get("description") if isinstance(entry, dict) else entry
            cleaned = _clean(name)
            if cleaned and cleaned not in names:
                names.append(cleaned)
    return names


def _platforms(raw: Any) -> list[str] | None:
    if not isinstance(raw, dict):
        return None
    order = ("windows", "mac", "linux")
    return [name for name in order if raw.get(name) is True]


# -- normalization ------------------------------------------------------------


def normalize_steam_search_item(raw: Any) -> dict[str, Any] | None:
    """Normalize one Steam storesearch item. Returns None when unusable."""
    if not isinstance(raw, dict):
        return None
    appid = _int(raw.get("id"))
    if appid is None or appid < 1 or appid > MAX_APPID:
        return None
    name = _clean(raw.get("name"))
    if name is None:
        return None
    raw_type = _clean(raw.get("type"))
    if raw_type is not None and raw_type.lower() != "app":
        return None
    price_obj = _as_dict(raw.get("price"))
    price = _dollars(price_obj.get("final")) if price_obj else None
    currency = _clean(price_obj.get("currency")) if price_obj else None
    platforms = _platforms(raw.get("platforms"))
    return {
        "appid": appid,
        "name": name,
        "price": price,
        "currency": currency,
        "platforms": platforms,
        "image_url": _url(raw.get("tiny_image")),
    }


def normalize_steam_special(raw: Any) -> dict[str, Any] | None:
    """Normalize one featuredcategories specials item."""
    if not isinstance(raw, dict):
        return None
    appid = _int(raw.get("id"))
    if appid is None or appid < 1 or appid > MAX_APPID:
        return None
    title = _clean(raw.get("name"))
    if title is None:
        return None
    original = _dollars(raw.get("original_price"))
    final = _dollars(raw.get("final_price"))
    discount = _int(raw.get("discount_percent"))
    if discount is not None and (discount < 0 or discount > 100):
        discount = None
    deal = f"{discount}% off" if discount else "featured special"
    return {
        "source": "steam",
        "title": title,
        "deal": deal,
        "original_price": original,
        "final_price": final,
        "discount_percent": discount,
        "ends": _iso_from_unix(raw.get("discount_expiration")),
        "url": f"{STEAM_STORE_BASE}/app/{appid}/",
        "appid": appid,
        "currency": _clean(raw.get("currency")),
    }


def _epic_product_slug(element: dict[str, Any]) -> str | None:
    custom = element.get("customAttributes")
    if isinstance(custom, list):
        for attr in custom:
            if isinstance(attr, dict) and attr.get("key") == "com.epicgames.app.productSlug":
                slug = _clean(attr.get("value"))
                if slug:
                    return slug.strip("/")
    for key in ("productSlug", "urlSlug"):
        slug = _clean(element.get(key))
        if slug:
            return slug.strip("/")
    return None


def epic_store_url(element: dict[str, Any]) -> str:
    slug = _epic_product_slug(element)
    if slug and len(slug) <= MAX_EPIC_SLUG_LENGTH and _SLUG_RE.fullmatch(slug):
        return f"{EPIC_STORE_BASE}/en-US/p/{slug}"
    return f"{EPIC_STORE_BASE}/en-US/free-games"


def _epic_offer_windows(element: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten Epic promotional offer buckets into ``{kind, start, end, discount}``."""
    promos = _as_dict(element.get("promotions"))
    out: list[dict[str, Any]] = []
    for group, kind in (
        ("promotionalOffers", "current"),
        ("upcomingPromotionalOffers", "upcoming"),
    ):
        outer = promos.get(group)
        if not isinstance(outer, list):
            continue
        for bucket in outer:
            if not isinstance(bucket, dict):
                continue
            offers = bucket.get("promotionalOffers")
            if not isinstance(offers, list):
                continue
            for offer in offers:
                if not isinstance(offer, dict):
                    continue
                setting = _as_dict(offer.get("discountSetting"))
                out.append(
                    {
                        "kind": kind,
                        "start": offer.get("startDate"),
                        "end": offer.get("endDate"),
                        "discount": _int(setting.get("discountPercentage")),
                    }
                )
    return out


def _active_free_offer(
    element: dict[str, Any], now: datetime
) -> tuple[dict[str, Any] | None, int]:
    """Return the active 100%-off current offer (if any) and an upcoming-offer count."""
    active: dict[str, Any] | None = None
    upcoming = 0
    for offer in _epic_offer_windows(element):
        if offer["discount"] != 0:
            continue
        if offer["kind"] == "upcoming":
            upcoming += 1
            continue
        start = _parse_datetime(offer["start"])
        end = _parse_datetime(offer["end"])
        if start is not None and now < start:
            continue
        if end is not None and now > end:
            continue
        if active is None:
            active = offer
    return active, upcoming


def normalize_epic_freebie(
    element: Any, now: datetime
) -> tuple[dict[str, Any] | None, int]:
    """Normalize one Epic freeGamesPromotions element for the current time."""
    if not isinstance(element, dict):
        return None, 0
    active, upcoming = _active_free_offer(element, now)
    if active is None:
        return None, upcoming
    title = _clean(element.get("title"))
    if title is None:
        return None, upcoming
    total = _as_dict(_as_dict(element.get("price")).get("totalPrice"))
    original = _dollars(total.get("originalPrice"))
    final = _dollars(total.get("discountPrice"))
    currency = _clean(total.get("currencyCode"))
    discount_percent: int | None = None
    if original is not None and final is not None:
        if final == 0.0:
            discount_percent = 100
        elif original > 0:
            discount_percent = round((original - final) / original * 100)
    return (
        {
            "source": "epic",
            "title": title,
            "deal": "free",
            "original_price": original,
            "final_price": final,
            "discount_percent": discount_percent,
            "ends": _iso_from_text(active["end"]),
            "url": epic_store_url(element),
            "currency": currency,
        },
        upcoming,
    )


# -- store --------------------------------------------------------------------


class GameDeskStore:
    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock
        self._settings = self._read_settings()

    # -- settings ------------------------------------------------------------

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

    def _setting(self, key: str) -> Any:
        return self._settings.get(key, DEFAULTS[key])

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw_value = self._setting(key)
        raw = _num(raw_value)
        if raw is None or isinstance(raw_value, bool) or not float(raw).is_integer():
            value = default
        else:
            value = int(raw)
        return max(low, min(high, value))

    def _timeout_seconds(self) -> float:
        return float(
            self._int_setting(
                "request_timeout_seconds",
                DEFAULT_TIMEOUT_SECONDS,
                MIN_TIMEOUT_SECONDS,
                MAX_TIMEOUT_SECONDS,
            )
        )

    def _default_region(self) -> str:
        raw = self._setting("region")
        if isinstance(raw, str):
            candidate = raw.strip().upper()
            if candidate in REGION_CURRENCY:
                return candidate
        return DEFAULT_REGION

    def _steam_key_info(self) -> tuple[str, str]:
        setting = str(self._setting(STEAM_KEY_SETTING) or "").strip()
        if setting:
            return setting, "settings"
        try:
            env = str(os.environ.get(STEAM_KEY_ENV) or "").strip()
        except Exception:
            env = ""
        if env:
            return env, "env"
        return "", "none"

    # -- HTTP ----------------------------------------------------------------

    def _http_error_message(self, provider: str, code: int) -> str:
        if provider == "epic":
            label = "Epic"
        else:
            label = "Steam"
        if code == 429:
            return f"{label}: HTTP 429 (rate limited; slow down requests)"
        if code in (401, 403):
            return f"{label}: HTTP {code} (blocked or unavailable)"
        if code == 404:
            return f"{label}: HTTP 404 (not found)"
        if code == 400:
            return f"{label}: HTTP 400 (request rejected; check the parameters)"
        if code >= 500:
            return f"{label}: HTTP {code} (upstream server error)"
        return f"{label}: HTTP {code}"

    def _fetch_json(
        self,
        source: str,
        url: str,
        *,
        provider: str,
        keys: tuple[str, ...] = (),
    ) -> Any:
        if provider == "steam_store":
            allowed = url.startswith(f"{STEAM_STORE_API}/")
        elif provider == "steam_api":
            allowed = url.startswith(f"{STEAM_API_BASE}/")
        else:
            allowed = url.startswith(f"{EPIC_FREEBIES_URL}?")
        if not allowed:
            raise GameDeskError(
                f"{source}: refusing request to an unexpected URL",
                reason="invalid_arguments",
            )
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, headers)
            except GameDeskError as exc:
                raise GameDeskError(
                    redact(str(exc), *keys), reason=exc.reason, status=exc.status
                ) from exc
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise GameDeskError(
                    redact(f"{source}: request failed ({type(exc).__name__})", *keys),
                    reason="network",
                ) from exc

        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(
                request, timeout=self._timeout_seconds()
            ) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except GameDeskError:
            raise
        except urllib.error.HTTPError as exc:
            # Never include the request URL or upstream body: a key may be a query param.
            raise GameDeskError(
                redact(self._http_error_message(provider, int(exc.code)), *keys),
                reason="http",
                status=int(exc.code),
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise GameDeskError(
                redact(f"{source}: network error ({type(exc).__name__})", *keys),
                reason="network",
            ) from exc
        if len(body) > MAX_BODY_BYTES:
            raise GameDeskError(
                redact(f"{source}: response too large", *keys), reason="too_large"
            )
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise GameDeskError(
                redact(f"{source}: response was not valid JSON", *keys),
                reason="bad_upstream_response",
            ) from exc

    # -- validation ----------------------------------------------------------

    def _text(
        self, value: Any, name: str, *, max_length: int, required: bool = False
    ) -> str | None:
        if value is None:
            if required:
                raise GameDeskError(f"{name} is required", reason="invalid_arguments")
            return None
        if not isinstance(value, str):
            raise GameDeskError(f"{name} must be text", reason="invalid_arguments")
        if _CONTROL_RE.search(value):
            raise GameDeskError(
                f"{name} must not contain control characters",
                reason="invalid_arguments",
            )
        text = " ".join(value.split())
        if not text:
            if required:
                raise GameDeskError(f"{name} is required", reason="invalid_arguments")
            return None
        if len(text) > max_length:
            raise GameDeskError(
                f"{name} must be {max_length} characters or fewer",
                reason="invalid_arguments",
            )
        return text

    def _region(self, value: Any) -> str:
        if value is None:
            return self._default_region()
        if not isinstance(value, str):
            raise GameDeskError(
                "cc must be one of: CA, US", reason="invalid_arguments"
            )
        text = value.strip().upper()
        if not text:
            return self._default_region()
        if text not in REGION_CURRENCY:
            raise GameDeskError(
                "cc must be one of: CA, US", reason="invalid_arguments"
            )
        return text

    def _appid(self, value: Any) -> int:
        if isinstance(value, bool) or value is None:
            raise GameDeskError(
                "appid must be a positive integer Steam app id",
                reason="invalid_arguments",
            )
        raw = value.strip() if isinstance(value, str) else value
        try:
            number = int(raw)
        except (TypeError, ValueError):
            raise GameDeskError(
                "appid must be a positive integer Steam app id",
                reason="invalid_arguments",
            ) from None
        if isinstance(raw, float) and not raw.is_integer():
            raise GameDeskError(
                "appid must be a positive integer Steam app id",
                reason="invalid_arguments",
            )
        if number < 1 or number > MAX_APPID:
            raise GameDeskError(
                "appid must be a positive integer Steam app id",
                reason="invalid_arguments",
            )
        return number

    def _news_limit(self, value: Any) -> int:
        if value is None:
            return DEFAULT_NEWS_LIMIT
        if isinstance(value, bool):
            raise GameDeskError(
                f"limit must be between 1 and {MAX_NEWS_LIMIT}",
                reason="invalid_arguments",
            )
        raw = value.strip() if isinstance(value, str) else value
        try:
            number = int(raw)
        except (TypeError, ValueError):
            raise GameDeskError(
                f"limit must be between 1 and {MAX_NEWS_LIMIT}",
                reason="invalid_arguments",
            ) from None
        if isinstance(raw, float) and not raw.is_integer():
            raise GameDeskError(
                f"limit must be between 1 and {MAX_NEWS_LIMIT}",
                reason="invalid_arguments",
            )
        if number < 1 or number > MAX_NEWS_LIMIT:
            raise GameDeskError(
                f"limit must be between 1 and {MAX_NEWS_LIMIT}",
                reason="invalid_arguments",
            )
        return number

    # -- public operations ---------------------------------------------------

    def search(self, *, query: Any = None, cc: Any = None) -> dict[str, Any]:
        query_text = self._text(
            query, "query", max_length=MAX_QUERY_LENGTH, required=True
        )
        region = self._region(cc)
        currency = REGION_CURRENCY[region]
        url = f"{STEAM_STORE_API}/storesearch/?{urllib.parse.urlencode({'term': query_text, 'cc': region, 'l': 'en'})}"
        payload = self._fetch_json(
            "Steam search", url, provider="steam_store", keys=self._keys()
        )
        if not isinstance(payload, dict):
            raise GameDeskError(
                "Steam search: unexpected response format (expected a JSON object)",
                reason="bad_upstream_response",
            )
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            raise GameDeskError(
                "Steam search: unexpected response format (missing items list)",
                reason="bad_upstream_response",
            )
        results: list[dict[str, Any]] = []
        skipped = 0
        for raw in raw_items:
            item = normalize_steam_search_item(raw)
            if item is None:
                skipped += 1
                continue
            results.append(item)
        unpriced = sum(1 for item in results if item.get("price") is None)
        total = _int(payload.get("total"))
        if total is not None and total < 0:
            total = None
        notes = [STEAM_PRICE_NOTE]
        if unpriced:
            notes.append(STEAM_PRICE_NULL_NOTE)
        return {
            "ok": True,
            "source": "steam",
            "query": {"query": query_text, "cc": region, "currency": currency},
            "region": region,
            "currency": currency,
            "count": len(results),
            "returned_by_api": len(raw_items),
            "total": total,
            "skipped": skipped,
            "unpriced": unpriced,
            "results": results,
            "fetched_at": iso_utc(self._clock()),
            "attribution": STEAM_ATTRIBUTION,
            "note": " ".join(notes),
            "notes": notes,
        }

    def detail(self, *, appid: Any = None) -> dict[str, Any]:
        ident = self._appid(appid)
        region = self._default_region()
        currency = REGION_CURRENCY[region]
        url = (
            f"{STEAM_STORE_API}/appdetails?"
            f"{urllib.parse.urlencode({'appids': ident, 'cc': region, 'l': 'en'})}"
        )
        payload = self._fetch_json(
            "Steam detail", url, provider="steam_store", keys=self._keys()
        )
        if not isinstance(payload, dict):
            raise GameDeskError(
                "Steam detail: unexpected response format (expected a JSON object)",
                reason="bad_upstream_response",
            )
        record = payload.get(str(ident))
        if not isinstance(record, dict) or record.get("success") is not True:
            raise GameDeskError(
                f"Steam has no app details for appid {ident} in region {region}.",
                reason="not_found",
            )
        data = record.get("data")
        if not isinstance(data, dict):
            raise GameDeskError(
                "Steam detail: response did not include a data object",
                reason="bad_upstream_response",
            )
        name = _clean(data.get("name"))
        if name is None:
            raise GameDeskError(
                "Steam detail: response did not include a title",
                reason="bad_upstream_response",
            )

        is_free = data.get("is_free") is True
        price_obj = _as_dict(data.get("price_overview"))
        price = _dollars(price_obj.get("final")) if price_obj else None
        original_price = _dollars(price_obj.get("initial")) if price_obj else None
        discount_percent = _int(price_obj.get("discount_percent")) if price_obj else None
        if discount_percent is not None and not (0 <= discount_percent <= 100):
            discount_percent = None
        price_currency = _clean(price_obj.get("currency")) if price_obj else None

        release = _as_dict(data.get("release_date"))
        release_date = _clean(release.get("date"))
        coming_soon = release.get("coming_soon")
        if not isinstance(coming_soon, bool):
            coming_soon = None
        metacritic_raw = _as_dict(data.get("metacritic"))
        metacritic = None
        mc_score = _int(metacritic_raw.get("score"))
        if mc_score is not None and 0 <= mc_score <= 100:
            metacritic = {"score": mc_score, "url": _url(metacritic_raw.get("url"))}

        developers = _names(data.get("developers")) or None
        publishers = _names(data.get("publishers")) or None
        genres = _names(data.get("genres"))
        categories = _names(data.get("categories"))

        result: dict[str, Any] = {
            "appid": ident,
            "name": name,
            "type": _clean(data.get("type")) or "game",
            "short_description": _plain_text(data.get("short_description")) or "",
            "developers": developers,
            "publishers": publishers,
            "release_date": release_date,
            "coming_soon": coming_soon,
            "price": price,
            "currency": price_currency,
            "original_price": original_price,
            "discount_percent": discount_percent,
            "is_free": is_free,
            "genres": genres,
            "categories": categories,
            "metacritic": metacritic,
            "platforms": _platforms(data.get("platforms")),
            "url": f"{STEAM_STORE_BASE}/app/{ident}/",
            "header_image": _url(data.get("header_image")),
        }

        notes = [STEAM_PRICE_NOTE]
        if is_free and price is None:
            notes.append(
                f"{name} is marked free-to-play on Steam (is_free=true); no purchase price applies."
            )
        elif price is None:
            notes.append(
                f"No price is listed for {name} in region {region}; the title may be "
                "unavailable, region-restricted or sold only in a bundle. Check the "
                "Steam page."
            )
        return {
            "ok": True,
            "source": "steam",
            "region": region,
            "currency": currency,
            "result": result,
            "fetched_at": iso_utc(self._clock()),
            "attribution": STEAM_ATTRIBUTION,
            "note": " ".join(notes),
            "notes": notes,
        }

    def _steam_specials(self, region: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        url = (
            f"{STEAM_STORE_API}/featuredcategories?"
            f"{urllib.parse.urlencode({'cc': region, 'l': 'en'})}"
        )
        payload = self._fetch_json(
            "Steam featured categories", url, provider="steam_store", keys=self._keys()
        )
        if not isinstance(payload, dict):
            raise GameDeskError(
                "Steam featured categories: unexpected response format",
                reason="bad_upstream_response",
            )
        specials = _as_dict(payload.get("specials"))
        raw_items = specials.get("items")
        if not isinstance(raw_items, list):
            raise GameDeskError(
                "Steam featured categories: unexpected response format (missing specials items)",
                reason="bad_upstream_response",
            )
        results: list[dict[str, Any]] = []
        skipped = 0
        for raw in raw_items:
            item = normalize_steam_special(raw)
            if item is None:
                skipped += 1
                continue
            results.append(item)
        meta = {
            "ok": True,
            "kind": "featured_specials",
            "count": len(results),
            "returned_by_api": len(raw_items),
            "skipped": skipped,
            "note": "Steam 'specials' are discounted titles from featuredcategories, not free games.",
        }
        return results, meta

    def _epic_freebies(
        self, region: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        url = (
            f"{EPIC_FREEBIES_URL}?"
            f"{urllib.parse.urlencode({'locale': 'en-US', 'country': region, 'allowCountries': region})}"
        )
        payload = self._fetch_json(
            "Epic free games", url, provider="epic", keys=self._keys()
        )
        if not isinstance(payload, dict):
            raise GameDeskError(
                "Epic free games: unexpected response format",
                reason="bad_upstream_response",
            )
        data = _as_dict(payload.get("data"))
        catalog = _as_dict(data.get("Catalog"))
        store = _as_dict(catalog.get("searchStore"))
        elements = store.get("elements")
        if not isinstance(elements, list):
            raise GameDeskError(
                "Epic free games: unexpected response format (missing elements list)",
                reason="bad_upstream_response",
            )
        now = datetime.fromtimestamp(float(self._clock()), tz=UTC)
        results: list[dict[str, Any]] = []
        upcoming = 0
        for raw in elements:
            item, up = normalize_epic_freebie(raw, now)
            upcoming += up
            if item is not None:
                results.append(item)
        meta = {
            "ok": True,
            "kind": "free_games_promotions",
            "count": len(results),
            "returned_by_api": len(elements),
            "upcoming_count": upcoming,
            "unofficial": True,
            "note": EPIC_NOTE,
        }
        return results, meta

    def freebies(self, *, cc: Any = None) -> dict[str, Any]:
        region = self._region(cc)
        currency = REGION_CURRENCY[region]
        results: list[dict[str, Any]] = []
        sources: dict[str, Any] = {}
        errors: list[GameDeskError] = []
        notes = ["Epic free-game offers are listed first, then current Steam featured specials."]

        try:
            epic_results, epic_meta = self._epic_freebies(region)
            sources["epic"] = epic_meta
            results.extend(epic_results)
            notes.append(EPIC_NOTE)
        except GameDeskError as exc:
            errors.append(exc)
            sources["epic"] = {
                "ok": False,
                "kind": "free_games_promotions",
                "unofficial": True,
                "error": str(exc),
                "reason": exc.reason,
            }
            notes.append(
                "Epic free-games endpoint was unavailable, so Epic offers were omitted: "
                f"{exc}"
            )

        try:
            steam_results, steam_meta = self._steam_specials(region)
            sources["steam"] = steam_meta
            results.extend(steam_results)
            notes.append(STEAM_PRICE_NOTE)
        except GameDeskError as exc:
            errors.append(exc)
            sources["steam"] = {
                "ok": False,
                "kind": "featured_specials",
                "error": str(exc),
                "reason": exc.reason,
            }
            notes.append(f"Steam featured specials were unavailable: {exc}")

        if len(errors) >= 2 and not results:
            raise errors[0]

        counts = {
            "epic_freebies": sources.get("epic", {}).get("count", 0) if sources.get("epic", {}).get("ok") else 0,
            "steam_specials": sources.get("steam", {}).get("count", 0) if sources.get("steam", {}).get("ok") else 0,
        }
        return {
            "ok": True,
            "source": "steam+epic",
            "region": region,
            "currency": currency,
            "count": len(results),
            "counts": counts,
            "results": results,
            "sources": sources,
            "fetched_at": iso_utc(self._clock()),
            "attribution": STEAM_ATTRIBUTION,
            "epic_attribution": EPIC_ATTRIBUTION,
            "note": " ".join(notes),
            "notes": notes,
        }

    def news(self, *, appid: Any = None, limit: Any = None) -> dict[str, Any]:
        ident = self._appid(appid)
        count = self._news_limit(limit)
        url = (
            f"{STEAM_API_BASE}/ISteamNews/GetNewsForApp/v2/?"
            f"{urllib.parse.urlencode({'appid': ident, 'count': count, 'maxlength': NEWS_MAXLENGTH, 'format': 'json'})}"
        )
        payload = self._fetch_json(
            "Steam news", url, provider="steam_api", keys=self._keys()
        )
        if not isinstance(payload, dict):
            raise GameDeskError(
                "Steam news: unexpected response format",
                reason="bad_upstream_response",
            )
        appnews = payload.get("appnews")
        if not isinstance(appnews, dict):
            if not payload:
                raise GameDeskError(
                    f"Steam returned no news payload for appid {ident}; check the appid.",
                    reason="not_found",
                )
            raise GameDeskError(
                "Steam news: unexpected response format (missing appnews object)",
                reason="bad_upstream_response",
            )
        raw_items = appnews.get("newsitems")
        if not isinstance(raw_items, list):
            raise GameDeskError(
                "Steam news: unexpected response format (missing newsitems list)",
                reason="bad_upstream_response",
            )
        fallback_url = f"{STEAM_STORE_BASE}/news/app/{ident}"
        results: list[dict[str, Any]] = []
        skipped = 0
        for raw in raw_items:
            if len(results) >= count:
                break
            if not isinstance(raw, dict):
                skipped += 1
                continue
            title = _clean(raw.get("title"))
            if title is None:
                skipped += 1
                continue
            results.append(
                {
                    "title": title,
                    "date": _iso_from_unix(raw.get("date")),
                    "contents_short": _short_text(_plain_text(raw.get("contents"))),
                    "url": _url(raw.get("url")) or fallback_url,
                }
            )
        items_returned = _int(appnews.get("count"))
        note = (
            "Steam news items may mix official announcements with external press "
            "articles; dates are UTC and short contents are truncated by the API "
            f"(maxlength={NEWS_MAXLENGTH}) and stripped of HTML."
        )
        return {
            "ok": True,
            "source": "steam",
            "appid": ident,
            "limit": count,
            "count": len(results),
            "returned_by_api": len(raw_items),
            "skipped": skipped,
            "total_news": items_returned,
            "results": results,
            "fetched_at": iso_utc(self._clock()),
            "attribution": STEAM_ATTRIBUTION,
            "note": note,
            "notes": [note],
        }

    def players(self, *, appid: Any = None) -> dict[str, Any]:
        ident = self._appid(appid)
        url = (
            f"{STEAM_API_BASE}/ISteamUserStats/GetNumberOfCurrentPlayers/v1/?"
            f"{urllib.parse.urlencode({'appid': ident, 'format': 'json'})}"
        )
        payload = self._fetch_json(
            "Steam players", url, provider="steam_api", keys=self._keys()
        )
        if not isinstance(payload, dict):
            raise GameDeskError(
                "Steam players: unexpected response format",
                reason="bad_upstream_response",
            )
        response = payload.get("response")
        if not isinstance(response, dict):
            raise GameDeskError(
                "Steam players: unexpected response format (missing response object)",
                reason="bad_upstream_response",
            )
        result_code = _int(response.get("result"))
        player_count = _int(response.get("player_count"))
        if result_code != 1 or player_count is None:
            raise GameDeskError(
                f"Steam has no current-player count for appid {ident} "
                f"(result={result_code if result_code is not None else 'unknown'}).",
                reason="not_found",
            )
        if player_count < 0:
            raise GameDeskError(
                "Steam players: negative player count in response",
                reason="bad_upstream_response",
            )
        note = (
            "Current player count is a live snapshot from Steam's public "
            "GetNumberOfCurrentPlayers endpoint and can fluctuate minute to minute."
        )
        return {
            "ok": True,
            "source": "steam",
            "appid": ident,
            "current_players": player_count,
            "player_count": player_count,
            "fetched_at": iso_utc(self._clock()),
            "attribution": STEAM_ATTRIBUTION,
            "note": note,
            "notes": [note],
        }

    def _keys(self) -> tuple[str, ...]:
        key, _source = self._steam_key_info()
        return (key,) if key else ()

    def status(self) -> dict[str, Any]:
        region = self._default_region()
        currency = REGION_CURRENCY[region]
        key, key_source = self._steam_key_info()
        timeout = self._int_setting(
            "request_timeout_seconds",
            DEFAULT_TIMEOUT_SECONDS,
            MIN_TIMEOUT_SECONDS,
            MAX_TIMEOUT_SECONDS,
        )
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "toolset": TOOLSET,
            "tools": [
                "game_status",
                "game_search",
                "game_detail",
                "game_freebies",
                "game_news",
                "game_players",
            ],
            "region": region,
            "currency": currency,
            "steam_key_configured": bool(key),
            "steam_key_source": key_source,
            "timeout_seconds": timeout,
            "sources": {
                "steam_store": {
                    "verified": True,
                    "verified_on": "2027-01-02",
                    "keyless": True,
                    "requires_key": False,
                    "base_url": f"{STEAM_STORE_API}/",
                    "region": region,
                    "currency": currency,
                    "note": STEAM_PRICE_NOTE,
                },
                "steam_web_api": {
                    "verified": True,
                    "verified_on": "2027-01-02",
                    "keyless": True,
                    "requires_key": False,
                    "base_url": f"{STEAM_API_BASE}/",
                    "endpoints": [
                        "ISteamNews/GetNewsForApp/v2",
                        "ISteamUserStats/GetNumberOfCurrentPlayers/v1",
                    ],
                    "note": "Both Web API endpoints answered HTTP 200 without a key on 2027-01-02.",
                },
                "epic_freebies": {
                    "verified": True,
                    "verified_on": "2027-01-02",
                    "keyless": True,
                    "requires_key": False,
                    "unofficial": True,
                    "url": EPIC_FREEBIES_URL,
                    "note": EPIC_NOTE,
                },
            },
            "endpoints": {
                "steam_search": f"{STEAM_STORE_API}/storesearch/?term={{query}}&cc={{cc}}&l=en",
                "steam_detail": f"{STEAM_STORE_API}/appdetails?appids={{appid}}&cc={{cc}}&l=en",
                "steam_featured": f"{STEAM_STORE_API}/featuredcategories?cc={{cc}}&l=en",
                "steam_news": (
                    f"{STEAM_API_BASE}/ISteamNews/GetNewsForApp/v2/"
                    "?appid={appid}&count={limit}&maxlength=300&format=json"
                ),
                "steam_players": (
                    f"{STEAM_API_BASE}/ISteamUserStats/GetNumberOfCurrentPlayers/v1/"
                    "?appid={appid}&format=json"
                ),
                "epic_freebies": (
                    f"{EPIC_FREEBIES_URL}?locale=en-US&country={{cc}}&allowCountries={{cc}}"
                ),
            },
            "settings": {
                "region": region,
                "request_timeout_seconds": timeout,
            },
            "limits": {
                "region_codes": sorted(REGION_CURRENCY),
                "default_region": DEFAULT_REGION,
                "currency_by_region": dict(REGION_CURRENCY),
                "search_query_max_chars": MAX_QUERY_LENGTH,
                "news_limit_default": DEFAULT_NEWS_LIMIT,
                "news_limit_max": MAX_NEWS_LIMIT,
                "news_maxlength": NEWS_MAXLENGTH,
                "short_text_max_chars": SHORT_TEXT_CHARS,
                "request_timeout_seconds_min": MIN_TIMEOUT_SECONDS,
                "request_timeout_seconds_max": MAX_TIMEOUT_SECONDS,
            },
            "attribution": STEAM_ATTRIBUTION,
            "epic_attribution": EPIC_ATTRIBUTION,
            "terms_urls": {
                "steam_store": STEAM_STORE_TERMS_URL,
                "steam_api": STEAM_API_TERMS_URL,
                "epic": EPIC_TERMS_URL,
            },
            "notes": [
                "Default region is CA (CAD); cc accepts CA or US on game_search and "
                "game_freebies, and the plugin region setting supplies the default. "
                "game_detail uses the plugin region setting.",
                "Steam prices may lag the store page and the final checkout price is "
                "authoritative. Integer cents are converted to dollars in the regional "
                "currency; when no price is listed (null), results carry a note and "
                "price=null.",
                "All five Steam endpoints used here are keyless. The optional "
                f"{STEAM_KEY_SETTING} setting / {STEAM_KEY_ENV} environment variable is "
                "accepted for future keyed Steam Web API calls but is not sent by any "
                "current tool; its value is never echoed and is redacted from errors.",
                "Epic free games use an unofficial, undocumented public storefront "
                "endpoint (freeGamesPromotions), not an official Epic API. It can "
                "change, rate-limit or break without notice; game_freebies omits Epic "
                "offers with a note when that happens and still returns Steam specials.",
                "Verified live 2027-01-02: storesearch, appdetails (appid 620 paid with "
                "CAD price_overview cents; appid 570 is_free=true; unknown appid "
                "success=false), featuredcategories specials, Steam news and current "
                "players all returned HTTP 200 without a key. The Epic "
                "freeGamesPromotions endpoint returned HTTP 200 with one element "
                "(PAYDAY 3) whose promotionalOffers window ran 2026-12-31..2027-01-07.",
                "Steam store prices depend on region and currency; Steam Web API data is "
                "subject to Valve's API terms "
                f"({STEAM_API_TERMS_URL}). No telemetry, subprocesses, cache or extra "
                "dependencies; production uses only the Python standard library.",
            ],
        }
