"""Core service for the quiz-desk plugin.

Open Trivia DB (https://opentdb.com) over fixed HTTPS endpoints:

- ``api.php``           trivia questions (amount, category, difficulty, type)
- ``api_category.php``  category list
- ``api_count.php``     question counts for one category

Standard library only, per-request timeout and response size cap. No API key, no
session token, no caching and nothing written to disk.

Live checks on 2027-01-02:

- ``api.php`` without ``encode`` returns HTML entities (e.g. ``&#039;``, ``&quot;``),
  so every text field is decoded with :func:`html.unescape`. ``encode=url3986`` is
  also supported by Open Trivia DB and returns percent-encoded UTF-8.
- ``api_category.php`` returned 24 categories (ids 9-32).
- ``api_count.php?category=9`` returned total/easy/medium/hard counts.
- ``api.php`` with an unknown category id returned ``response_code`` 1; an invalid
  difficulty returned ``response_code`` 2; ``api_count.php`` with an unknown category
  id returned HTTP 200 with an empty body.
- Rapid requests (about 3 seconds apart) drew HTTP 429; the API documentation says
  each IP can access the API once every 5 seconds.
"""

from __future__ import annotations

import html
import json
import random
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping

from hermes_sdk import Services

PROVIDER = "Open Trivia DB"
BASE_URL = "https://opentdb.com"
QUESTIONS_URL = f"{BASE_URL}/api.php"
CATEGORIES_URL = f"{BASE_URL}/api_category.php"
COUNT_URL = f"{BASE_URL}/api_count.php"
DOCS_URL = f"{BASE_URL}/api_config.php"

DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 2 * 1024 * 1024
USER_AGENT = "EvaQuizDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market)"

MIN_AMOUNT = 1
DEFAULT_AMOUNT = 5
MAX_AMOUNT = 10
PUBLIC_API_MAX_AMOUNT = 50

DIFFICULTIES = ("easy", "medium", "hard")
QUESTION_TYPES = ("multiple", "boolean")
DEFAULT_TYPE = "multiple"

# api_category.php snapshot, checked live 2027-01-02 (ids 9-32, 24 categories).
KNOWN_CATEGORY_COUNT = 24
KNOWN_CATEGORY_ID_MIN = 9
KNOWN_CATEGORY_ID_MAX = 32
CATALOG_VERIFIED = "2027-01-02"

RATE_LIMIT_NOTE = (
    "Open Trivia DB's docs say each IP can access the API once every 5 seconds; rapid "
    "calls get HTTP 429 or response_code 5 (too many requests). quiz-desk makes one "
    "request per tool call, does not retry automatically and does not cache."
)
LICENSE_NOTE = (
    "Open Trivia DB's API page (https://opentdb.com/api_config.php, checked 2027-01-02) "
    "states: \"All data provided by the API is available under the Creative Commons "
    "Attribution-ShareAlike 4.0 International License (CC BY-SA 4.0).\" Questions are "
    "user-contributed and may contain errors; attribution and share-alike terms apply "
    "when questions are redistributed."
)
QUESTION_NOTE = (
    "Questions from Open Trivia DB (https://opentdb.com); user-contributed, available "
    "under CC BY-SA 4.0 per opentdb.com (checked 2027-01-02), and may contain errors."
)

_RNG = random.SystemRandom()


class QuizError(RuntimeError):
    """One Open Trivia DB request or argument that could not be answered."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        status: int | None = None,
        response_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.response_code = response_code


# ── settings ───────────────────────────────────────────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _setting_int(services: Services, key: str, default: int, low: int, high: int) -> int:
    raw = _setting(services, key, default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = int(default)
    return max(low, min(high, value))


def request_timeout(services: Services) -> int:
    """Per-request timeout in seconds (setting ``request_timeout_seconds``, 5-120)."""
    return _setting_int(
        services,
        "request_timeout_seconds",
        DEFAULT_TIMEOUT_SECONDS,
        MIN_TIMEOUT_SECONDS,
        MAX_TIMEOUT_SECONDS,
    )


def effective_limits(services: Services) -> dict[str, int]:
    """Question-count limits after applying the plugin settings.

    ``max_amount`` is capped at 10 (the plugin's documented ceiling) and
    ``default_amount`` is clamped to 1..max_amount.
    """
    max_amount = _setting_int(services, "max_amount", MAX_AMOUNT, MIN_AMOUNT, MAX_AMOUNT)
    default_amount = _setting_int(
        services, "default_amount", DEFAULT_AMOUNT, MIN_AMOUNT, max_amount
    )
    return {
        "min_amount": MIN_AMOUNT,
        "default_amount": default_amount,
        "max_amount": max_amount,
    }


# ── helpers ────────────────────────────────────────────────────────────────────


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _clean_text(value: Any, limit: int = 2000) -> str:
    """Decode Open Trivia DB's default HTML entities and tidy whitespace."""
    if value is None:
        return ""
    return _clip(html.unescape(str(value)), limit)


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _error_detail(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text, 300)
    if isinstance(data, dict):
        for key in ("error", "message", "msg", "detail", "reason"):
            value = data.get(key)
            if isinstance(value, dict):
                value = value.get("message") or value.get("code")
            if value:
                return _clip(value, 300)
    return _clip(text, 300)


# ── HTTP ───────────────────────────────────────────────────────────────────────


def fetch_json(url: str, *, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Send one HTTPS GET request and return parsed JSON, or raise :class:`QuizError`."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise QuizError("Refusing a request that is not HTTPS.", reason="invalid_url")
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(4096)
        except Exception:
            error_raw = b""
        status = int(exc.code)
        detail = _error_detail(error_raw)
        if status == 429:
            raise QuizError(
                "Open Trivia DB rate limit reached (HTTP 429): each IP may make about "
                "one request every 5 seconds; wait a few seconds and retry.",
                reason="rate_limited",
                status=status,
            ) from exc
        suffix = f": {detail}" if detail else ""
        raise QuizError(
            f"Open Trivia DB request failed (HTTP {status}){suffix}.",
            reason="http_error",
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = _clip(getattr(exc, "reason", exc) or type(exc).__name__, 300)
        raise QuizError(
            f"Open Trivia DB request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise QuizError(
            "Open Trivia DB response exceeded the size cap.",
            reason="response_too_large",
        )
    if not raw.strip():
        raise QuizError("Open Trivia DB returned an empty response.", reason="empty_response")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise QuizError(
            "Open Trivia DB returned invalid JSON.", reason="invalid_response"
        ) from exc


# ── validation ─────────────────────────────────────────────────────────────────


def _validate_amount(amount: Any, limits: Mapping[str, int]) -> int:
    if amount is None:
        return int(limits["default_amount"])
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise QuizError(
            f"amount must be an integer between {limits['min_amount']} and "
            f"{limits['max_amount']}.",
            reason="invalid_amount",
        )
    if amount < limits["min_amount"] or amount > limits["max_amount"]:
        raise QuizError(
            f"amount must be between {limits['min_amount']} and {limits['max_amount']} "
            f"(default {limits['default_amount']}).",
            reason="invalid_amount",
        )
    return amount


def _validate_category_id(category_id: Any) -> int | None:
    if category_id is None:
        return None
    if isinstance(category_id, bool) or not isinstance(category_id, int):
        raise QuizError(
            "category_id must be a positive integer (run quiz_categories for ids).",
            reason="invalid_category",
        )
    if category_id < 1:
        raise QuizError(
            "category_id must be a positive integer (run quiz_categories for ids).",
            reason="invalid_category",
        )
    return category_id


def _validate_difficulty(difficulty: Any) -> str | None:
    if difficulty is None:
        return None
    if not isinstance(difficulty, str):
        raise QuizError("difficulty must be easy, medium or hard.", reason="invalid_difficulty")
    text = difficulty.strip().lower()
    if text in ("", "any"):
        return None
    if text not in DIFFICULTIES:
        raise QuizError(
            "difficulty must be easy, medium or hard (omit for any).",
            reason="invalid_difficulty",
        )
    return text


def _validate_type(question_type: Any) -> str:
    if question_type is None:
        return DEFAULT_TYPE
    if not isinstance(question_type, str):
        raise QuizError(
            "type must be multiple or boolean (default multiple).", reason="invalid_type"
        )
    text = question_type.strip().lower()
    if text == "":
        return DEFAULT_TYPE
    if text not in QUESTION_TYPES:
        raise QuizError(
            "type must be multiple or boolean (default multiple).", reason="invalid_type"
        )
    return text


def _response_code_error(code: int) -> QuizError:
    if code == 1:
        return QuizError(
            "Open Trivia DB could not return results (response_code 1: no results): not "
            "enough questions match that query. Try a smaller amount, another "
            "difficulty/type, or omit the category.",
            reason="no_results",
            response_code=code,
        )
    if code == 2:
        return QuizError(
            "Open Trivia DB rejected a request parameter (response_code 2: invalid "
            "parameter). Check amount, category_id, difficulty and type.",
            reason="invalid_parameter",
            response_code=code,
        )
    if code == 3:
        return QuizError(
            "Open Trivia DB did not recognise the session token (response_code 3: token "
            "not found). quiz-desk does not use session tokens; retry without one.",
            reason="token_not_found",
            response_code=code,
        )
    if code == 4:
        return QuizError(
            "Open Trivia DB reported an exhausted session token (response_code 4: token "
            "empty). quiz-desk does not use session tokens; retry without one.",
            reason="token_empty",
            response_code=code,
        )
    if code == 5:
        return QuizError(
            "Open Trivia DB rate limit reached (response_code 5: too many requests). "
            "Each IP may call the API about once every 5 seconds; wait a few seconds "
            "and retry.",
            reason="rate_limited",
            response_code=code,
        )
    return QuizError(
        f"Open Trivia DB returned an unexpected response_code {code}.",
        reason="provider_error",
        response_code=code,
    )


def _response_code_from(data: Mapping[str, Any]) -> int:
    code = _as_int(data.get("response_code"))
    if code is None:
        raise QuizError(
            "Open Trivia DB response did not include a numeric response_code.",
            reason="invalid_response",
        )
    if code != 0:
        raise _response_code_error(code)
    return code


# ── status ─────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    """Static description of the source, limits, settings, rate limit and licence."""
    limits = effective_limits(services)
    return {
        "ok": True,
        "provider": PROVIDER,
        "source": BASE_URL,
        "docs": DOCS_URL,
        "endpoints": {
            "questions": QUESTIONS_URL,
            "categories": CATEGORIES_URL,
            "count": COUNT_URL,
        },
        "encoding": (
            "Default HTML entities (decoded with html.unescape); verified live "
            "2027-01-02. Open Trivia DB also documents encode=url3986."
        ),
        "limits": {
            "min_amount": limits["min_amount"],
            "default_amount": limits["default_amount"],
            "max_amount": limits["max_amount"],
            "public_api_max_amount": PUBLIC_API_MAX_AMOUNT,
            "difficulties": list(DIFFICULTIES),
            "types": list(QUESTION_TYPES),
            "default_type": DEFAULT_TYPE,
            "category_id_optional": True,
            "token_sessions_used": False,
            "cached": False,
        },
        "request_timeout_seconds": request_timeout(services),
        "known_categories": {
            "count": KNOWN_CATEGORY_COUNT,
            "id_min": KNOWN_CATEGORY_ID_MIN,
            "id_max": KNOWN_CATEGORY_ID_MAX,
            "verified": CATALOG_VERIFIED,
            "note": (
                "Snapshot of api_category.php on 2027-01-02; call quiz_categories "
                "for the live list."
            ),
        },
        "rate_limit": RATE_LIMIT_NOTE,
        "license": LICENSE_NOTE,
    }


# ── categories ─────────────────────────────────────────────────────────────────


def categories(services: Services) -> dict[str, Any]:
    """Fetch the Open Trivia DB category list as ``{id, name}`` rows."""
    data = fetch_json(CATEGORIES_URL, timeout=request_timeout(services))
    if not isinstance(data, dict):
        raise QuizError(
            "Open Trivia DB returned an unexpected category response.",
            reason="invalid_response",
        )
    raw_rows = data.get("trivia_categories")
    if not isinstance(raw_rows, list):
        raise QuizError(
            "Open Trivia DB response did not include trivia_categories.",
            reason="invalid_response",
        )
    rows: list[dict[str, Any]] = []
    for raw in raw_rows:
        if not isinstance(raw, dict):
            continue
        category_id = _as_int(raw.get("id"))
        name = _clean_text(raw.get("name"), 200)
        if category_id is None or category_id < 1 or not name:
            continue
        rows.append({"id": category_id, "name": name})
    rows.sort(key=lambda row: row["id"])
    return {
        "ok": True,
        "provider": PROVIDER,
        "count": len(rows),
        "categories": rows,
        "note": (
            "Live category list from Open Trivia DB (api_category.php); ids are the "
            "category_id values for quiz_questions. Data is CC BY-SA 4.0 per "
            "opentdb.com (checked 2027-01-02)."
        ),
    }


# ── counts ─────────────────────────────────────────────────────────────────────


def category_count(services: Services, category_id: int | None) -> dict[str, Any]:
    """Fetch question counts for one category from ``api_count.php``."""
    category = _validate_category_id(category_id)
    if category is None:
        raise QuizError(
            "category_id is required (run quiz_categories for ids).",
            reason="invalid_category",
        )
    url = COUNT_URL + "?" + urllib.parse.urlencode({"category": category})
    try:
        data = fetch_json(url, timeout=request_timeout(services))
    except QuizError as exc:
        if exc.reason == "empty_response":
            raise QuizError(
                f"Open Trivia DB returned no question counts for category {category}; "
                "the category id may not exist (run quiz_categories for ids).",
                reason="invalid_response",
            ) from exc
        raise
    if not isinstance(data, dict):
        raise QuizError(
            "Open Trivia DB returned an unexpected count response.",
            reason="invalid_response",
        )
    counts = data.get("category_question_count")
    if not isinstance(counts, dict):
        raise QuizError(
            "Open Trivia DB response did not include category_question_count.",
            reason="invalid_response",
        )

    def _field(key: str) -> int:
        value = _as_int(counts.get(key))
        return value if value is not None and value >= 0 else 0

    return {
        "ok": True,
        "provider": PROVIDER,
        "category_id": category,
        "total": _field("total_question_count"),
        "easy": _field("total_easy_question_count"),
        "medium": _field("total_medium_question_count"),
        "hard": _field("total_hard_question_count"),
        "note": (
            "Counts as reported by Open Trivia DB api_count.php; the user-contributed "
            "question pool changes over time."
        ),
    }


# ── questions ──────────────────────────────────────────────────────────────────


def _shuffled_options(correct: str, incorrect: list[str]) -> list[str]:
    options = [correct, *incorrect]
    _RNG.shuffle(options)
    return options


def questions(
    services: Services,
    amount: int | None = None,
    category_id: int | None = None,
    difficulty: str | None = None,
    question_type: str | None = None,
) -> dict[str, Any]:
    """Fetch trivia questions from ``api.php`` and normalize them."""
    limits = effective_limits(services)
    count = _validate_amount(amount, limits)
    category = _validate_category_id(category_id)
    level = _validate_difficulty(difficulty)
    kind = _validate_type(question_type)
    params: dict[str, str] = {"amount": str(count), "type": kind}
    if category is not None:
        params["category"] = str(category)
    if level is not None:
        params["difficulty"] = level
    url = QUESTIONS_URL + "?" + urllib.parse.urlencode(params)
    data = fetch_json(url, timeout=request_timeout(services))
    if not isinstance(data, dict):
        raise QuizError(
            "Open Trivia DB returned an unexpected questions response.",
            reason="invalid_response",
        )
    _response_code_from(data)
    raw_results = data.get("results")
    if not isinstance(raw_results, list):
        raise QuizError(
            "Open Trivia DB response did not include a results list.",
            reason="invalid_response",
        )
    rows: list[dict[str, Any]] = []
    for raw in raw_results:
        if not isinstance(raw, dict):
            continue
        correct = _clean_text(raw.get("correct_answer"))
        incorrect: list[str] = []
        raw_incorrect = raw.get("incorrect_answers")
        if isinstance(raw_incorrect, list):
            for answer in raw_incorrect:
                if answer is None or isinstance(answer, (dict, list)):
                    continue
                text = _clean_text(answer)
                if text:
                    incorrect.append(text)
        rows.append(
            {
                "question": _clean_text(raw.get("question")),
                "correct_answer": correct,
                "incorrect_answers": incorrect,
                "all_answers": _shuffled_options(correct, incorrect),
                "category": _clean_text(raw.get("category"), 200),
                "difficulty": _clean_text(raw.get("difficulty"), 40),
                "type": _clean_text(raw.get("type"), 40),
            }
        )
    note = QUESTION_NOTE
    if len(rows) < count:
        note = f"Returned {len(rows)} of {count} requested. {note}"
    return {
        "ok": True,
        "provider": PROVIDER,
        "questions": rows,
        "count": len(rows),
        "note": note,
    }
