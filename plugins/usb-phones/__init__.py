"""USB Phones for Eva — list/inspect Android & iOS phones over USB (adb / libimobiledevice)."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import FilesParams, InfoParams, PullParams, ScreenshotParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "usb_phones"


@plugin.tool(toolset=TOOLSET, emoji="📱", summary="List connected USB phones")
def phone_list(ctx: ToolCall) -> object:
    """List USB phones (adb devices -l and/or idevice_id), parsed: serial, platform,
    state (device/unauthorized/offline/listed) and model/product/device where known.
    Degrades to a clear install-hint error when neither adb nor idevice_id is installed."""
    return _tools.list_(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="ℹ️", summary="Phone model and OS version")
def phone_info(ctx: ToolCall, args: InfoParams) -> object:
    """Model/manufacturer/OS version for one connected phone via fixed safe commands
    (Android getprop properties, or iOS ideviceinfo ProductType/ProductVersion)."""
    return _tools.info(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📂", summary="List a folder on the phone")
def phone_files(ctx: ToolCall, args: FilesParams) -> object:
    """List a directory on an Android phone via `adb shell ls` (fixed argv, hard entry cap).
    iOS returns an honest unsupported error — no shell listing exists over usbmuxd."""
    return _tools.files(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⬇️", summary="Pull a file to this host (confirm)")
def phone_pull(ctx: ToolCall, args: PullParams) -> object:
    """Pull a device path to this host with `adb pull`. Requires confirm=true. Local
    destinations must stay inside the plugin data dir / profile home unless the
    allow_external_destinations setting is explicitly enabled."""
    return _tools.pull(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🖼️", summary="Screenshot an Android phone")
def phone_screenshot(ctx: ToolCall, args: ScreenshotParams) -> object:
    """Capture an Android screen with `adb exec-out screencap -p` and save the PNG into
    the plugin data dir. Screenshots are sensitive: only capture on an explicit call.
    iOS is unsupported and returns an honest error."""
    return _tools.screenshot(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Phone tool availability")
def phone_status(ctx: ToolCall) -> object:
    """Availability and versions of adb, idevice_id, ideviceinfo, ifuse, scrcpy, gphoto2
    and mtp-detect on this host, with a per-OS install hint for each missing tool."""
    return _tools.status(ctx.services)
