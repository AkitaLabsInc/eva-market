"""Hospital Compare for Eva — CMS hospital quality and NHS waiting-time data."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import HospitalDetailParams, HospitalSearchParams, HospitalWaitsParams

plugin = Plugin()
TOOLSET = "hospital-compare"


@plugin.tool(toolset=TOOLSET, emoji="🏥", summary="Hospital comparison sources and caveats")
def hospital_status(ctx: ToolCall) -> object:
    """Report verified hospital comparison sources, vintages, limits and disclaimers.

    No network. Returns {ok, plugin, version, keyless, verified_on, sources:
    {cms, nhs_waits, ontario_health, price_transparency}, limits, settings,
    timeout_seconds, cache_ttl_seconds, disclaimers, notes}.

    CMS Provider Data API (dataset Hospital General Information, xubh-q36u) is
    keyless and verified live 2027-01-02 (5,435 hospitals; metadata modified
    2026-10-26). NHS waiting times come from the third-party HospitalWaits
    Public API v1 (Doctor Data Ltd, not affiliated with the NHS), built on
    monthly NHS England RTT statistics through October 2026 — historic medians,
    not live queue times. Ontario Health and CMS price transparency are
    link-only notes (not scraped/fetched). Not medical advice — call 911 (US)
    or 999 (UK); 111 for NHS urgent advice.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search CMS hospitals")
def hospital_search(ctx: ToolCall, args: HospitalSearchParams) -> object:
    """Search US hospitals in CMS Hospital General Information (keyless).

    `query` matches hospital name or city (contains, max 100 chars); `state` is
    an optional two-letter code; at least one of query/state is required;
    `limit` is 1-25 (default 10). Returns {ok, query, state, limit, count,
    total_matches, results, partial, errors, source, dataset, attribution,
    disclaimers, retrieved_at}. Each result is {provider_id, name, address,
    city, state, zip, phone, type, ownership, emergency_services, rating, url}.

    Data is historic and self-reported (CMS dataset metadata modified
    2026-10-26); ratings are 1-5 or null and are not a ranking. Not medical
    advice.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="CMS hospital detail and measure counts")
def hospital_detail(ctx: ToolCall, args: HospitalDetailParams) -> object:
    """Fetch one CMS hospital by 6-digit provider_id (facility_id).

    Invalid ids return ToolError `invalid_provider_id`; unknown ids return
    `not_found`. Returns the search fields plus {county,
    birthing_friendly, rating_footnote, mortality, safety, readmission,
    patient_experience, timely_and_effective_care, source, source_url,
    dataset, disclaimer}. Mortality/safety/readmission groups are
    {group_measure_count, facility_measure_count, better, no_different, worse,
    footnote} — counts of CMS quality measures, not rates; patient experience
    and timely/effective care publish only measure counts and a footnote.

    Dataset vintage is disclosed in `dataset` (Hospital General Information,
    xubh-q36u, metadata modified 2026-10-26). Historic, self-reported data —
    not medical advice.
    """
    return _tools.detail(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⏳", summary="NHS RTT waiting times")
def hospital_waits(ctx: ToolCall, args: HospitalWaitsParams) -> object:
    """Look up NHS England RTT waiting times via the third-party HospitalWaits API.

    Modes: `specialty` alone returns the national ranking sorted by median wait;
    `trust` + `specialty` returns one trust's wait; `query` + `specialty`
    returns waits for matching trusts. With no `specialty`, `trust` or `query`
    returns trust-directory matches only (wait fields null, with a note).
    `limit` is 1-25 (default 25). Returns {ok, mode, specialty, limit, count,
    results, partial, errors, source, attribution, license, last_updated,
    data_note, disclaimers, retrieved_at} plus stats/methodology_note in
    national mode. Each result is {trust, specialty, wait_weeks,
    patients_waiting, period, source}.

    The source is third-party (HospitalWaits / Doctor Data Ltd, not affiliated
    with the NHS) and built on monthly NHS England RTT statistics through
    October 2026 — historic medians, not live queue times. Responses are
    envelope-checked; unavailable or unrecognized responses return ToolError
    `source_unavailable`. Not medical advice — call 999 in an emergency (111
    for urgent NHS advice).
    """
    return _tools.waits(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "HospitalDetailParams",
    "HospitalSearchParams",
    "HospitalWaitsParams",
    "hospital_detail",
    "hospital_search",
    "hospital_status",
    "hospital_waits",
    "plugin",
]
