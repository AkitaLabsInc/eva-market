"""Open Food Facts lookup for the food-facts plugin.

Product details come from the keyless Open Food Facts product API v2
(``https://world.openfoodfacts.org/api/v2/product/{barcode}.json``).
Search uses the Search-a-licious service
(``https://search.openfoodfacts.org/search``). The legacy
``cgi/search.pl`` endpoint was deprecated and answered HTTP 503 when probed
live on 2027-01-02, so it is not used.

Production transport is stdlib ``urllib`` only: HTTPS, a per-request timeout, a
descriptive User-Agent and a response size cap. Tests inject a ``fetcher(url,
headers)`` returning decoded JSON or monkeypatch ``urllib.request.urlopen`` so
no test touches the network.

Open Food Facts is crowd-sourced: data is licensed ODbL 1.0, images are
CC BY-SA, and allergen/nutrition information is informational only — the
package label is authoritative.
"""
from __future__ import annotations

import gzip
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "Eva Food Facts/0.1 (contact@example.invalid)"

PRODUCT_BASE = "https://world.openfoodfacts.org/api/v2/product/"
PRODUCT_PAGE_BASE = "https://world.openfoodfacts.org/product/"
SEARCH_BASE = "https://search.openfoodfacts.org/search"
PRODUCT_FIELDS = (
    "code",
    "product_name",
    "product_name_en",
    "brands",
    "quantity",
    "categories",
    "ingredients_text",
    "ingredients_text_en",
    "allergens",
    "traces",
    "nutriscore_grade",
    "nutriscore_score",
    "nova_group",
    "nutriments",
    "image_url",
    "countries",
    "labels",
    "serving_size",
)

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_PAGE_SIZE = 20
MAX_PAGE = 1000
MAX_QUERY_CHARS = 256

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
    "default_search_limit": 10,
}

# 8-14 digits: EAN-8, UPC-A, EAN-13 or GTIN-14 (ASCII digits only).
BARCODE_RE = re.compile(r"^[0-9]{8,14}$")
LANG_PREFIX_RE = re.compile(r"^[a-z]{2}:")

# Core per-100g panel values used to derive nutri_score_data_quality.
CORE_NUTRIENT_KEYS = (
    "energy_kj",
    "fat_g",
    "saturated_fat_g",
    "carbohydrates_g",
    "sugars_g",
    "proteins_g",
    "salt_g",
)

Fetcher = Callable[[str, dict[str, str]], Any]


class FoodError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    """Parse a number defensively; accept numeric strings and comma decimals."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        # "12,5" -> "12.5" only when there is no decimal point already.
        if text.count(",") == 1 and "." not in text:
            text = text.replace(",", ".")
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _grade(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    grade = text.lower()
    return grade if grade in ("a", "b", "c", "d", "e") else None


def _nova(value: Any) -> int | None:
    number = _int_or_none(value)
    return number if number in (1, 2, 3, 4) else None


def _https_url(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    if text.startswith("//"):
        text = "https:" + text
    if text.lower().startswith("https://"):
        return text
    return None


def _string_list(value: Any, *, humanize_tags: bool = False) -> list[str]:
    """Normalize comma strings or tag lists into a de-duplicated list.

    Language prefixes such as ``en:`` are stripped. With ``humanize_tags=True``
    hyphens in tag slugs become spaces (useful for Search-a-licious tags).
    """
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else str(value).split(",")
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item is None:
            continue
        text = " ".join(str(item).split())
        if not text:
            continue
        text = LANG_PREFIX_RE.sub("", text)
        if humanize_tags:
            text = " ".join(text.replace("-", " ").split())
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def _first_text(product: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        text = _clean(product.get(key))
        if text:
            return text
    return None


def _localized_text(product: dict[str, Any], base: str, preferred: str) -> str | None:
    """Pick the preferred field, then ``<base>_<lang>`` fallbacks."""
    for key in (base, preferred):
        text = _clean(product.get(key))
        if text:
            return text
    prefix = f"{base}_"
    for key in sorted(k for k in product if isinstance(k, str) and k.startswith(prefix)):
        text = _clean(product.get(key))
        if text:
            return text
    return None


def _brand(value: Any) -> str | None:
    brands = _string_list(value)
    return ", ".join(brands) or None


def _product_name(product: dict[str, Any]) -> str | None:
    """Prefer product_name, fall back to product_name_en and other languages."""
    for key in ("product_name", "product_name_en"):
        text = _clean(product.get(key))
        if text:
            return text
    return _localized_text(product, "product_name", "product_name_en")


def _nutriments(product: dict[str, Any]) -> dict[str, float | int | None]:
    raw = product.get("nutriments")
    data = raw if isinstance(raw, dict) else {}

    def pick(*keys: str) -> float | int | None:
        for key in keys:
            if key in data:
                number = _num(data.get(key))
                if number is not None:
                    return number
        return None

    return {
        "energy_kj": pick("energy-kj_100g", "energy_100g"),
        "energy_kcal": pick("energy-kcal_100g"),
        "fat_g": pick("fat_100g"),
        "saturated_fat_g": pick("saturated-fat_100g"),
        "carbohydrates_g": pick("carbohydrates_100g"),
        "sugars_g": pick("sugars_100g"),
        "fiber_g": pick("fiber_100g"),
        "proteins_g": pick("proteins_100g"),
        "salt_g": pick("salt_100g"),
        "sodium_g": pick("sodium_100g"),
    }


def _nutri_score_data_quality(
    product: dict[str, Any], nutriments: dict[str, float | int | None]
) -> str:
    """Describe per-100g panel completeness.

    Open Food Facts does not expose a single data-quality field in the selected
    projection, so this is derived here: an explicit upstream string is used when
    present, otherwise "complete" (all core values), "partial" (some) or
    "missing" (none).
    """
    explicit = _clean(product.get("nutri_score_data_quality"))
    if explicit:
        return explicit
    present = sum(1 for key in CORE_NUTRIENT_KEYS if nutriments.get(key) is not None)
    if present == len(CORE_NUTRIENT_KEYS):
        return "complete"
    if present:
        return "partial"
    return "missing"


def normalize_barcode(raw: Any) -> str:
    """Validate and canonicalize a barcode to 8-14 ASCII digits."""
    text = "" if raw is None else str(raw).strip()
    text = text.replace(" ", "").replace("-", "")
    if not BARCODE_RE.match(text):
        raise FoodError(
            "Barcode must be 8-14 digits (EAN-8, UPC-A, EAN-13 or GTIN-14 digits only).",
            reason="invalid_barcode",
        )
    return text


def normalize_product(barcode: str, product: dict[str, Any]) -> dict[str, Any]:
    """Normalize an Open Food Facts v2 product into the plugin's stable shape."""
    nutriments = _nutriments(product)
    return {
        "barcode": barcode,
        "name": _product_name(product),
        "brand": _brand(product.get("brands")),
        "quantity": _clean(product.get("quantity")),
        "categories": _string_list(product.get("categories")),
        "ingredients_text": _localized_text(
            product, "ingredients_text", "ingredients_text_en"
        ),
        "allergens": _string_list(product.get("allergens")),
        "traces": _string_list(product.get("traces")),
        "nutriscore_grade": _grade(product.get("nutriscore_grade")),
        "nutriscore_score": _int_or_none(product.get("nutriscore_score")),
        "nova_group": _nova(product.get("nova_group")),
        "nutri_score_data_quality": _nutri_score_data_quality(product, nutriments),
        "nutriments_per_100g": nutriments,
        "labels": _string_list(product.get("labels")),
        "countries": _string_list(product.get("countries")),
        "serving_size": _clean(product.get("serving_size")),
        "image_url": _https_url(product.get("image_url")),
        "source_url": f"{PRODUCT_PAGE_BASE}{barcode}",
    }


def normalize_search_hit(hit: dict[str, Any]) -> dict[str, Any]:
    """Normalize one Search-a-licious hit into the plugin's stable shape."""
    return {
        "barcode": _clean(hit.get("code")),
        "name": _product_name(hit),
        "brand": _brand(hit.get("brands")),
        "quantity": _clean(hit.get("quantity")),
        "categories": _string_list(hit.get("categories"), humanize_tags=True),
        "nutriscore_grade": _grade(hit.get("nutriscore_grade")),
        "image_url": _https_url(
            hit.get("image_url")
            or hit.get("image_front_url")
            or hit.get("image_front_small_url")
        ),
    }


def _decode_json(body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise FoodError(
                "Upstream sent an unreadable gzip response.", reason="bad_upstream_response"
            ) from exc
    if len(body) > MAX_BODY_BYTES:
        raise FoodError("Response too large.", reason="too_large")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise FoodError("Upstream response was not valid JSON.", reason="bad_upstream_response") from exc


class FoodStore:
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

    def _default_search_limit(self) -> int:
        return self._int_setting("default_search_limit", 10, 1, MAX_PAGE_SIZE)

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(self, source: str, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, dict(headers))
            except FoodError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise FoodError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise FoodError(f"{source}: response too large", reason="too_large")
                return _decode_json(body)
        except FoodError:
            raise
        except urllib.error.HTTPError as exc:
            if source == "product" and int(exc.code) == 404:
                raise FoodError(
                    "Product was not found in Open Food Facts.", reason="not_found"
                ) from exc
            raise FoodError(f"{source}: HTTP {int(exc.code)}", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise FoodError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise FoodError(
                f"{source}: response was not valid JSON",
                reason="bad_upstream_response",
            ) from exc

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "food-facts",
            "version": VERSION,
            "keyless": True,
            "sources": {
                "product": {
                    "name": "Open Food Facts product API v2",
                    "endpoint": f"{PRODUCT_BASE}{{barcode}}.json",
                    "method": "GET",
                    "fields": list(PRODUCT_FIELDS),
                },
                "search": {
                    "name": "Open Food Facts Search-a-licious",
                    "endpoint": SEARCH_BASE,
                    "method": "GET",
                    "params": ["q", "page_size", "page"],
                },
                "product_page": f"{PRODUCT_PAGE_BASE}{{barcode}}",
            },
            "limits": {
                "barcode_digits": "8-14 (EAN-8, UPC-A, EAN-13, GTIN-14)",
                "search_page_size_max": MAX_PAGE_SIZE,
                "search_page_max": MAX_PAGE,
                "search_query_max_chars": MAX_QUERY_CHARS,
                "response_bytes_max": MAX_BODY_BYTES,
            },
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "default_search_limit": self._default_search_limit(),
            },
            "timeout_seconds": self._timeout(),
            "licence": {
                "data": (
                    "ODbL 1.0 (Open Database License): attribution to Open Food Facts "
                    "and contributors required; share-alike for derived databases."
                ),
                "images": "CC BY-SA: attribution and share-alike.",
                "code": "MIT",
                "attribution": "Open Food Facts — https://world.openfoodfacts.org",
            },
            "caveats": [
                "Open Food Facts is crowd-sourced; records can be incomplete, outdated or wrong.",
                "Allergen and trace data is not authoritative for medical decisions — read the package label.",
                "Nutri-Score, NOVA and nutrient values are informational and may lag the current formula or edition.",
                "Search totals can be capped by the search service's result window (observed 10000).",
            ],
            "notes": [
                "Search uses Search-a-licious (search.openfoodfacts.org); the legacy cgi/search.pl endpoint is deprecated and returned HTTP 503 when probed live on 2027-01-02.",
                "No API key, telemetry, subprocesses or local files; calls contact only world.openfoodfacts.org and search.openfoodfacts.org over HTTPS.",
            ],
        }

    # -- product --------------------------------------------------------------

    def product(self, barcode: Any) -> dict[str, Any]:
        code = normalize_barcode(barcode)
        query = urllib.parse.urlencode(
            {"fields": ",".join(PRODUCT_FIELDS)}, safe=","
        )
        url = f"{PRODUCT_BASE}{code}.json?{query}"
        try:
            payload = self._fetch_json("product", url)
        except FoodError as exc:
            if exc.reason == "not_found":
                raise FoodError(
                    f"Product {code} was not found in Open Food Facts.",
                    reason="not_found",
                ) from exc
            raise
        if not isinstance(payload, dict):
            raise FoodError(
                "product: unexpected response format", reason="bad_upstream_response"
            )
        status = _clean(payload.get("status"))
        product = payload.get("product")
        if status == "1":
            if not isinstance(product, dict) or not product:
                raise FoodError(
                    "product: response was missing product data",
                    reason="bad_upstream_response",
                )
            return normalize_product(code, product)
        if status == "0" or product in (None, {}) or not isinstance(product, dict):
            verbose = _clean(payload.get("status_verbose")) or "not found"
            raise FoodError(
                f"Product {code} was not found in Open Food Facts ({verbose}).",
                reason="not_found",
            )
        # Lenient path: a product object without an explicit status is still usable.
        return normalize_product(code, product)

    # -- search ---------------------------------------------------------------

    def search(
        self, query: Any, *, page: Any = 1, limit: Any = None
    ) -> dict[str, Any]:
        text = _clean(query)
        if not text:
            raise FoodError("Search query must not be empty.", reason="invalid_query")
        if len(text) > MAX_QUERY_CHARS:
            raise FoodError(
                f"Search query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        page_num = _int_or_none(page)
        page_num = 1 if page_num is None else max(1, min(MAX_PAGE, page_num))
        if limit is None:
            page_size = self._default_search_limit()
        else:
            size_num = _int_or_none(limit)
            page_size = (
                self._default_search_limit()
                if size_num is None
                else max(1, min(MAX_PAGE_SIZE, size_num))
            )
        params = urllib.parse.urlencode(
            {"q": text, "page_size": page_size, "page": page_num}
        )
        url = f"{SEARCH_BASE}?{params}"
        payload = self._fetch_json("search", url)
        if not isinstance(payload, dict):
            raise FoodError(
                "search: unexpected response format", reason="bad_upstream_response"
            )
        hits = payload.get("hits")
        if not isinstance(hits, list):
            raise FoodError(
                "search: response did not include a hits list",
                reason="bad_upstream_response",
            )
        results = [
            normalize_search_hit(hit) for hit in hits if isinstance(hit, dict)
        ]
        total = _int_or_none(payload.get("count"))
        return {
            "ok": True,
            "query": text,
            "page": page_num,
            "limit": page_size,
            "count": total if total is not None else len(results),
            "page_count": _int_or_none(payload.get("page_count")),
            "results": results,
            "attribution": (
                "Open Food Facts — https://world.openfoodfacts.org "
                "(data ODbL 1.0; images CC BY-SA)"
            ),
        }
