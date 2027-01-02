"""Roku Remote for Eva — registry-only Roku ECP control on the local network.

Tools (toolset ``roku-remote``):
- ``roku_status``   configured count/ids/names, timeout, policy and ECP notes (no network)
- ``roku_devices``  registry list; ``probe=true`` fetches device-info per device
- ``roku_apps``     installed apps for one registry device id
- ``roku_launch``   launch an app by id or case-insensitive name (state-changing)
- ``roku_key``      send an allowlisted remote key press (state-changing)
- ``roku_search``   legacy ECP search request (state-changing; removed in Roku OS 12.0)

CLI: ``eva roku status | devices | apps | launch | key | search``.
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    DeviceParams,
    DevicesParams,
    KeyParams,
    LaunchParams,
    SearchParams,
)

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "roku-remote"


@plugin.tool(toolset=TOOLSET, emoji="📺", summary="Roku Remote status and safety policy")
def roku_status(ctx: ToolCall) -> object:
    """Configured Roku count/ids/names, timeout, guard policy and ECP notes.

    No network request. Returns {ok, plugin, device_count, device_ids, devices,
    invalid_count, config_errors, settings, policy, ecp, config_error?}. Never
    includes hosts. ECP notes cover the Control by mobile apps requirement for
    key presses and the Roku OS 12.0 ECP search sunset.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="List configured Rokus, optionally probe")
def roku_devices(ctx: ToolCall, args: DevicesParams) -> object:
    """List registry entries; with probe=true fetch GET /query/device-info each.

    Arguments: probe (bool, default false). Returns {ok, count, devices: [
    {device_id, name, host, port, url, info?}], invalid?}. Each probe entry is
    normalized device-info ({reachable, friendly_name, model_name, serial_number,
    software_version, power_mode, is_tv, ...}) or {reachable: false, error};
    one failing device does not fail the list.
    """
    return _tools.devices(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🧩", summary="List installed Roku apps")
def roku_apps(ctx: ToolCall, args: DeviceParams) -> object:
    """List installed apps for one registry device id (GET /query/apps XML).

    Returns {ok, device_id, name, count, apps: [{id, name, version, type}],
    skipped}. Malformed app entries are skipped.
    """
    return _tools.apps(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🚀", summary="Launch a Roku app (state-changing)")
def roku_launch(ctx: ToolCall, args: LaunchParams) -> object:
    """State-changing: launch an installed app by app_id or case-insensitive app_name.

    Provide app_id (e.g. '12' or 'dev') OR app_name (e.g. 'Netflix'), not both.
    POST /launch/{appId}. Unknown app names return a ToolError listing similar
    installed apps. Changes what the TV is showing.
    """
    return _tools.launch(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🎮", summary="Send a Roku remote key (state-changing)")
def roku_key(ctx: ToolCall, args: KeyParams) -> object:
    """State-changing: send an allowlisted key press via POST /keypress/{key}.

    Allowed keys: Home, Rev, Fwd, Play, Select, Left, Right, Down, Up, Back,
    InstantReplay, Info, Backspace, Search, Enter, VolumeDown, VolumeUp,
    VolumeMute, PowerOff, ChannelUp, ChannelDown. Roku OS 14.1+ requires
    Settings > System > Advanced system settings > Control by mobile apps to be
    Enabled. PowerOff is disruptive and needs explicit user confirmation.
    """
    return _tools.key(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔍", summary="Roku ECP search (state-changing, legacy)")
def roku_search(ctx: ToolCall, args: SearchParams) -> object:
    """State-changing: legacy ECP search via POST /search?title=..&type=..

    search_type: movie (default), tv-show, person, channel or game. Roku OS 12.0
    removed the ECP search command, so newer devices may reject it with HTTP
    404/410 (returned as an unsupported ToolError). Opens search results on the TV.
    """
    return _tools.search(ctx.services, args)
