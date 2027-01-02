"""Elections Desk for Eva — Google Civic Information API v2.

Tools (toolset ``elections-desk``):
- ``elections_status``          source, API key status, availability/deprecation notes and caveats
- ``elections_list``            available elections (limit 1-50)
- ``elections_voter_info``      polling/early/drop-off locations, contests, election officials
- ``elections_representatives`` legacy officials/offices lookup (API turned down 2025-04-30)

All API calls require a Google Civic Information API key from the
``google_civic_api_key`` setting or ``GOOGLE_CIVIC_API_KEY`` environment variable,
sent as the ``key`` query parameter. Keyless requests were verified live on 2027-01-02
to return HTTP 403 "Permission denied on the service."; invalid keys return HTTP 400
API_KEY_INVALID. Read-only HTTPS GETs to www.googleapis.com with fixed endpoints,
timeout and response-size caps; the key is never echoed, logged or included in
errors/source URLs. No telemetry, subprocesses or extra dependencies.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from .tools import (
    ListParams,
    RepresentativesParams,
    VoterInfoParams,
    handle_list,
    handle_representatives,
    handle_status,
    handle_voter_info,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "elections-desk"


@plugin.tool(toolset=TOOLSET, emoji="🗳️", summary="Google Civic API status and deprecation notes")
def elections_status(ctx: ToolCall) -> object:
    """Report elections-desk source details, key readiness, availability and caveats (no network).

    Returns {ok, plugin, source, api_base, endpoints, docs_url, using_api_url, key_configured,
    key_source, key_param, verified_on, verified_notes, availability, limits, canada, caveats,
    notes}. The API key value is never returned; only whether one is configured and where it
    came from. Honest availability notes: the current Google v2 reference lists only electionQuery
    and voterInfoQuery (plus Divisions search); the Representatives API was turned down on
    2025-04-30; no clean keyless Elections Canada JSON API was verified (link-only).
    """
    return handle_status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📅", summary="List available Google Civic elections")
def elections_list(ctx: ToolCall, args: ListParams) -> object:
    """List elections available from Google Civic Information (maximum 50 per call).

    Calls GET https://www.googleapis.com/civicinfo/v2/elections?key=... and returns {ok,
    service:"elections_list", limit, count, total, truncated, elections:[{id, name,
    election_day, ocd_division_id}], source, source_url, notes, disclaimer}. `limit` is 1-50
    (default 20). Election ids are normalized to strings so they can be passed straight to
    elections_voter_info. Without a key this returns a ToolError with details.reason=
    "missing_key"; keyless upstream calls were live-verified to return HTTP 403.
    """
    return handle_list(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📍", summary="Voter information by address")
def elections_voter_info(ctx: ToolCall, args: VoterInfoParams) -> object:
    """Look up polling places, early/mail voting and contests for a U.S. residential address.

    Calls GET https://www.googleapis.com/civicinfo/v2/voterinfo?address=&electionId=&key=.
    `address` is required; `election_id` is optional (from elections_list). Returns {ok,
    service:"voter_info", address, election_id, election, other_elections, normalized_address,
    mail_only, polling_locations, early_vote_sites, drop_off_locations, contests,
    election_officials, voting_links, counts, source, source_url, notes, disclaimer}. Locations
    normalize to {name, address:{formatted,location_name,line1..3,city,state,zip}, polling_hours,
    notes, voter_services, start_date, end_date, latitude, longitude, sources}. Contests include
    candidates and referendum text defensively; election_officials covers state and local
    election administration bodies and their URLs/officials. An empty list may mean Google has
    no data for that address/election, not that no contest or location exists; the official
    local election office prevails. Without an address this returns details.reason=
    "missing_address"; without a key, "missing_key".
    """
    return handle_voter_info(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🏛️", summary="Legacy representatives by address")
def elections_representatives(ctx: ToolCall, args: RepresentativesParams) -> object:
    """Look up elected officials for an address via the legacy Representatives endpoint.

    IMPORTANT: Google turned down the Representatives API (representativeInfoByAddress and
    representativeInfoByDivision) on 2025-04-30; this tool calls the legacy GET
    https://www.googleapis.com/civicinfo/v2/representatives?address=&key= for compatibility and
    reports upstream errors honestly if it is unavailable. Returns {ok, service:"representatives",
    address, normalized_address, count, officials, offices, divisions, counts, source,
    source_url, notes, disclaimer}. Each official has {name, party, phones, urls, emails,
    photo_url, addresses, channels, offices}; offices have {name, division_id, levels, roles,
    official_indices, official_names, sources}. Without an address returns details.reason=
    "missing_address"; without a key, "missing_key".
    """
    return handle_representatives(ctx.services, args)


__all__ = [
    "ListParams",
    "RepresentativesParams",
    "TOOLSET",
    "VoterInfoParams",
    "elections_list",
    "elections_representatives",
    "elections_status",
    "elections_voter_info",
    "plugin",
]
