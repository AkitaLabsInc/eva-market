"""Thin Spotify Web API helper used by the Spotify tools.

Requests go through Eva's ``OAuthService`` (``services.oauth``): the host owns the sign-in,
stores the grant in the profile, refreshes it under a lock and attaches the bearer token for
``api.spotify.com``. The plugin never sees a token.

This module owns error mapping and id/URI normalization; endpoint paths live with their tool
handlers in ``spotify_tools.py``.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Optional
from urllib.parse import urlencode, urlparse

from hermes_sdk import OAuthError, Services

# The ``oauth:`` client id declared in plugin.yaml.
OAUTH_CLIENT = "spotify"
API_BASE_URL = "https://api.spotify.com/v1"


class SpotifyError(RuntimeError): """Base Spotify tool error."""
class SpotifyAuthRequiredError(SpotifyError): """Raised when the user needs to authenticate with Spotify first."""


class SpotifyAPIError(SpotifyError):
    """Structured Spotify API failure."""

    def __init__(self, message: str, *, status_code: Optional[int] = None, response_body: Optional[str] = None) -> None:
        super().__init__(message)
        self.status_code, self.response_body, self.path = status_code, response_body, None


# Spotify leaves podcast episodes out of playlist and player reads unless the caller asks for them.
WITH_EPISODES = {"additional_types": "track,episode"}
_empty_204 = lambda message: {"status_code": 204, "empty": True, "message": message}


def _url(path: str, params: Optional[dict[str, Any]]) -> str:
    base = f"{API_BASE_URL}{path}"
    cleaned = _strip_none(params)
    if not cleaned:
        return base
    return f"{base}?{urlencode(cleaned, doseq=True)}"


class SpotifyClient:
    """Spotify Web API calls on behalf of the serving profile's Spotify sign-in."""

    def __init__(self, services: Services) -> None:
        self._services = services
        self.services = services

    def request(
        self, method: str, path: str, *, params: Optional[dict[str, Any]] = None, json_body: Optional[dict[str, Any]] = None,
        empty_response: Optional[dict[str, Any]] = None, content: Optional[str] = None, content_type: str = "application/json",
        timeout: float = 30.0,
    ) -> Any:
        """Call the Spotify Web API.

        ``content`` sends a raw body with ``content_type`` instead of a JSON body (the
        playlist-cover endpoint takes base64 JPEG data, not JSON). A rejected grant is refreshed
        and retried once by the host's OAuth service before the response reaches this method.
        """
        url = _url(path, params)
        body: Optional[bytes] = None
        headers: Optional[dict[str, str]] = None
        if content is not None:
            body = content.encode("utf-8")
            headers = {"Content-Type": content_type}
            payload = None
        else:
            payload = _strip_none(json_body) if json_body is not None else None
        try:
            response = self._services.oauth.request(
                OAUTH_CLIENT, method, url, json=payload, content=body, headers=headers, timeout=timeout,
            )
        except OAuthError as exc:
            reason = str(getattr(exc, "reason", "") or "")
            if reason == "sign_in_required" or "sign" in str(exc).lower() or "auth" in str(exc).lower():
                raise SpotifyAuthRequiredError("Spotify is not signed in. Run `eva spotify login`.") from exc
            raise SpotifyAPIError(str(exc) or "Spotify request failed") from exc
        status = int(response.status)
        response_headers = {str(k).lower(): str(v) for k, v in (response.headers or {}).items()}
        text = response.text
        if status == 401:
            raise SpotifyAuthRequiredError("Spotify authentication failed or expired. Run `eva spotify login` again.")
        if status >= 400:
            message = _friendly_spotify_error_message(
                status_code=status, detail=_extract_spotify_error_detail(text),
                path=path, retry_after=response_headers.get("retry-after"),
            )
            error = SpotifyAPIError(message, status_code=status, response_body=text)
            error.path = path
            raise error
        if status == 204 or not response.body:
            return empty_response or {"success": True, "status_code": status, "empty": True}
        if "application/json" in response_headers.get("content-type", ""):
            try:
                return response.json()
            except ValueError:
                return {"success": True, "text": text}
        return {"success": True, "text": text}

    # -- player: reads return an explanatory payload instead of a bare 204 --------

    def get_playback_state(self, *, market: Optional[str] = None) -> Any:
        return self.request("GET", "/me/player", params={"market": market, **WITH_EPISODES}, empty_response=_empty_204(
            "No active Spotify playback session was found. Open Spotify on a device and start playback, or transfer playback to an available device."
        ))

    def get_currently_playing(self, *, market: Optional[str] = None) -> Any:
        return self.request("GET", "/me/player/currently-playing", params={"market": market, **WITH_EPISODES}, empty_response=_empty_204(
            "Spotify is not currently playing anything. Start playback in Spotify and try again."
        ))


def _extract_spotify_error_detail(text: str) -> str:
    """Prefer Spotify's ``{"error": {"message": ...}}`` (or ``{"error": "..."}``) body over raw text."""
    detail = (text or "").strip()
    try:
        import json

        error_obj = json.loads(detail).get("error")
        if isinstance(error_obj, dict):
            detail = str(error_obj.get("message") or detail)
        elif isinstance(error_obj, str):
            detail = error_obj
    except Exception:
        pass
    return detail.strip()


def _friendly_spotify_error_message(*, status_code: int, detail: str, path: str, retry_after: Optional[str]) -> str:
    is_playback_path = path.startswith("/me/player")
    if status_code == 401:
        return "Spotify authentication failed or expired. Run `eva spotify login` again."
    if status_code == 403:
        if is_playback_path:
            return ("Spotify rejected this playback request. Playback control usually requires a Spotify Premium account "
                    "and an active Spotify Connect device.")
        if "scope" in detail.lower() or "permission" in detail.lower():
            return "Spotify rejected the request because the current auth scope is insufficient. Re-run `eva spotify login` to refresh permissions."
        return "Spotify rejected the request. The account may not have permission for this action."
    if status_code == 404:
        return "Spotify could not find an active playback device or player session for this request." if is_playback_path else "Spotify resource not found."
    if status_code == 429:
        return "Spotify rate limit exceeded." + (f" Retry after {retry_after} seconds." if retry_after else "")
    return detail or f"Spotify API request failed with status {status_code}."


_strip_none = lambda payload: {key: value for key, value in (payload or {}).items() if value is not None}


_SPOTIFY_URL_HOSTS = frozenset({"open.spotify.com", "play.spotify.com"})
_SPOTIFY_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _check_type(item_type: str, expected_type: Optional[str]) -> None:
    if expected_type and item_type != expected_type:
        raise SpotifyError(f"Expected a Spotify {expected_type}, got {item_type}.")


def _spotify_url_parts(cleaned: str) -> list[str]:
    """Extract path segments from an open/play.spotify.com URL, stripping any /intl-<locale>/ prefix."""
    try:
        parsed = urlparse(cleaned)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return []
    if parsed.scheme not in {"http", "https"} or host not in _SPOTIFY_URL_HOSTS:
        return []
    parts = [part for part in parsed.path.split("/") if part]
    # Localized web players share /intl-<locale>/<type>/<id> (intl-de, intl-pt-br). Spotify's
    # router accepts any intl-* first segment, so drop it before the positional read.
    if parts and parts[0].startswith("intl-"):
        parts = parts[1:]
    return parts


def _validate_spotify_id(item_id: str) -> str:
    if not _SPOTIFY_ID_RE.fullmatch(item_id):
        raise SpotifyError("Not a valid Spotify id, URI or open.spotify.com URL.")
    return item_id


def normalize_spotify_id(value: str, expected_type: Optional[str] = None) -> str:
    """Accept a bare id, ``spotify:<type>:<id>`` URI, or open.spotify.com URL; return the id."""
    cleaned = (value or "").strip()
    if not cleaned:
        raise SpotifyError("Spotify id/uri/url is required.")
    if cleaned.startswith("spotify:"):
        parts = cleaned.split(":")[1:]
        if len(parts) != 2 or not parts[0]:
            raise SpotifyError("Not a valid Spotify id, URI or open.spotify.com URL.")
        _check_type(parts[0], expected_type)
        return _validate_spotify_id(parts[1])
    url_parts = _spotify_url_parts(cleaned)
    if url_parts:
        if len(url_parts) != 2:
            raise SpotifyError("Not a valid Spotify id, URI or open.spotify.com URL.")
        _check_type(url_parts[0], expected_type)
        return _validate_spotify_id(url_parts[1])
    return _validate_spotify_id(cleaned)


def spotify_uri_type(value: str) -> Optional[str]:
    """Return the item type encoded in a Spotify URI/URL, or None for a bare id.

    Lets a caller derive ``expected_type`` from the input instead of hardcoding
    one type, so a URI keeps the type it came with.
    """
    cleaned = (value or "").strip()
    if cleaned.startswith("spotify:"):
        parts = cleaned.split(":")
        if len(parts) == 3 and parts[1]:
            return parts[1]
    else:
        path_parts = _spotify_url_parts(cleaned)
        if len(path_parts) == 2:
            return path_parts[0]
    return None


def normalize_spotify_uri(value: str, expected_type: Optional[str] = None) -> str:
    """Like normalize_spotify_id but returns a URI; bare ids need *expected_type* to become one."""
    cleaned = (value or "").strip()
    if not cleaned:
        raise SpotifyError("Spotify URI/url/id is required.")
    item_id = normalize_spotify_id(cleaned, expected_type)
    item_type = expected_type or spotify_uri_type(cleaned)
    return f"spotify:{item_type}:{item_id}" if item_type else cleaned


def normalize_spotify_uris(
    values: Iterable[str], expected_type: Optional[str] = None, *, deduplicate: bool = True
) -> list[str]:
    """Normalize each value in order; a playlist or play list keeps its repeats with ``deduplicate=False``."""
    uris = [normalize_spotify_uri(str(value), expected_type) for value in values]
    if deduplicate:
        uris = list(dict.fromkeys(uris))
    if not uris:
        raise SpotifyError("At least one Spotify item is required.")
    return uris
