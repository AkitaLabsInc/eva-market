"""CLI for ``eva kodi status|devices|now-playing|control|search|play``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    CONTROL_ACTIONS,
    DEFAULT_SEARCH_LIMIT,
    PLAY_MEDIA_TYPES,
    SEARCH_LIBRARIES,
    KodiError,
    KodiStore,
)

ROOT_HELP = (
    "Usage: eva kodi status [--json]\n"
    "       eva kodi devices [--probe] [--json]\n"
    "       eva kodi now-playing DEVICE_ID [--json]\n"
    "       eva kodi control DEVICE_ID ACTION [--volume 0-100] [--json]\n"
    "       eva kodi search DEVICE_ID QUERY [--library all|movies|tvshows|music] [--limit N] [--json]\n"
    "       eva kodi play DEVICE_ID movie|episode|song|album (--item-id ID | --query TEXT) [--json]\n"
    "\n"
    "  status        Configured Kodi count/ids/names, timeout and safety policy (no network)\n"
    "  devices       List registry entries; --probe pings each Kodi (JSONRPC.Ping)\n"
    "  now-playing   Active players with item details, plus volume and mute state\n"
    "  control       Playback/volume control (state-changing): play, pause, toggle, stop,\n"
    "                next, previous, volume_up, volume_down, mute, set_volume (needs --volume)\n"
    "  search        Search the library: movies, tvshows (episodes), music (songs+albums), all\n"
    "  play          Play a library item by id from kodi_search or resolve a title with\n"
    "                --query (state-changing; confirm disruptive playback first)\n"
    "\n"
    "Kodi devices are configured in plugins.entries.kodi-desk.settings.devices as a JSON\n"
    "array; only private/local IPv4 or .localhost/.local hosts are accepted and tools\n"
    "address devices by id only. Kodi's web server must be enabled (Settings > Services >\n"
    "Control > Allow remote control via HTTP, default port 8080, endpoint /jsonrpc);\n"
    "optional username/password use HTTP Basic auth.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: BaseException) -> CliResult:
    return CliResult(f"✗ Kodi Desk {what} failed ({type(exc).__name__}).", 1)


def _format_duration(seconds: Any) -> str | None:
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 0:
        return None
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _volume_text(state: Mapping[str, Any]) -> str:
    volume = state.get("volume")
    text = f"volume {volume}%" if volume is not None else "volume ?"
    if state.get("muted"):
        text += " (muted)"
    return text


def _format_item(item: Mapping[str, Any]) -> str:
    title = item.get("title") or "unknown title"
    showtitle = item.get("showtitle")
    head = f"{showtitle} — {title}" if showtitle and showtitle != title else str(title)
    bits = [head]
    artists = item.get("artist")
    if isinstance(artists, list) and artists:
        bits.append("/".join(str(artist) for artist in artists))
    if item.get("album"):
        bits.append(str(item["album"]))
    duration = _format_duration(item.get("duration"))
    if duration:
        bits.append(duration)
    return " · ".join(bits)


def _format_players(state: Mapping[str, Any]) -> str:
    players = state.get("players") or []
    if not players:
        return "nothing playing"
    parts: list[str] = []
    for player in players:
        item = player.get("item") if isinstance(player.get("item"), dict) else {}
        parts.append(
            f"{player.get('type')} player {player.get('playerid')}: {_format_item(item)}"
        )
    return "; ".join(parts)


def _format_status(result: Mapping[str, Any]) -> str:
    ids = ", ".join(result.get("device_ids") or []) or "none"
    settings = result.get("settings") or {}
    kodi = result.get("kodi") or {}
    lines = [
        f"Kodi Desk: {result.get('device_count', 0)} device(s) [{ids}] · "
        f"timeout {settings.get('request_timeout_seconds')}s · "
        f"port {kodi.get('default_port', 8080)} · "
        f"invalid {result.get('invalid_count', 0)}"
    ]
    for device in result.get("devices") or []:
        lines.append(f"  {device.get('device_id')} — {device.get('name')}")
    policy = result.get("policy") or {}
    lines.append(
        "Policy: registry-only ids · private/local hosts only "
        f"({', '.join(policy.get('allowed_hostnames') or [])}) · "
        f"{policy.get('transport', 'http on private/local LAN only')} · "
        f"{policy.get('redirects', 'refused')} redirects · credentials never echoed"
    )
    http_note = kodi.get("http_control")
    if http_note:
        lines.append(f"Kodi: {http_note}")
    if result.get("config_error"):
        lines.append(f"Config error: {result['config_error']}")
    for error in result.get("config_errors") or []:
        label = error.get("id") or f"#{error.get('index')}"
        lines.append(f"  invalid {label}: {error.get('error')}")
    return "\n".join(lines)


def _format_devices(result: Mapping[str, Any], probe: bool) -> str:
    rows = result.get("devices") or []
    lines = [f"Kodi devices: {result.get('count', 0)}"]
    for row in rows:
        line = (
            f"  {row.get('device_id')} {row.get('name')} — "
            f"{row.get('url') or row.get('host')}"
        )
        if row.get("has_credentials"):
            line += " (credentials)"
        if probe:
            info = row.get("probe")
            if isinstance(info, dict) and info.get("reachable"):
                line += f" · {info.get('pong') or 'pong'}"
            elif isinstance(info, dict):
                line += f" · unreachable: {info.get('error')}"
            else:
                line += " · unreachable"
        lines.append(line)
    for error in result.get("invalid") or []:
        label = error.get("id") or f"#{error.get('index')}"
        lines.append(f"  invalid {label}: {error.get('error')}")
    return "\n".join(lines)


def _format_now_playing(result: Mapping[str, Any]) -> str:
    bits = [f"✓ {result.get('device_id')} — {result.get('name')}"]
    kodi_name = result.get("kodi_name")
    if kodi_name:
        version = result.get("kodi_version")
        bits.append(f"{kodi_name} {version}" if version else str(kodi_name))
    bits.append(_volume_text(result))
    if result.get("active"):
        bits.append(_format_players(result))
    else:
        bits.append("nothing playing")
    return " · ".join(bits)


def _format_control(result: Mapping[str, Any]) -> str:
    action = result.get("action")
    head = f"✓ {result.get('device_id')} {action}"
    if action in ("play", "pause", "toggle") and isinstance(result.get("playing"), bool):
        head += " (playing)" if result["playing"] else " (paused)"
    elif action in ("volume_up", "volume_down", "set_volume"):
        requested = result.get("requested") or {}
        if requested.get("volume") is not None:
            head += f" → {requested['volume']}%"
    elif action == "mute" and isinstance(result.get("result"), bool):
        head += " → muted" if result["result"] else " → unmuted"
    state = result.get("state")
    if isinstance(state, dict):
        bits = [_volume_text(state)]
        if state.get("active"):
            bits.append(_format_players(state))
        else:
            bits.append("nothing playing")
        head += " · " + " · ".join(bits)
    elif result.get("warning"):
        head += f" · warning: {result['warning']}"
    return head


def _format_search(result: Mapping[str, Any]) -> str:
    rows = result.get("results") or []
    lines = [
        f"Search '{result.get('query')}' in {result.get('library')}: "
        f"{result.get('count', 0)} shown of {result.get('total', 0)} match(es)"
    ]
    for row in rows:
        media = row.get("media")
        if media == "episode":
            title = str(row.get("title"))
            if row.get("showtitle"):
                title = f"{row.get('showtitle')} — {title}"
            detail: list[str] = []
            season, episode = row.get("season"), row.get("episode")
            if isinstance(season, int) and isinstance(episode, int):
                detail.append(f"S{season:02d}E{episode:02d}")
        else:
            title = str(row.get("title"))
            detail = []
            if row.get("artist"):
                detail.append(str(row["artist"]))
            if row.get("album"):
                detail.append(str(row["album"]))
        if row.get("year") is not None:
            detail.append(str(row["year"]))
        if row.get("rating") is not None:
            detail.append(f"rating {row['rating']}")
        detail.append(f"id {row.get('kodi_id')}")
        lines.append(f"  [{media}] {title} — " + " · ".join(detail))
    if result.get("skipped"):
        lines.append(f"  ({result['skipped']} malformed entries skipped)")
    if not rows:
        lines.append("  No matches. Try another query or library.")
    return "\n".join(lines)


def _format_play(result: Mapping[str, Any]) -> str:
    if result.get("title"):
        return (
            f"✓ {result.get('device_id')} play {result.get('media_type')}: "
            f"{result.get('title')} (id {result.get('item_id')})"
        )
    return (
        f"✓ {result.get('device_id')} play {result.get('media_type')} "
        f"id {result.get('item_id')} — sent"
    )


def register(plugin) -> None:
    @plugin.cli_command("kodi", "Kodi Desk — local Kodi JSON-RPC media control")
    def kodi_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "kodi status",
        "Kodi Desk status, settings and safety policy",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def kodi_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = KodiStore(ctx.services).status()
        except KodiError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "kodi devices",
        "List configured Kodi devices, optionally pinging each",
        arguments=(
            CliArgument("--probe", "Send JSONRPC.Ping to each Kodi", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def kodi_devices_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        probe = bool(args.get("probe"))
        try:
            result = KodiStore(ctx.services).devices(probe=probe)
        except KodiError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("device listing", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_devices(result, probe))

    @plugin.cli_command(
        "kodi now-playing",
        "Show active players, item details, volume and mute state",
        arguments=(
            CliArgument("device_id", "Kodi device id from the registry"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def kodi_now_playing_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = KodiStore(ctx.services).now_playing(str(args.get("device_id") or ""))
        except KodiError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("now-playing lookup", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_now_playing(result))

    @plugin.cli_command(
        "kodi control",
        "Control Kodi playback and volume (state-changing)",
        arguments=(
            CliArgument("device_id", "Kodi device id from the registry"),
            CliArgument("action", "Control action", choices=CONTROL_ACTIONS),
            CliArgument("--volume", "Target volume 0-100 (set_volume only)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def kodi_control_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = KodiStore(ctx.services).control(
                str(args.get("device_id") or ""),
                str(args.get("action") or ""),
                args.get("volume"),
            )
        except KodiError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("control action", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_control(result))

    @plugin.cli_command(
        "kodi search",
        "Search the Kodi library (movies, tvshows, music or all)",
        arguments=(
            CliArgument("device_id", "Kodi device id from the registry"),
            CliArgument("query", "Title, artist or album text to search"),
            CliArgument("--library", "Library: all (default), movies, tvshows or music",
                        choices=SEARCH_LIBRARIES),
            CliArgument("--limit", "Max results 1-25 (default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def kodi_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        limit = args.get("limit")
        try:
            result = KodiStore(ctx.services).search(
                str(args.get("device_id") or ""),
                str(args.get("query") or ""),
                library=args.get("library") or "all",
                limit=limit if limit is not None else DEFAULT_SEARCH_LIMIT,
            )
        except KodiError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("library search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "kodi play",
        "Play a Kodi library item by id or resolved title (state-changing)",
        arguments=(
            CliArgument("device_id", "Kodi device id from the registry"),
            CliArgument("media_type", "Media type: movie, episode, song or album",
                        choices=PLAY_MEDIA_TYPES),
            CliArgument("--item-id", "Library id from kodi_search", kind=int),
            CliArgument("--query", "Title to resolve through the library"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def kodi_play_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = KodiStore(ctx.services).play(
                str(args.get("device_id") or ""),
                str(args.get("media_type") or ""),
                item_id=args.get("item_id"),
                query=args.get("query"),
            )
        except KodiError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("playback request", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_play(result))
