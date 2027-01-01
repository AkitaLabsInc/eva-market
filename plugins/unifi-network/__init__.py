"""UniFi Network for Eva — read-only insight from a local UniFi Network console.

Every request goes to the official local Integration API
(``https://<console>/proxy/network/integration/v1``) with the ``UNIFI_API_KEY`` secret in an
``X-API-KEY`` header.  Tools (toolset ``unifi``): ``unifi_sites``, ``unifi_devices``,
``unifi_clients``, ``unifi_networks`` and ``unifi_client_lookup``.  CLI:
``eva unifi sites|devices|clients|networks|lookup``.

The plugin is strictly read-only: only HTTPS GETs to the configured console are made, and
the classic cookie/CSRF API is out of scope.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import unifi_tools as _t
from .unifi_cli import register as _register_cli

plugin = Plugin()
_register_cli(plugin)

TOOLSET = "unifi"


@plugin.tool(toolset=TOOLSET, emoji="🗺️", summary="List UniFi sites")
def unifi_sites(ctx: ToolCall) -> object:
    """List the local sites configured on the UniFi Network console.

    Returns ``{sites, count, totalCount, warnings}`` where every site is
    ``{id, internalReference, name}``.  The ``id`` (UUID) and ``internalReference`` are both
    accepted by the other tools' ``site`` argument.  ``warnings`` contains a TLS notice when
    ``verify_tls`` is false.  Missing host/key settings return a tool error naming the setting
    or secret; an invalid API key returns reason ``auth``.  All list pages are followed.
    """
    return _t.sites(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📡", summary="List UniFi devices")
def unifi_devices(ctx: ToolCall, args: _t.SiteParams) -> object:
    """List adopted UniFi devices (gateways, switches, access points) for one site.

    ``site`` is an optional site name, internalReference (e.g. 'default'), or UUID; when
    omitted and the console has exactly one site that site is used, otherwise the error lists
    the available sites.  Returns ``{site, devices, count, totalCount, warnings}`` with each
    device: ``id, name, model, macAddress, ipAddress, state`` (the API enum: ONLINE, OFFLINE,
    PENDING_ADOPTION, UPDATING, GETTING_READY, ADOPTING, DELETING, CONNECTION_INTERRUPTED,
    ISOLATED, U5G_INCORRECT_TOPOLOGY), ``online`` (true when state is ONLINE), ``supported``,
    ``firmwareVersion, firmwareUpdatable, features`` (switching/accessPoint/gateway),
    ``interfaces`` (ports/radios), ``siteId, siteName``.  Paginated pages are followed to the
    last page.  Read-only.
    """
    return _t.devices(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="💻", summary="List connected UniFi clients")
def unifi_clients(ctx: ToolCall, args: _t.SiteParams) -> object:
    """List client devices currently connected to a UniFi site (wired, wireless, VPN, guest).

    This is the live connected-client list, not historical or known-offline clients.  ``site``
    works like in unifi_devices (defaults to the only site; multiple sites need a site given).
    Returns ``{site, clients, count, totalCount, warnings}`` with each client: ``id, name,
    type`` (WIRED, WIRELESS, VPN, TELEPORT), ``ipAddress, macAddress, connectedAt``,
    ``uplinkDeviceId`` (UUID of the device the client connects through), ``access`` (object
    with at least ``type``: DEFAULT or GUEST; GUEST clients also carry ``authorized``),
    ``siteId, siteName``.  Fields an older console omits come back as empty strings.  All
    pages are followed.  Read-only.
    """
    return _t.clients(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="🔀", summary="List UniFi networks")
def unifi_networks(ctx: ToolCall, args: _t.SiteParams) -> object:
    """List the networks (VLANs) configured on a UniFi site.

    Reads the Integration API network overview list (one request per page; no per-network
    detail calls).  ``site`` works like in unifi_devices.  Returns
    ``{site, networks, count, totalCount, warnings}`` with each network: ``id, name, enabled,
    management`` (GATEWAY, SWITCH, or UNMANAGED), ``vlanId``, ``metadata`` (object),
    ``origin`` (metadata.origin, e.g. USER_DEFINED / SYSTEM_DEFINED / ORCHESTRATED),
    ``siteId, siteName`` and, for switch-managed networks, ``deviceId``.  Read-only.
    """
    return _t.networks(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Look up a connected UniFi client")
def unifi_client_lookup(ctx: ToolCall, args: _t.ClientLookupParams) -> object:
    """Find a connected client by name, IP address, MAC address, or client UUID.

    Matching is case-insensitive: exact client id, exact MAC (separators and case ignored,
    e.g. 'AA-BB-CC-DD-EE-01' matches 'aa:bb:cc:dd:ee:01'), exact IP, or name substring.
    Searches every site when ``site`` is omitted, or only the named site when it is given.
    Returns ``{query, matches, count, truncated, warnings}``; each match carries the client
    fields from unifi_clients plus ``matchedBy`` ('id' | 'macAddress' | 'ipAddress' | 'name'),
    and detail fields from the client-details endpoint.  At most 10 matches are returned
    (``truncated: true`` and a warning when more matched).  A client that disconnects between
    the list and the detail request is returned from the list fields with
    ``detailUnavailable: true`` and a warning.  No matches is an empty result, not an error.
    """
    return _t.client_lookup(ctx.services, args.model_dump(exclude_none=True))
