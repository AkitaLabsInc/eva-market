"""TheMealDB and TheCocktailDB recipe lookup for the recipe-scout plugin.

Read-only client for the public TheMealDB and TheCocktailDB v1 JSON APIs.
Both services are used through their public demo path with the test key ``1``
in the URL (``.../api/json/v1/1/...``). Production transport is stdlib
``urllib`` only: HTTPS, per-request timeout, a descriptive User-Agent,
response size cap, and query values encoded with ``urllib.parse.urlencode``.
Tests inject a ``fetcher(url, headers)`` returning decoded JSON or monkeypatch
``urllib.request.urlopen`` so no test touches the network.

The plugin never downloads images, audio or video; image and YouTube URLs are
only passed through as validated HTTPS links. Recipe records are informational
and are not food-safety, nutrition or allergen advice.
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
USER_AGENT = "Eva Recipe Scout/0.1 (contact@example.invalid)"

TEST_KEY = "1"
THEMEALDB_BASE = "https://www.themealdb.com/api/json/v1/1"
THECOCKTAILDB_BASE = "https://www.thecocktaildb.com/api/json/v1/1"
MEAL_PAGE_BASE = "https://www.themealdb.com/meal/"
COCKTAIL_PAGE_BASE = "https://www.thecocktaildb.com/drink/"

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_INSTRUCTIONS_CHARS = 4000
MAX_QUERY_CHARS = 128
MAX_INGREDIENT_CHARS = 64
MAX_SEARCH_RESULTS = 200
MAX_MEAL_INGREDIENTS = 20
MAX_COCKTAIL_INGREDIENTS = 15

ID_RE = re.compile(r"^[0-9]{1,12}$")
WHITESPACE_RE = re.compile(r"\s+")

DEFAULTS: dict[str, Any] = {
    "themealdb_base_url": THEMEALDB_BASE,
    "thecocktaildb_base_url": THECOCKTAILDB_BASE,
    "request_timeout_seconds": 15,
}

ATTRIBUTION = (
    "Recipe data and imagery: TheMealDB (https://www.themealdb.com/) and "
    "TheCocktailDB (https://www.thecocktaildb.com/) public demo APIs (test key '1')."
)

Fetcher = Callable[[str, dict[str, str]], Any]


class RecipeError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _https_url(value: Any) -> str | None:
    """Accept only https links; upgrade protocol-relative URLs."""
    text = _clean(value)
    if not text:
        return None
    if text.startswith("//"):
        text = "https:" + text
    if text.lower().startswith("https://") and len(text) > len("https://"):
        return text
    return None


def _tags(value: Any) -> list[str]:
    """Normalize TheMealDB/TheCocktailDB comma strings (or lists) to unique tags."""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else str(value).split(",")
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = _clean(item)
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def _instructions(value: Any) -> tuple[str, bool]:
    """Normalize line endings and bound the instruction text to 4000 characters."""
    if value is None:
        return "", False
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n")).strip()
    if len(text) <= MAX_INSTRUCTIONS_CHARS:
        return text, False
    head = text[: MAX_INSTRUCTIONS_CHARS - 1].rstrip()
    return head + "…", True


def _ingredients(record: dict[str, Any], slots: int) -> list[dict[str, str]]:
    """Pair strIngredientN with strMeasureN, skipping blank ingredient slots."""
    out: list[dict[str, str]] = []
    for index in range(1, slots + 1):
        name = _clean(record.get(f"strIngredient{index}"))
        if not name:
            continue
        item = {"name": name}
        measure = _clean(record.get(f"strMeasure{index}"))
        if measure:
            item["measure"] = measure
        out.append(item)
    return out


def normalize_id(raw: Any) -> str:
    """Validate a recipe id: 1-12 ASCII digits, preserved as a string."""
    if isinstance(raw, bool) or raw is None:
        raise RecipeError("Recipe id must be 1-12 digits.", reason="invalid_id")
    if isinstance(raw, int):
        text = str(raw)
    elif isinstance(raw, str):
        text = raw.strip()
    else:
        raise RecipeError("Recipe id must be 1-12 digits.", reason="invalid_id")
    if not ID_RE.match(text):
        raise RecipeError(
            "Recipe id must be 1-12 digits (as returned by recipe_search).",
            reason="invalid_id",
        )
    return text


def _resolve_kind(raw: Any, *, allow_all: bool, default: str) -> str:
    if raw is None:
        text = default
    elif isinstance(raw, str):
        text = raw.strip().lower() or default
    else:
        text = ""
    choices = ["meal", "cocktail"] + (["all"] if allow_all else [])
    if text not in choices:
        if len(choices) == 2:
            wanted = f"{choices[0]} or {choices[1]}"
        else:
            wanted = f"{choices[0]}, {choices[1]} or {choices[2]}"
        raise RecipeError(f"kind must be {wanted} (got {raw!r}).", reason="invalid_kind")
    return text


def _text_arg(raw: Any, name: str, max_chars: int) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise RecipeError(f"{name} must be a string.", reason="invalid_query")
    text = _clean(raw)
    if not text:
        return None
    if len(text) > max_chars:
        raise RecipeError(
            f"{name} is too long (max {max_chars} characters).", reason="invalid_query"
        )
    return text


def _normalized_ingredient_name(value: str) -> str:
    return " ".join(value.replace("_", " ").split()).casefold()


def _record_has_ingredient(record: dict[str, Any], slots: int, needle: str) -> bool:
    wanted = _normalized_ingredient_name(needle)
    for index in range(1, slots + 1):
        name = _clean(record.get(f"strIngredient{index}"))
        if name and _normalized_ingredient_name(name) == wanted:
            return True
    return False


def _id_and_name(record: dict[str, Any], id_key: str, name_key: str, label: str) -> tuple[str, str]:
    raw_id = _clean(record.get(id_key))
    if not raw_id or not ID_RE.match(raw_id):
        raise RecipeError(
            f"{label}: record was missing a valid {id_key}.",
            reason="bad_upstream_response",
        )
    raw_name = _clean(record.get(name_key))
    if not raw_name:
        raise RecipeError(
            f"{label}: record was missing {name_key}.", reason="bad_upstream_response"
        )
    return raw_id, raw_name


def normalize_summary(kind: str, record: dict[str, Any]) -> dict[str, Any]:
    """Normalize a search/filter record into the compact summary shape."""
    if kind == "meal":
        rid, name = _id_and_name(record, "idMeal", "strMeal", "TheMealDB")
        out: dict[str, Any] = {"kind": "meal", "id": rid, "name": name}
        category = _clean(record.get("strCategory"))
        if category:
            out["category"] = category
        area = _clean(record.get("strArea"))
        if area:
            out["area"] = area
        tags = _tags(record.get("strTags"))
        if tags:
            out["tags"] = tags
        image = _https_url(record.get("strMealThumb"))
        if image:
            out["image_url"] = image
        return out

    rid, name = _id_and_name(record, "idDrink", "strDrink", "TheCocktailDB")
    out = {"kind": "cocktail", "id": rid, "name": name}
    category = _clean(record.get("strCategory"))
    if category:
        out["category"] = category
    alcoholic = _clean(record.get("strAlcoholic"))
    if alcoholic:
        out["alcoholic"] = alcoholic
    tags = _tags(record.get("strTags"))
    if tags:
        out["tags"] = tags
    glass = _clean(record.get("strGlass"))
    if glass:
        out["glass"] = glass
    image = _https_url(record.get("strDrinkThumb"))
    if image:
        out["image_url"] = image
    return out


def normalize_detail(kind: str, record: dict[str, Any]) -> dict[str, Any]:
    """Normalize a full lookup/random record into the detail shape."""
    text, truncated = _instructions(record.get("strInstructions"))
    if kind == "meal":
        rid, name = _id_and_name(record, "idMeal", "strMeal", "TheMealDB")
        out: dict[str, Any] = {"kind": "meal", "id": rid, "name": name}
        category = _clean(record.get("strCategory"))
        if category:
            out["category"] = category
        area = _clean(record.get("strArea"))
        if area:
            out["area"] = area
        tags = _tags(record.get("strTags"))
        if tags:
            out["tags"] = tags
        out["instructions"] = text
        out["instructions_truncated"] = truncated
        out["ingredients"] = _ingredients(record, MAX_MEAL_INGREDIENTS)
        image = _https_url(record.get("strMealThumb"))
        if image:
            out["image_url"] = image
        youtube = _https_url(record.get("strYoutube"))
        if youtube:
            out["youtube_url"] = youtube
        out["source_url"] = f"{MEAL_PAGE_BASE}{rid}"
        return out

    rid, name = _id_and_name(record, "idDrink", "strDrink", "TheCocktailDB")
    out = {"kind": "cocktail", "id": rid, "name": name}
    category = _clean(record.get("strCategory"))
    if category:
        out["category"] = category
    alcoholic = _clean(record.get("strAlcoholic"))
    if alcoholic:
        out["alcoholic"] = alcoholic
    tags = _tags(record.get("strTags"))
    if tags:
        out["tags"] = tags
    glass = _clean(record.get("strGlass"))
    if glass:
        out["glass"] = glass
    out["instructions"] = text
    out["instructions_truncated"] = truncated
    out["ingredients"] = _ingredients(record, MAX_COCKTAIL_INGREDIENTS)
    image = _https_url(record.get("strDrinkThumb"))
    if image:
        out["image_url"] = image
    youtube = _https_url(record.get("strVideo"))
    if youtube:
        out["youtube_url"] = youtube
    out["source_url"] = f"{COCKTAIL_PAGE_BASE}{rid}"
    return out


def _decode_json(label: str, body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise RecipeError(
                f"{label}: unreadable gzip response.", reason="bad_upstream_response"
            ) from exc
    if len(body) > MAX_BODY_BYTES:
        raise RecipeError(f"{label}: response too large.", reason="too_large")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise RecipeError(
            f"{label}: response was not valid JSON.", reason="bad_upstream_response"
        ) from exc


class RecipeStore:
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
        raw = self._settings.get(key)
        if isinstance(raw, bool) or raw is None:
            return default
        try:
            number = int(raw)
        except (TypeError, ValueError):
            return default
        return max(low, min(high, number))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    def _base_url(self, key: str, default: str) -> str:
        raw = self._settings.get(key, default)
        text = _clean(raw)
        if not text:
            return default
        url = text.rstrip("/")
        parts = urllib.parse.urlsplit(url)
        if parts.scheme.lower() != "https" or not parts.netloc:
            raise RecipeError(
                f"{key} must be an https:// URL (got {text!r}).", reason="invalid_config"
            )
        if parts.username or parts.password:
            raise RecipeError(
                f"{key} must not include credentials.", reason="invalid_config"
            )
        if parts.query or parts.fragment:
            raise RecipeError(
                f"{key} must not include a query string or fragment.",
                reason="invalid_config",
            )
        return url

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(self, label: str, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, dict(headers))
            except RecipeError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise RecipeError(
                    f"{label}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except RecipeError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            if code == 429:
                raise RecipeError(
                    f"{label}: rate limited (HTTP 429) — wait and reduce request volume.",
                    reason="rate_limited",
                ) from exc
            raise RecipeError(f"{label}: HTTP {code}", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise RecipeError(
                f"{label}: network error ({type(exc).__name__})", reason="network"
            ) from exc
        if len(body) > MAX_BODY_BYTES:
            raise RecipeError(f"{label}: response too large.", reason="too_large")
        return _decode_json(label, body)

    # -- URL helpers ----------------------------------------------------------

    def _url(
        self,
        key: str,
        default: str,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> str:
        base = self._base_url(key, default)
        url = f"{base}/{path.lstrip('/')}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        return url

    def _endpoint_for(
        self, kind: str, path: str, params: dict[str, Any] | None = None
    ) -> tuple[str, str, str, str]:
        """Return (label, url, payload_key, slots) for a meal or cocktail call."""
        if kind == "meal":
            return (
                "TheMealDB",
                self._url("themealdb_base_url", THEMEALDB_BASE, path, params),
                "meals",
                MAX_MEAL_INGREDIENTS,
            )
        return (
            "TheCocktailDB",
            self._url("thecocktaildb_base_url", THECOCKTAILDB_BASE, path, params),
            "drinks",
            MAX_COCKTAIL_INGREDIENTS,
        )

    @staticmethod
    def _records(payload: Any, key: str, label: str) -> list[dict[str, Any]]:
        if not isinstance(payload, dict):
            raise RecipeError(
                f"{label}: unexpected response format.", reason="bad_upstream_response"
            )
        raw = payload.get(key)
        if raw is None:
            return []
        if isinstance(raw, list):
            return [item for item in raw if isinstance(item, dict)]
        if isinstance(raw, str) and raw.strip().lower() in ("", "no data found"):
            return []
        raise RecipeError(
            f"{label}: unexpected {key!r} field ({type(raw).__name__}).",
            reason="bad_upstream_response",
        )

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        bases: dict[str, str] = {}
        config_errors: list[str] = []
        for key, default in (
            ("themealdb_base_url", THEMEALDB_BASE),
            ("thecocktaildb_base_url", THECOCKTAILDB_BASE),
        ):
            try:
                bases[key] = self._base_url(key, default)
            except RecipeError as exc:
                bases[key] = default
                config_errors.append(str(exc))
        meal_base = bases["themealdb_base_url"]
        cocktail_base = bases["thecocktaildb_base_url"]
        return {
            "ok": True,
            "plugin": "recipe-scout",
            "version": VERSION,
            "test_key": TEST_KEY,
            "key_note": (
                "TheMealDB and TheCocktailDB are used through their public demo APIs "
                "with the shared test key '1' in the API path (.../api/json/v1/1/...). "
                "The development key is for development and educational use; there is no "
                "published uptime SLA or numeric rate limit. Obtain appropriate production "
                "access before a public or high-volume deployment, and do not resell the API."
            ),
            "sources": {
                "themealdb": {
                    "name": "TheMealDB",
                    "base_url": meal_base,
                    "endpoints": {
                        "search": f"{meal_base}/search.php?s={{query}}",
                        "lookup": f"{meal_base}/lookup.php?i={{id}}",
                        "random": f"{meal_base}/random.php",
                        "filter": f"{meal_base}/filter.php?i={{ingredient}}",
                        "categories": f"{meal_base}/list.php?c=list",
                    },
                },
                "thecocktaildb": {
                    "name": "TheCocktailDB",
                    "base_url": cocktail_base,
                    "endpoints": {
                        "search": f"{cocktail_base}/search.php?s={{query}}",
                        "lookup": f"{cocktail_base}/lookup.php?i={{id}}",
                        "random": f"{cocktail_base}/random.php",
                        "filter": f"{cocktail_base}/filter.php?i={{ingredient}}",
                    },
                },
            },
            "limits": {
                "meal_ingredient_slots": MAX_MEAL_INGREDIENTS,
                "cocktail_ingredient_slots": MAX_COCKTAIL_INGREDIENTS,
                "max_instructions_chars": MAX_INSTRUCTIONS_CHARS,
                "max_query_chars": MAX_QUERY_CHARS,
                "max_ingredient_chars": MAX_INGREDIENT_CHARS,
                "max_search_results": MAX_SEARCH_RESULTS,
                "response_bytes_max": MAX_BODY_BYTES,
            },
            "settings": {
                "themealdb_base_url": meal_base,
                "thecocktaildb_base_url": cocktail_base,
                "request_timeout_seconds": self._timeout(),
            },
            "timeout_seconds": self._timeout(),
            "rate_limits": (
                "No published numeric rate limit or SLA was found for the public test key "
                "'1' (checked 2027-01-02). Treat requests as best-effort demo access: keep "
                "volume low, do not batch-scrape, and back off on HTTP 429 (surfaced as "
                "ToolError reason 'rate_limited')."
            ),
            "attribution": ATTRIBUTION,
            "licence": {
                "code": "MIT",
                "data": (
                    "TheMealDB and TheCocktailDB recipe records and images belong to their "
                    "operators and contributors. The public test key is for development and "
                    "educational use; check each provider's current documentation and terms "
                    "before redistribution, commercial use or production deployment."
                ),
                "images": (
                    "Only image/video URLs are returned; the plugin does not download "
                    "images, audio or video."
                ),
            },
            "caveats": [
                "Recipes are informational only; they are not food-safety, nutrition, medical or allergen advice.",
                "Ingredient lists and measures may be incomplete, ambiguous or wrong; verify the provider page and every ingredient label for allergies and cross-contamination.",
                "Do not claim a recipe meets dietary, religious or allergy requirements from its name, category, area or tags alone.",
                "The APIs do not supply cooking temperatures or storage limits; apply ordinary food-safety practices.",
                "Cocktail records may be alcoholic; label alcohol clearly and do not encourage excessive or underage drinking.",
                "The public test key '1' has no SLA and may be rate-limited, changed or withdrawn.",
                "Name searches and filters can return summaries; call recipe_detail before presenting a full recipe.",
            ],
            "notes": [
                "Verified live 2027-01-02: name search and lookup return full records under meals/drinks; filter returns summary records (id/name/thumb; meals may add area/country, cocktails only id/name/thumb); missing results are {'meals': null} / {'drinks': null}, except cocktail filter which returns {'drinks': 'no data found'} (treated as empty).",
                "Base URLs must be https:// and include the key segment; the default .../api/json/v1/1 uses the public test key '1'.",
                "No API-key header, cookies, telemetry, subprocesses or local files; calls contact only the configured TheMealDB and TheCocktailDB base URLs over HTTPS.",
            ],
            "config_errors": config_errors,
        }

    # -- search ---------------------------------------------------------------

    def search(
        self,
        *,
        query: Any = None,
        ingredient: Any = None,
        kind: Any = None,
    ) -> dict[str, Any]:
        resolved = _resolve_kind(kind, allow_all=True, default="all")
        text = _text_arg(query, "query", MAX_QUERY_CHARS)
        ingredient_text = _text_arg(ingredient, "ingredient", MAX_INGREDIENT_CHARS)
        if text is None and ingredient_text is None:
            raise RecipeError(
                "Give query or ingredient (at least one).", reason="invalid_query"
            )
        kinds = ("meal", "cocktail") if resolved == "all" else (resolved,)
        results: list[dict[str, Any]] = []
        for source_kind in kinds:
            if text is not None:
                label, url, payload_key, slots = self._endpoint_for(
                    source_kind, "search.php", {"s": text}
                )
                payload = self._fetch_json(label, url)
                records = self._records(payload, payload_key, label)
                if ingredient_text is not None:
                    records = [
                        record
                        for record in records
                        if _record_has_ingredient(record, slots, ingredient_text)
                    ]
                results.extend(normalize_summary(source_kind, r) for r in records)
            else:
                api_ingredient = WHITESPACE_RE.sub("_", ingredient_text or "")
                label, url, payload_key, _slots = self._endpoint_for(
                    source_kind, "filter.php", {"i": api_ingredient}
                )
                payload = self._fetch_json(label, url)
                records = self._records(payload, payload_key, label)
                results.extend(normalize_summary(source_kind, r) for r in records)

        total = len(results)
        truncated = total > MAX_SEARCH_RESULTS
        if truncated:
            results = results[:MAX_SEARCH_RESULTS]
        out: dict[str, Any] = {"ok": True, "kind": resolved}
        if text is not None:
            out["query"] = text
        if ingredient_text is not None:
            out["ingredient"] = ingredient_text
        if not results:
            wanted = []
            if text is not None:
                wanted.append(f"query {text!r}")
            if ingredient_text is not None:
                wanted.append(f"ingredient {ingredient_text!r}")
            out["note"] = f"No recipes found for {' and '.join(wanted)}."
        elif text is not None and ingredient_text is not None:
            out["note"] = (
                "Results match the name query and contain the named ingredient "
                "(case-insensitive, exact ingredient name match)."
            )
        out.update(
            {
                "count": len(results),
                "total": total,
                "truncated": truncated,
                "results": results,
                "attribution": ATTRIBUTION,
            }
        )
        return out

    # -- detail ---------------------------------------------------------------

    def detail(self, recipe_id: Any, kind: Any = None) -> dict[str, Any]:
        if kind is None or (isinstance(kind, str) and not kind.strip()):
            raise RecipeError(
                "kind is required: meal or cocktail.", reason="invalid_kind"
            )
        resolved = _resolve_kind(kind, allow_all=False, default="meal")
        rid = normalize_id(recipe_id)
        label, url, payload_key, _slots = self._endpoint_for(
            resolved, "lookup.php", {"i": rid}
        )
        payload = self._fetch_json(label, url)
        records = self._records(payload, payload_key, label)
        if not records:
            raise RecipeError(
                f"{label} recipe {rid} was not found.", reason="not_found"
            )
        return normalize_detail(resolved, records[0])

    # -- random ---------------------------------------------------------------

    def random(self, kind: Any = None) -> dict[str, Any]:
        resolved = _resolve_kind(kind, allow_all=False, default="meal")
        label, url, payload_key, _slots = self._endpoint_for(resolved, "random.php")
        payload = self._fetch_json(label, url)
        records = self._records(payload, payload_key, label)
        if not records:
            raise RecipeError(
                f"{label} random endpoint returned no recipe.", reason="not_found"
            )
        return normalize_detail(resolved, records[0])
