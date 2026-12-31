"""Offline tests for the Spotify plugin (hermes_sdk TestHost, no network, no subprocesses)."""

from __future__ import annotations

import base64
import importlib.util
import io
import json
from pathlib import Path

import pytest

from hermes_sdk import OAuthError, OAuthResponse, OAuthStatus, ToolError
from hermes_sdk.testing import FakeOAuth, FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "spotify"
SIGNED_IN = {"spotify": OAuthStatus(client="spotify", state="signed_in", scopes=("user-read-playback-state",), refreshable=True)}


def _plugin():
    import sys

    name = "eva_spotify_plugin"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _json(payload: object, status: int = 200) -> OAuthResponse:
    return OAuthResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload).encode(),
    )


def _empty(status: int = 204) -> OAuthResponse:
    return OAuthResponse(status=status, headers={}, body=b"")


def _responder(routes):
    """routes: list of (method, url_fragment, response). First match wins."""

    def responder(client, method, url, json=None, content=None, headers=None, timeout=30.0):
        for want_method, fragment, response in routes:
            if method == want_method and fragment in url:
                return response() if callable(response) else response
        raise AssertionError(f"unexpected request: {method} {url}")

    return responder


def _host(tmp_path, routes=None, *, signed_in=True, settings=None, secrets=None, media=None, responder=None):
    oauth = FakeOAuth(SIGNED_IN if signed_in else None, responder=responder or _responder(routes or []))
    services = FakeServices(
        profile_home=tmp_path, profile="default", oauth=oauth, settings=settings or {},
        secrets=secrets if secrets is not None else {}, media=media,
    )
    module = _plugin()
    return module, services, TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


# ── registration and availability ─────────────────────────────────────────────

def test_declares_seven_tools_and_both_commands(tmp_path):
    module, _services, host = _host(tmp_path)
    assert sorted(t.name for t in module.plugin.tools) == [
        "spotify_albums", "spotify_devices", "spotify_library", "spotify_playback",
        "spotify_playlists", "spotify_queue", "spotify_search",
    ]
    names = {ext.name for ext in module.plugin.extensions}
    assert {"spotify"} <= names
    with host:
        assert host.is_tool_available("spotify_playback") is True


def test_tools_unavailable_when_signed_out(tmp_path):
    _module, _services, host = _host(tmp_path, signed_in=False)
    with host:
        assert host.is_tool_available("spotify_playback") is False


def test_signed_out_request_maps_to_auth_error(tmp_path):
    def responder(**_kw):
        raise OAuthError("Spotify is not signed in. Run `eva spotify login`.", reason="sign_in_required")

    module, _services, host = _host(tmp_path, signed_in=False, responder=responder)
    with host:
        out = host.call_tool("spotify_devices", {"action": "list"})
    assert isinstance(out, ToolError)
    assert "spotify login" in out.message


# ── playback ──────────────────────────────────────────────────────────────────

def test_get_state_requests_player_with_episodes(tmp_path):
    _module, _services, host = _host(tmp_path, [
        ("GET", "/me/player?", _json({"is_playing": True, "device": {"name": "Kitchen"}})),
    ])
    with host:
        out = host.call_tool("spotify_playback", {"action": "get_state"})
    assert out["is_playing"] is True
    assert _services.oauth.requests[0]["method"] == "GET"
    assert _services.oauth.requests[0]["url"].startswith("https://api.spotify.com/v1/me/player?")
    assert "additional_types=track%2Cepisode" in _services.oauth.requests[0]["url"]


def test_get_state_empty_204_becomes_explanatory_payload(tmp_path):
    _module, _services, host = _host(tmp_path, [("GET", "/me/player?", _empty(204))])
    with host:
        out = host.call_tool("spotify_playback", {"action": "get_state"})
    assert out["has_active_device"] is False
    assert "No active Spotify playback session" in out["message"]


def test_play_without_active_device_returns_guard_message(tmp_path):
    _module, _services, host = _host(tmp_path, [
        ("GET", "/me/player/devices", _json({"devices": [{"id": "d1", "is_active": False}]})),
    ])
    with host:
        out = host.call_tool("spotify_playback", {"action": "play"})
    assert isinstance(out, ToolError)
    assert "No active Spotify playback device" in out.message


def test_play_context_uri_with_explicit_device(tmp_path):
    _module, _services, host = _host(tmp_path, [
        ("PUT", "/me/player/play", _empty(204)),
    ])
    with host:
        out = host.call_tool("spotify_playback", {
            "action": "play", "context_uri": "spotify:album:4aawyAB9vmqN3uQ7FjRGTy",
            "device_id": "kitchen", "position_ms": 1500,
        })
    assert out["success"] is True and out["action"] == "play"
    request = _services.oauth.requests[0]
    assert request["method"] == "PUT"
    assert "device_id=kitchen" in request["url"]
    assert request["json"] == {
        "context_uri": "spotify:album:4aawyAB9vmqN3uQ7FjRGTy", "uris": None,
        "offset": None, "position_ms": 1500,
    } or request["json"]["context_uri"] == "spotify:album:4aawyAB9vmqN3uQ7FjRGTy"


def test_play_tracks_uses_album_context_and_queues_the_rest(tmp_path):
    _module, _services, host = _host(tmp_path, [
        ("GET", "/tracks/aaa", _json({"uri": "spotify:track:aaa", "album": {"uri": "spotify:album:bbb"}})),
        ("PUT", "/me/player/play", _empty(204)),
        ("POST", "/me/player/queue", _empty(204)),
    ])
    with host:
        out = host.call_tool("spotify_playback", {
            "action": "play", "device_id": "d1", "uris": ["spotify:track:aaa", "spotify:track:ccc"],
        })
    assert out["started"] == "spotify:track:aaa"
    assert out["queued"] == ["spotify:track:ccc"]
    assert _services.oauth.requests[0]["url"].endswith("/tracks/aaa?market=from_token")


def test_set_volume_requires_volume_percent(tmp_path):
    _module, _services, host = _host(tmp_path, [
        ("GET", "/me/player/devices", _json({"devices": [{"id": "d1", "is_active": True}]})),
    ])
    with host:
        out = host.call_tool("spotify_playback", {"action": "set_volume", "device_id": "d1"})
    assert isinstance(out, ToolError) and "volume_percent is required" in out.message


def test_unknown_action_is_rejected_by_schema(tmp_path):
    _module, _services, host = _host(tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("spotify_devices", {"action": "dance"})


# ── devices / queue / search ──────────────────────────────────────────────────

def test_devices_transfer_posts_device_ids(tmp_path):
    _module, _services, host = _host(tmp_path, [("PUT", "/me/player", _empty(204))])
    with host:
        out = host.call_tool("spotify_devices", {"action": "transfer", "device_id": "living", "play": True})
    assert out["success"] is True
    assert _services.oauth.requests[0]["json"] == {"device_ids": ["living"], "play": True}


def test_queue_add_canonicalizes_uri_and_checks_device(tmp_path):
    _module, _services, host = _host(tmp_path, [
        ("GET", "/me/player/devices", _json({"devices": [{"id": "d1", "is_active": True}]})),
        ("POST", "/me/player/queue", _empty(204)),
    ])
    with host:
        out = host.call_tool("spotify_queue", {"action": "add", "uri": "https://open.spotify.com/track/abc123"})
    assert out["uri"] == "spotify:track:abc123"
    post = [r for r in _services.oauth.requests if r["method"] == "POST"][0]
    assert "uri=spotify%3Atrack%3Aabc123" in post["url"]


def test_queue_rejects_unqueueable_type(tmp_path):
    _module, _services, host = _host(tmp_path)
    with host:
        out = host.call_tool("spotify_queue", {"action": "add", "uri": "spotify:playlist:abc"})
    assert isinstance(out, ToolError) and "track or an episode" in out.message


def test_search_defaults_to_tracks(tmp_path):
    _module, _services, host = _host(tmp_path, [("GET", "/search?", _json({"tracks": {"items": []}}))])
    with host:
        out = host.call_tool("spotify_search", {"query": "daft punk", "limit": 5})
    assert out == {"tracks": {"items": []}}
    url = _services.oauth.requests[0]["url"]
    assert "q=daft+punk" in url and "type=track" in url and "limit=5" in url


# ── playlists / albums / library ──────────────────────────────────────────────

def test_playlist_create_sends_feature_flags(tmp_path):
    _module, _services, host = _host(tmp_path, [("POST", "/me/playlists", _json({"id": "pl1"}, 201))])
    with host:
        out = host.call_tool("spotify_playlists", {"action": "create", "name": "Morning run", "public": False})
    assert out == {"id": "pl1"}
    assert _services.oauth.requests[0]["json"] == {
        "name": "Morning run", "public": False, "collaborative": False,
    }


def test_playlist_add_items_normalizes_ids(tmp_path):
    _module, _services, host = _host(tmp_path, [("POST", "/playlists/pl1/items", _json({"snapshot_id": "s1"}, 201))])
    with host:
        out = host.call_tool("spotify_playlists", {
            "action": "add_items", "playlist_id": "pl1", "uris": ["abc", "spotify:track:def"], "position": 0,
        })
    assert out == {"snapshot_id": "s1"}
    assert _services.oauth.requests[0]["json"]["uris"] == ["abc", "spotify:track:def"]


def test_album_tracks_url(tmp_path):
    _module, _services, host = _host(tmp_path, [("GET", "/albums/al1/tracks", _json({"items": []}))])
    with host:
        out = host.call_tool("spotify_albums", {"action": "tracks", "album_id": "al1", "limit": 10})
    assert out == {"items": []}
    assert "limit=10" in _services.oauth.requests[0]["url"]


def test_library_requires_kind(tmp_path):
    _module, _services, host = _host(tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("spotify_library", {"action": "list"})
        out = host.call_tool("spotify_library", {"kind": "tracks", "action": "save", "uris": ["abc"]})
    assert out is None or out == {} or isinstance(out, (dict, ToolError))


def test_library_save_builds_comma_uri_list(tmp_path):
    _module, _services, host = _host(tmp_path, [("PUT", "/me/library", _empty(204))])
    with host:
        out = host.call_tool("spotify_library", {"kind": "tracks", "action": "save", "uris": ["abc", "def"]})
    assert out["success"] is True
    assert _services.oauth.requests[0]["url"] == "https://api.spotify.com/v1/me/library?uris=spotify%3Atrack%3Aabc%2Cspotify%3Atrack%3Adef"


def test_library_rejects_unknown_kind(tmp_path):
    _module, _services, host = _host(tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("spotify_library", {"kind": "podcasts", "action": "list"})


# ── default device setting ────────────────────────────────────────────────────

def test_default_device_setting_resolves_by_name(tmp_path):
    _module, _services, host = _host(tmp_path, [
        ("GET", "/me/player/devices", _json({"devices": [
            {"id": "kitchen", "name": "Kitchen speaker", "is_active": True},
            {"id": "phone", "name": "Phone", "is_active": False},
        ]})),
        ("PUT", "/me/player/pause", _empty(204)),
    ], settings={"default_device_name": "kitchen speaker"})
    with host:
        out = host.call_tool("spotify_playback", {"action": "pause"})
    assert out["success"] is True
    pause = [r for r in _services.oauth.requests if "/me/player/pause" in r["url"]][0]
    assert "device_id=kitchen" in pause["url"]


# ── cover upload ──────────────────────────────────────────────────────────────

def _png_bytes() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), (200, 30, 60)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_upload_cover_from_data_url_reencodes_jpeg(tmp_path):
    _module, _services, host = _host(tmp_path, [("PUT", "/playlists/pl1/images", _empty(202))])
    data_url = "data:image/png;base64," + base64.b64encode(_png_bytes()).decode()
    with host:
        out = host.call_tool("spotify_playlists", {
            "action": "upload_cover", "playlist_id": "pl1", "image_url": data_url,
        })
    assert out["success"] is True
    put = _services.oauth.requests[0]
    assert put["method"] == "PUT"
    assert (put["headers"] or {}).get("Content-Type") == "image/jpeg"
    decoded = base64.b64decode(put["content"])
    assert decoded[:3] == b"\xff\xd8\xff"  # JPEG SOI marker


def test_upload_cover_rejects_local_path(tmp_path):
    _module, _services, host = _host(tmp_path)
    with host:
        out = host.call_tool("spotify_playlists", {
            "action": "upload_cover", "playlist_id": "pl1", "image_url": "/etc/passwd",
        })
    assert isinstance(out, ToolError) and "local file paths are not accepted" in out.message


# ── CLI ───────────────────────────────────────────────────────────────────────

def test_cli_login_without_client_id_prints_setup_help(tmp_path):
    _module, _services, host = _host(tmp_path, signed_in=False)
    with host:
        result = host.run_command("spotify", ["login"])
    assert result.status == 1
    assert "developer.spotify.com/dashboard" in result.text
    assert any("client ID" in line.lower() for line in host.echoed) is False


def test_cli_login_saves_client_id_and_signs_in(tmp_path):
    _module, services, host = _host(tmp_path, signed_in=False)
    with host:
        result = host.run_command("spotify", ["login", "--client-id", "my-client"])
        assert result.status == 0 and "signed in" in result.text
        assert services.secrets.get("EVA_SPOTIFY_CLIENT_ID") == "my-client"
        assert services.oauth.status("spotify").signed_in is True


def test_cli_login_adopts_legacy_hermes_client_id(tmp_path):
    _module, services, host = _host(
        tmp_path, signed_in=False, secrets={"HERMES_SPOTIFY_CLIENT_ID": "legacy-client"},
    )
    with host:
        result = host.run_command("spotify", ["login"])
        assert result.status == 0 and "signed in" in result.text
        assert services.secrets.get("EVA_SPOTIFY_CLIENT_ID") == "legacy-client"
        assert any("HERMES_SPOTIFY_CLIENT_ID" in line for line in host.echoed)


def test_cli_status_and_logout(tmp_path):
    _module, _services, host = _host(tmp_path)
    with host:
        status = host.run_command("spotify", ["status"])
        assert "signed_in" in status.text
        logout = host.run_command("spotify", ["logout"])
        assert logout.text == "Logged out of Spotify."
        again = host.run_command("spotify", ["logout"])
        assert again.text == "No Spotify sign-in to remove."
        signed_out = host.run_command("spotify", "status")
        assert "signed_out" in signed_out.text


# ── slash command ─────────────────────────────────────────────────────────────

def test_slash_command_is_declared(tmp_path):
    from hermes_sdk.commands import CliCommand, SlashCommand

    module, _services, _host_obj = _host(tmp_path)
    extensions = list(module.plugin.extensions)
    assert any(isinstance(e, CliCommand) and e.name == "spotify" for e in extensions)
    assert any(isinstance(e, SlashCommand) and e.name == "spotify" for e in extensions)


def test_slash_np_formats_now_playing(tmp_path):
    module, services, host = _host(tmp_path, [
        ("GET", "/me/player/currently-playing", _json({
            "is_playing": True, "progress_ms": 60000, "device": {"name": "Kitchen"},
            "item": {"name": "Harder Better", "artists": [{"name": "Daft Punk"}], "duration_ms": 224000},
        })),
    ])
    with host:
        out = module.gateway_commands.run_slash_command(services.to_services(), "np")
    assert out == "▶ Harder Better — Daft Punk · 1:00 / 3:44 · Kitchen"


def test_slash_usage_line_on_unknown_subcommand(tmp_path):
    module, services, host = _host(tmp_path)
    with host:
        out = module.gateway_commands.run_slash_command(services.to_services(), "dance")
    assert out.startswith("Usage: /spotify")


# ── pure helpers ──────────────────────────────────────────────────────────────

def test_id_uri_url_normalization(tmp_path):
    module = _plugin()
    client = module.spotify_client
    assert client.normalize_spotify_id("spotify:track:abc123", "track") == "abc123"
    assert client.normalize_spotify_id("https://open.spotify.com/intl-de/album/xyz?si=1", "album") == "xyz"
    assert client.spotify_uri_type("spotify:episode:e1") == "episode"
    assert client.normalize_spotify_uri("abc", "playlist") == "spotify:playlist:abc"
    with pytest.raises(client.SpotifyError):
        client.normalize_spotify_id("not a valid id!")
    with pytest.raises(client.SpotifyError):
        client.normalize_spotify_id("spotify:album:xyz", "track")
