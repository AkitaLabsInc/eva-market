"""Car Owner Desk for Eva — ownership helpers with verified links and honest gaps.

Tools (toolset ``owner``):
- ``owner_status``         verified sources, coverage, free-API gaps and disclaimers (no network)
- ``owner_history_links``  vehicle-history report links (CARFAX, NMVTIS, UVIP, ICBC, NICB, NHTSA)
- ``owner_insurance``      regulator/industry links and a rate-factor checklist by region
- ``owner_rentals``        rental search links and a booking checklist (optional KAYAK pre-fill)
- ``owner_roadside``       verified CAA and AAA links/phone numbers by region
- ``owner_forums``         curated owner forums plus make-specific Reddit search links

CLI: ``eva owner status | history-links | insurance | rentals | roadside | forums``.
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    ForumsParams,
    HistoryParams,
    InsuranceParams,
    RentalsParams,
    RoadsideParams,
)

plugin = Plugin()
TOOLSET = "owner"


@plugin.tool(toolset=TOOLSET, emoji="🚗", summary="Car ownership sources, gaps and caveats")
def owner_status(ctx: ToolCall) -> object:
    """Report car-ownership sources, coverage, free-API gaps and disclaimers.

    No network request. Returns {ok, plugin, version, toolset, verified_on,
    network, tools, sources, coverage, free_apis, gaps, caveats, disclaimers,
    notes}. Honest gaps: no free API was verified for full vehicle-history
    reports (CARFAX/CARFAX Canada, NMVTIS providers, Ontario UVIP and ICBC
    reports are paid or provider-based), insurance quotes, rental prices or
    roadside dispatch. Free but limited: NICB VINCheck (US theft/salvage) and
    NHTSA vPIC (VIN decode only). Nothing here is legal, insurance, financial
    or safety advice; all owner tools are static and make no network requests.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📄", summary="Vehicle history report links and VIN check")
def owner_history_links(ctx: ToolCall, args: HistoryParams) -> object:
    """Return vehicle-history report service links; optional VIN format check.

    `vin` is optional: when supplied it is stripped of whitespace, uppercased
    and validated as 17 characters from A-Z (excluding I, O, Q) and 0-9; an
    invalid VIN returns ToolError `invalid_vin`. Returns {ok, vin, vin_valid,
    count, links: [{service, url, note}], no_free_history_api, notes, caveats,
    retrieved_at}. Links cover CARFAX Canada (English and French), CARFAX US,
    NMVTIS Consumer Access (US), Ontario UVIP ($20), ICBC vehicle history (BC),
    NICB VINCheck (free, limited) and the NHTSA vPIC decoder (free, decode
    only). No free API for full history reports was verified; CARFAX is never
    scraped and no VIN-specific URL patterns are used — enter the VIN on the
    provider's site. VIN validation is format-only.
    """
    return _tools.history_links(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🛡️", summary="Auto insurance regulator links and rate factors")
def owner_insurance(ctx: ToolCall, args: InsuranceParams) -> object:
    """Return auto-insurance regulator/industry links and a factor checklist.

    `region` is required: a Canadian province/territory or US state as a
    2-letter code or name ('ON', 'Ontario', 'CA', 'California'), or 'canada'
    / 'us' for national links. `make`, `model` and `year` (1900-2100) are
    optional and add a vehicle-specific factor. Returns {ok, region, vehicle,
    count, links: [{name, url}], factors, notes, disclaimers, retrieved_at}.
    Verified links include FSRA (ON), ICBC (BC), AIRB (AB), SGI (SK), MPI (MB),
    SAAQ/AMF (QC), NL insurance regulation, IBC (Canada) and the NAIC state
    department directory (US). No quotes are produced and no free quote API was
    verified: premiums come from licensed insurers or brokers. Unrecognized or
    missing region returns ToolError (`invalid_region` / `missing_region`);
    bad year returns `invalid_year`. Not insurance or legal advice.
    """
    return _tools.insurance(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🚙", summary="Rental car search links and booking checklist")
def owner_rentals(ctx: ToolCall, args: RentalsParams) -> object:
    """Return curated rental-car search links and a booking checklist.

    `pickup_location`, `pickup_date` and `dropoff_date` are optional; dates use
    YYYY-MM-DD and dropoff cannot be before pickup (ToolError `invalid_date`
    / `invalid_date_range`). When location and both dates are supplied, the
    KAYAK link is pre-filled as https://www.kayak.com/cars/{location}/{pickup}/
    {dropoff} (verified pattern). Returns {ok, trip, rental_days, count, links:
    [{name, url, note}], checklist, notes, disclaimers, retrieved_at}. Links:
    Expedia.ca, Expedia.com, KAYAK, Costco Travel Canada, CAA member travel,
    CAA South Central Ontario, CAA Atlantic and AAA Travel. No live prices or
    availability are fetched and no price claims are made.
    """
    return _tools.rentals(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🆘", summary="CAA and AAA roadside assistance links and numbers")
def owner_roadside(ctx: ToolCall, args: RoadsideParams) -> object:
    """Return verified CAA/AAA roadside links and phone numbers for a region.

    `region` is optional (province/territory/state code or name, 'canada', or
    'us'); omit to list all providers. Returns {ok, region, count, providers:
    [{name, region, url, phone?, notes}], notes, safety, retrieved_at}. CAA
    National: 1-800-222-4357; CAA Atlantic: +1 800-222-4357; AAA:
    1-800-AAA-HELP (1-800-222-4357); plus CAA South Central Ontario and
    CAA-Quebec links. Phone numbers were read from official sites on
    2027-01-02. Unknown region returns ToolError `invalid_region`. There is no
    dispatch API: nothing is called, no ticket is opened and no location is
    sent. In an emergency call 911 first.
    """
    return _tools.roadside(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="💬", summary="Owner forums and make-specific search links")
def owner_forums(ctx: ToolCall, args: ForumsParams) -> object:
    """Return a curated forum directory plus make/model Reddit search links.

    `make` and `model` are optional. Returns {ok, make, model, count, forums:
    [{name, url, scope}], search_urls, notes, caveats, retrieved_at}. Always
    includes general communities (r/MechanicAdvice, r/AskMechanics, r/Cartalk,
    r/cars, r/whatcarshouldIbuy); a recognised make adds its subreddit and any
    curated independent forum (ToyotaNation, BimmerFest, JeepForum, VW Vortex);
    make/model add a https://www.reddit.com/search/?q=... link. No forum is
    scraped or fetched. Unknown makes still get the Reddit search link plus a
    note; forum posts are anecdotal, not professional advice.
    """
    return _tools.forums(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "ForumsParams",
    "HistoryParams",
    "InsuranceParams",
    "RentalsParams",
    "RoadsideParams",
    "owner_forums",
    "owner_history_links",
    "owner_insurance",
    "owner_rentals",
    "owner_roadside",
    "owner_status",
    "plugin",
]
