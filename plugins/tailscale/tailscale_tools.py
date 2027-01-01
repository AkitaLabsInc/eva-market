"""Agent-facing tools for the Tailscale plugin."""

from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from . import tailscale_service as svc
from .tailscale_service import TailscaleError


class DevicesParams(ToolParams):
    online_only: bool = Field(default=False, description="Only devices currently online")
    tag: str = Field(default="", description="Only devices carrying this ACL tag, e.g. tag:server")
    include_self: bool = Field(default=True, description="Include this host (default true)")
    query: str = Field(default="", description="Substring match on hostname, DNS name or IP")


class PingParams(ToolParams):
    target: str = Field(..., description="Peer hostname, MagicDNS name or Tailscale IP to ping")
    count: int | None = Field(default=None, description="Number of pings, 1-100 (default from settings)")
    timeout_seconds: float | None = Field(
        default=None, description="Per-ping timeout in seconds (default from settings)"
    )
    until_direct: bool = Field(
        default=True, description="Stop after the first direct (non-DERP) pong"
    )


class ServeParams(ToolParams):
    action: Literal["status", "serve", "reset"] = Field(
        default="status", description="status (default), serve, or reset"
    )
    target: str = Field(
        default="",
        description="Local target for serve: a port, localhost:port, http://... or unix:/path",
    )
    mode: Literal["https", "http"] | None = Field(
        default=None, description="Serve protocol; defaults to Tailscale's HTTPS 443"
    )
    port: int | None = Field(default=None, description="Port to expose, 1-65535")
    set_path: str = Field(default="", description="Mount path such as /app (optional)")


class UpParams(ToolParams):
    hostname: str | None = Field(default=None, description="Hostname to request (overrides settings)")
    accept_routes: bool | None = Field(
        default=None, description="Accept routes advertised by other nodes"
    )
    exit_node: str | None = Field(
        default=None, description="Exit node to use: hostname, IP or auto:any"
    )
    advertise_exit_node: bool | None = Field(
        default=None, description="Offer this node as an exit node"
    )
    advertise_routes: str | None = Field(
        default=None, description="Comma-separated CIDR routes to advertise (empty string clears)"
    )
    advertise_tags: str | None = Field(
        default=None, description="Comma-separated ACL tags to request (empty string clears)"
    )
    ssh: bool | None = Field(default=None, description="Run the Tailscale SSH server")
    shields_up: bool | None = Field(default=None, description="Refuse incoming connections")
    exit_node_allow_lan_access: bool | None = Field(
        default=None, description="Allow LAN access while using an exit node"
    )
    reset: bool = Field(default=False, description="Reset unspecified settings to their defaults")
    timeout_seconds: float | None = Field(
        default=None, description="How long to wait for Running, 1-300 seconds"
    )


class ExitNodeParams(ToolParams):
    action: Literal["list", "use", "clear"] = Field(
        default="list", description="list (default), use or clear"
    )
    target: str = Field(
        default="", description="Exit node hostname, IP or auto:any (required for use)"
    )
    allow_lan_access: bool | None = Field(
        default=None, description="Allow local LAN access while using the exit node"
    )


class SendParams(ToolParams):
    path: str = Field(..., description="Local file path to send")
    device: str = Field(..., description="Destination Tailscale device hostname or IP")


def _guard(fn) -> Any:
    try:
        return fn()
    except TailscaleError as exc:
        return ToolError(str(exc))
    except Exception as exc:  # pragma: no cover - defensive
        return ToolError(f"tailscale failed: {type(exc).__name__}: {exc}")


def status(services: Services) -> Any:
    return _guard(lambda: svc.status(services))


def devices(services: Services, args: dict) -> Any:
    return _guard(
        lambda: svc.devices(
            services,
            online_only=bool(args.get("online_only")),
            tag=str(args.get("tag") or ""),
            include_self=bool(args.get("include_self", True)),
            query=str(args.get("query") or ""),
        )
    )


def ping(services: Services, args: dict) -> Any:
    return _guard(
        lambda: svc.ping(
            services,
            str(args.get("target") or ""),
            count=args.get("count"),
            timeout_seconds=args.get("timeout_seconds"),
            until_direct=bool(args.get("until_direct", True)),
        )
    )


def serve(services: Services, args: dict) -> Any:
    return _guard(
        lambda: svc.serve(
            services,
            action=str(args.get("action") or "status"),
            target=str(args.get("target") or ""),
            mode=args.get("mode"),
            port=args.get("port"),
            set_path=str(args.get("set_path") or ""),
        )
    )


def up(services: Services, args: dict) -> Any:
    return _guard(
        lambda: svc.up(
            services,
            hostname=args.get("hostname"),
            accept_routes=args.get("accept_routes"),
            exit_node=args.get("exit_node"),
            advertise_exit_node=args.get("advertise_exit_node"),
            advertise_routes=args.get("advertise_routes"),
            advertise_tags=args.get("advertise_tags"),
            ssh=args.get("ssh"),
            shields_up=args.get("shields_up"),
            exit_node_allow_lan_access=args.get("exit_node_allow_lan_access"),
            reset=bool(args.get("reset")),
            timeout_seconds=args.get("timeout_seconds"),
        )
    )


def down(services: Services) -> Any:
    return _guard(lambda: svc.down(services))


def exit_node(services: Services, args: dict) -> Any:
    return _guard(
        lambda: svc.exit_node(
            services,
            action=str(args.get("action") or "list"),
            target=str(args.get("target") or ""),
            allow_lan_access=args.get("allow_lan_access"),
        )
    )


def send(services: Services, args: dict) -> Any:
    return _guard(
        lambda: svc.send(
            services,
            str(args.get("path") or ""),
            str(args.get("device") or ""),
        )
    )
