"""Flight Desk for Eva — FlightAware AeroAPI primary and optional Aviationstack fallback."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import BoardParams, DelaysParams, LookupParams

plugin = Plugin()
TOOLSET = "flight-desk"
_cli.register(plugin)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🛰️",
    summary="Flight provider status, keys present and settings",
)
def flight_desk_status(ctx: ToolCall) -> object:
    """Configured flight data providers, key presence and settings (no network).

    Reports whether the FlightAware AeroAPI key and optional Aviationstack key are
    present (and where each came from: setting or environment), the default provider,
    endpoints and limits. Keys are never included. No network request is made.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Look up one flight by ident, registration or fa_flight_id",
)
def flightdesk_lookup(ctx: ToolCall, args: LookupParams) -> object:
    """Look up a flight and return normalized schedule, status, gate and delay fields.

    FlightAware AeroAPI (primary; ``flightaware_api_key`` or FLIGHTAWARE_API_KEY)
    queries GET https://aeroapi.flightaware.com/aeroapi/flights/{ident} with the
    ``x-apikey`` header and selects the in-progress flight or the one scheduled
    nearest to now from the returned list. Optional Aviationstack fallback
    (``aviationstack_api_key`` or AVIATIONSTACK_API_KEY) queries
    https://api.aviationstack.com/v1/flights with ``flight_iata`` or ``flight_icao``.

    Normalized top-level fields: ident, ident_icao, ident_iata, airline,
    flight_number, registration, origin, origin_icao, origin_iata, origin_name,
    destination, destination_icao, destination_iata, destination_name, status,
    scheduled_departure, scheduled_arrival, estimated_departure,
    estimated_arrival, actual_departure, actual_arrival, gate, gate_origin,
    gate_destination, terminal, terminal_origin, terminal_destination,
    delay_minutes (negative means early), departure_delay_minutes,
    arrival_delay_minutes, cancelled, diverted, provider, query, count.

    When both keys are configured and ``provider`` is omitted, a failed AeroAPI
    lookup falls back to Aviationstack and adds fallback_from / fallback_error.
    """
    return _tools.lookup(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🛫",
    summary="Airport arrivals or departures board",
)
def flight_board(ctx: ToolCall, args: BoardParams) -> object:
    """Recent and upcoming flights for an airport (arrivals or departures).

    FlightAware AeroAPI queries GET https://aeroapi.flightaware.com/aeroapi/airports/{id}/flights
    with a start/end window (6 hours back, 18 hours ahead) and reads the direction's
    recent + scheduled arrays (``arrivals`` + ``scheduled_arrivals`` or ``departures``
    + ``scheduled_departures``). Note AeroAPI's ``type`` query parameter is
    General_Aviation|Airline, not a direction, so it is not sent. Optional
    Aviationstack fallback queries /v1/flights with ``arr_iata``/``arr_icao`` or
    ``dep_iata``/``dep_icao`` (live rows only on the free plan).

    Returns {ok, provider, airport, direction, limit, count, matched, window,
    flights}; each row is normalized like flightdesk_lookup plus board_section
    (arrived|departed|scheduled, or live for Aviationstack).
    """
    return _tools.board(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="⏱️",
    summary="Airport-level delay reasons (FlightAware AeroAPI)",
)
def flight_airport_delays(ctx: ToolCall, args: DelaysParams) -> object:
    """Reported airport-level delay reasons from FlightAware AeroAPI.

    Queries GET https://aeroapi.flightaware.com/aeroapi/airports/{id}/delays with
    the ``x-apikey`` header. Requires the FlightAware AeroAPI key; Aviationstack has
    no airport-delay endpoint and returns a ToolError if explicitly requested.
    Individual flights may be delayed without an airport-level delay being reported.

    Returns {ok, provider, airport, category, color, delay_seconds, delay_minutes,
    reasons, note}.
    """
    return _tools.delays(ctx.services, args)


__all__ = [
    "TOOLSET",
    "BoardParams",
    "DelaysParams",
    "LookupParams",
    "flight_airport_delays",
    "flight_board",
    "flight_desk_status",
    "flightdesk_lookup",
    "plugin",
]
