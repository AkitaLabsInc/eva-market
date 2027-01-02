"""xkcd comic data for the comics-desk plugin.

Verified live 2027-01-02:

- ``https://xkcd.com/info.0.json`` returned HTTP 200 JSON for the latest comic:
  ``{"num": 3345, "title": "Cover", "safe_title": "Cover", "alt": "...",
  "transcript": "", "img": "https://imgs.xkcd.com/comics/cover.png", "year": "2027",
  "month": "1", "day": "1", "news": "", "link": ""}``.
- ``https://xkcd.com/1/info.0.json`` returned HTTP 200 with ``num: 1``,
  ``title: "Barrel - Part 1"``, year 2006, month 1, day 1, a non-empty ``transcript`` and
  ``img: "https://imgs.xkcd.com/comics/barrel_cropped_(1).jpg"``.
- ``https://xkcd.com/9999999/info.0.json`` and ``https://xkcd.com/404/info.0.json``
  returned HTTP 404 (comic #404 intentionally does not exist).
- ``https://xkcd.com/{num}/`` is the human comic page (HTTP 200 for 3345) and
  ``https://www.explainxkcd.com/wiki/index.php/{num}`` is the community wiki explanation
  (HTTP 200 for 3345).
- ``https://xkcd.com/license.html`` returned HTTP 200 linking to
  ``https://creativecommons.org/licenses/by-nc/2.5/``: xkcd is CC BY-NC 2.5.

xkcd exposes **no search API**: there is only the latest-comic JSON and a per-number JSON
endpoint. Do not invent a keyword/title/transcript search route.

The store accepts an injected ``fetcher(url, headers)`` returning JSON (or decoded payload)
so offline tests never touch the network.
"""
from __future__ import annotations

import json
import re
import secrets
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "EvaComicsDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
VERIFIED_AT = "2027-01-02"
DEFAULT_TIMEOUT = 15
MAX_BODY_BYTES = 2 * 1024 * 1024

XKCD_BASE = "https://xkcd.com"
XKCD_LATEST_URL = f"{XKCD_BASE}/info.0.json"
XKCD_LICENSE_URL = f"{XKCD_BASE}/license.html"
XKCD_LICENSE_LINK = "https://creativecommons.org/licenses/by-nc/2.5/"
EXPLAIN_BASE = "https://www.explainxkcd.com/wiki/index.php"

VERIFIED_LATEST_NUM = 3345
VERIFIED_LATEST_TITLE = "Cover"
VERIFIED_LATEST_DATE = "2027-01-01"

DEFAULTS: dict[str, Any] = {"request_timeout_seconds": DEFAULT_TIMEOUT}

ATTRIBUTION = {
    "work": "xkcd",
    "author": "Randall Munroe",
    "license": "CC BY-NC 2.5",
    "license_url": XKCD_LICENSE_URL,
    "license_deed": XKCD_LICENSE_LINK,
    "text": (
        "xkcd by Randall Munroe is licensed CC BY-NC 2.5 (Attribution-NonCommercial): "
        "credit xkcd and link to https://xkcd.com/; do not use commercially without permission."
    ),
}

CAVEATS = [
    (
        "No search API: xkcd publishes only the latest comic at "
        "https://xkcd.com/info.0.json and one JSON file per number at "
        "https://xkcd.com/{num}/info.0.json. There is no keyword, title or transcript search "
        "endpoint — search locally over comics you have fetched instead of implying one exists."
    ),
    (
        "Attribution and noncommercial use: xkcd is by Randall Munroe under CC BY-NC 2.5 "
        "(https://xkcd.com/license.html). Credit 'xkcd' and link to https://xkcd.com/ when "
        "reproducing comics, images, alt text or transcripts; commercial use needs permission."
    ),
    (
        "alt is part of the joke; present it alongside the title/image when sharing a comic."
    ),
    (
        "transcript is optional: many comics return an empty string (the latest comic on "
        "2027-01-02 did) and some older ones carry user-written text. Treat it as supplied "
        "metadata, not guaranteed or official."
    ),
    (
        "Comic numbers run from 1 to the current latest, but not every number exists — #404 "
        "is intentionally missing and returns HTTP 404. A 404 from comics_get is reported as "
        "ToolError reason not_found."
    ),
    (
        "explain_url points to explain xkcd (a community wiki), not an official xkcd page; it "
        "may lag or be missing for new or obscure comics."
    ),
    (
        "Live-fetched with no cache: results reflect xkcd at call time, and this plugin is "
        "not affiliated with or endorsed by xkcd or Randall Munroe."
    ),
]


class ComicsError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _text(value: Any) -> str | None:
    """Strip outer whitespace but keep internal newlines (alt/transcript formatting)."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number >= 1 else None


def _date_from(raw: dict[str, Any]) -> str | None:
    year = _positive_int(raw.get("year"))
    month = _positive_int(raw.get("month"))
    day = _positive_int(raw.get("day"))
    # _positive_int rejects 0; year/month/day are 1-based except no zero exists anyway.
    if year is None or month is None or day is None:
        return None
    if year < 1000 or month > 12 or day > 31:
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def _normalize_comic(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ComicsError("xkcd returned an unexpected response (expected a JSON object).", reason="bad_upstream_response")
    num = _positive_int(raw.get("num"))
    if num is None:
        raise ComicsError("xkcd response is missing a valid comic number.", reason="bad_upstream_response")
    title = _clean(raw.get("title")) or _clean(raw.get("safe_title"))
    if not title:
        raise ComicsError(f"xkcd comic #{num} is missing a title.", reason="bad_upstream_response")
    img = _clean(raw.get("img"))
    alt = _text(raw.get("alt")) or ""
    item: dict[str, Any] = {
        "num": num,
        "title": title,
        "date": _date_from(raw),
        "alt": alt,
        "img": img,
        "url": f"{XKCD_BASE}/{num}/",
        "explain_url": f"{EXPLAIN_BASE}/{num}",
    }
    transcript = _text(raw.get("transcript"))
    if transcript:
        item["transcript"] = transcript
    news = _text(raw.get("news"))
    if news:
        item["news"] = news
    link = _text(raw.get("link"))
    if link:
        item["link"] = link
    return item


class ComicsStore:
    def __init__(
        self,
        services: Any,
        *,
        fetcher: Callable[[str, dict[str, str]], Any] | None = None,
        picker: Callable[[int], Any] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._picker = picker
        self._clock = clock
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

    def _timeout(self) -> float:
        raw = self._settings.get("request_timeout_seconds", DEFAULT_TIMEOUT)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = DEFAULT_TIMEOUT
        return float(max(1, min(120, value)))

    def _settings_view(self) -> dict[str, Any]:
        return {"request_timeout_seconds": int(self._timeout())}

    # -- HTTP -----------------------------------------------------------------

    def _get_json(self, source: str, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except ComicsError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise ComicsError(
                    f"{source}: request failed ({type(exc).__name__}).", reason="network"
                ) from exc
            if isinstance(payload, (bytes, bytearray, str)):
                try:
                    text = (
                        payload.decode("utf-8", "replace")
                        if isinstance(payload, (bytes, bytearray))
                        else payload
                    )
                    return json.loads(text)
                except (ValueError, TypeError) as exc:
                    raise ComicsError(
                        f"{source}: response was not valid JSON.",
                        reason="bad_upstream_response",
                    ) from exc
            return payload
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise ComicsError(f"{source}: response too large.", reason="too_large")
                return json.loads(body.decode("utf-8", "replace"))
        except ComicsError:
            raise
        except urllib.error.HTTPError as exc:
            if int(exc.code) == 404:
                raise ComicsError(f"{source}: HTTP 404 (not found).", reason="not_found") from exc
            raise ComicsError(f"{source}: HTTP {int(exc.code)}.", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ComicsError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise ComicsError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "comics-desk",
            "version": VERSION,
            "verified_at": VERIFIED_AT,
            "checked_at": iso_utc(self._clock()),
            "latest_verified_num": VERIFIED_LATEST_NUM,
            "latest_verified": {
                "num": VERIFIED_LATEST_NUM,
                "title": VERIFIED_LATEST_TITLE,
                "date": VERIFIED_LATEST_DATE,
                "url": f"{XKCD_BASE}/{VERIFIED_LATEST_NUM}/",
                "explain_url": f"{EXPLAIN_BASE}/{VERIFIED_LATEST_NUM}",
            },
            "coverage": (
                f"xkcd comics numbered 1..latest (latest verified {VERIFIED_LATEST_NUM} on "
                f"{VERIFIED_AT}); some numbers are missing (e.g. 404)."
            ),
            "limits": {
                "search_supported": False,
                "min_num": 1,
                "latest_verified_num": VERIFIED_LATEST_NUM,
                "request_timeout_seconds": int(self._timeout()),
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "attribution": dict(ATTRIBUTION),
            "license": ATTRIBUTION["license"],
            "sources": {
                "xkcd": {
                    "label": "xkcd by Randall Munroe",
                    "status": "verified",
                    "endpoint": XKCD_LATEST_URL,
                    "comic_endpoint": f"{XKCD_BASE}/{{num}}/info.0.json",
                    "comic_page": f"{XKCD_BASE}/{{num}}/",
                    "explain_endpoint": f"{EXPLAIN_BASE}/{{num}}",
                    "license_url": XKCD_LICENSE_URL,
                    "verified_at": VERIFIED_AT,
                    "fields": [
                        "num",
                        "title",
                        "safe_title",
                        "alt",
                        "transcript",
                        "img",
                        "year",
                        "month",
                        "day",
                        "news",
                        "link",
                    ],
                    "notes": (
                        "Live-checked 2027-01-02: https://xkcd.com/info.0.json returned HTTP "
                        "200 with num 3345, title/safe_title 'Cover', year 2027, month 1, day "
                        "1, transcript '' and img "
                        "https://imgs.xkcd.com/comics/cover.png. "
                        "https://xkcd.com/1/info.0.json returned HTTP 200 with num 1, "
                        "title 'Barrel - Part 1', year 2006, month 1, day 1, a non-empty "
                        "transcript and img "
                        "https://imgs.xkcd.com/comics/barrel_cropped_(1).jpg. "
                        "https://xkcd.com/9999999/info.0.json and "
                        "https://xkcd.com/404/info.0.json returned HTTP 404. "
                        "https://xkcd.com/3345/ and "
                        "https://www.explainxkcd.com/wiki/index.php/3345 returned HTTP 200. "
                        "https://xkcd.com/license.html returned HTTP 200 and links to "
                        "https://creativecommons.org/licenses/by-nc/2.5/. xkcd publishes no "
                        "search API: only the latest JSON and per-number JSON files exist."
                    ),
                },
            },
            "settings": self._settings_view(),
            "caveats": list(CAVEATS),
            "notes": list(CAVEATS),
        }

    # -- comics ---------------------------------------------------------------

    def latest(self) -> dict[str, Any]:
        raw = self._get_json("xkcd", XKCD_LATEST_URL)
        item = _normalize_comic(raw)
        return {
            "ok": True,
            "source": "xkcd",
            "fetched_at": iso_utc(self._clock()),
            "latest": True,
            **item,
        }

    def get(self, num: Any) -> dict[str, Any]:
        number = _positive_int(num)
        if number is None:
            raise ComicsError("Comic number must be a positive integer (1 or greater).", reason="invalid_num")
        try:
            raw = self._get_json("xkcd", f"{XKCD_BASE}/{number}/info.0.json")
        except ComicsError as exc:
            if exc.reason == "not_found":
                raise ComicsError(
                    f"xkcd comic #{number} was not found (HTTP 404). Comic numbers start at "
                    "1 and not every number exists (for example #404); call comics_latest "
                    "for the current maximum.",
                    reason="not_found",
                ) from exc
            raise
        item = _normalize_comic(raw)
        if item["num"] != number:
            raise ComicsError(
                f"xkcd returned comic #{item['num']} when #{number} was requested.",
                reason="bad_upstream_response",
            )
        return {
            "ok": True,
            "source": "xkcd",
            "fetched_at": iso_utc(self._clock()),
            **item,
        }

    def random(self) -> dict[str, Any]:
        latest = self.latest()
        latest_num = latest["num"]
        tried: set[int] = set()
        for _attempt in range(3):
            if self._picker is not None:
                picked = self._picker(latest_num)
            else:
                picked = secrets.randbelow(latest_num) + 1
            number = _positive_int(picked)
            if number is None or number > latest_num:
                raise ComicsError(
                    f"Random picker returned {picked!r}, outside 1..{latest_num}.",
                    reason="error",
                )
            if number in tried:
                # Re-pick deterministically among untried numbers so a stuck picker cannot
                # loop on a known-missing comic.
                number = next(
                    (candidate for candidate in range(1, latest_num + 1) if candidate not in tried),
                    None,
                )
                if number is None:
                    break
            tried.add(number)
            try:
                item = self.get(number)
            except ComicsError as exc:
                if exc.reason == "not_found":
                    continue
                raise
            return {
                **item,
                "random": True,
                "latest_num": latest_num,
            }
        raise ComicsError(
            f"Could not fetch a random xkcd comic in 3 tries (latest #{latest_num}).",
            reason="not_found",
        )
