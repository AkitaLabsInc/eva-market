"""Campaign Desk for Eva — US campaign finance data through the OpenFEC API."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import CandidatesParams, CommitteeParams, ContributionsParams

plugin = Plugin()
TOOLSET = "campaign-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗳️",
    summary="OpenFEC endpoint, key status, limits and campaign-finance caveats",
)
def campaign_status(ctx: ToolCall) -> object:
    """OpenFEC API source status, API-key readiness, limits, rate-limit notes and caveats.

    No network. Returns {ok, plugin, version, checked_at, source, verified, verified_at,
    endpoint, endpoints, auth, rate_limit, limits, verification, unverified,
    timeout_seconds, settings, settings_errors, caveats, notes}. `auth` reports whether
    an OpenFEC key is configured (openfec_api_key setting or OPENFEC_API_KEY / FEC_API_KEY
    / OPENSFEC_API_KEY in the profile env; the key itself is never returned) and whether
    the low-limited DEMO_KEY fallback is in use. FEC filings are self-reported and can be
    amended; data are updated nightly; this is civic data, not voting advice.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧑‍💼",
    summary="Search US federal candidates via OpenFEC",
)
def campaign_candidates(ctx: ToolCall, args: CandidatesParams) -> object:
    """Search US federal candidates through GET https://api.open.fec.gov/v1/candidates/.

    Provide at least one of `query` (name text, sent as q), `state` (2-letter USPS code,
    'US' for president), `office` (house, senate or president -> H, S, P) or `cycle`
    (even two-year cycle 1980-2030, e.g. 2024 or 2026). `limit` is 1-20 (default 10).
    Sends per_page, q, state, office, cycle and api_key via urlencode.

    Returns {ok, fetched_at, source, endpoint, query, state, office, cycle, limit,
    retrieved, skipped, count, pagination, candidates, source_url, api_key_source, note,
    caveats}. Each candidate is normalized to {candidate_id, name, party, party_full,
    office, office_full, state, district, cycles, election_years, active_through,
    has_raised_funds, last_file_date, url}; missing values are null. FEC records are
    self-reported and amendable; results are a capped slice, not a ranked list.
    """
    return _tools.candidates(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏛️",
    summary="FEC committees for a candidate, or committee detail with totals",
)
def campaign_committee(ctx: ToolCall, args: CommitteeParams) -> object:
    """Look up FEC committees by candidate or committee id.

    Provide exactly one of `candidate_id` or `committee_id`:
    - candidate_id: GET https://api.open.fec.gov/v1/candidate/{candidate_id}/committees/
      returns {mode:'candidate', candidate_id, committees, totals:null, ...}; each
      committee is {committee_id, name, type, type_code, designation, designation_code,
      candidate_ids, cycles, party, state, url}.
    - committee_id: GET https://api.open.fec.gov/v1/committee/{committee_id}/ returns the
      committee detail (plus treasurer_name, affiliated_committee_name, filing_frequency,
      email). With include_totals=true (default) it also calls
      GET /v1/committee/{committee_id}/totals/ (cycle optional; picks that cycle, or the
      newest row when omitted) and normalizes {cycle, receipts, disbursements,
      cash_on_hand, individual_contributions, coverage_start_date, coverage_end_date}.
      totals_note explains a missing row or skipped lookup.

    Returns {ok, fetched_at, source, mode, candidate_id, committee_id, cycle, limit,
    retrieved, skipped, count, pagination, committees, committee, totals, totals_note,
    source_url, totals_source_url, api_key_source, note, caveats}. Figures are as filed
    for the requested two-year cycle and can be amended later.
    """
    return _tools.committee(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="💵",
    summary="Itemized FEC Schedule A contributions for a committee",
)
def campaign_contributions(ctx: ToolCall, args: ContributionsParams) -> object:
    """Fetch itemized Schedule A receipts for a committee via OpenFEC.

    GET https://api.open.fec.gov/v1/schedules/schedule_a/?committee_id=&
    two_year_transaction_period=&per_page=&api_key= with a required FEC `committee_id`
    (C + 8 digits), `cycle` (even two-year transaction period 1980-2030, default 2026)
    and `limit` 1-25 (default 10).

    Returns {ok, fetched_at, source, endpoint, committee_id, cycle, limit, retrieved,
    skipped, count, pagination, contributions, source_url, api_key_source, note, caveats}.
    Each receipt is normalized to {contributor_name, employer, occupation, amount, date,
    city, state, receipt_type, is_individual, entity_type, amendment_indicator, sub_id}.
    These are itemized receipts only (unitemized small-dollar contributions appear in
    committee totals), self-reported and amendable; pagination.count may be inexact and
    the list is a capped slice in OpenFEC's default order, not a ranked or exhaustive list.
    """
    return _tools.contributions(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "CandidatesParams",
    "CommitteeParams",
    "ContributionsParams",
    "campaign_candidates",
    "campaign_committee",
    "campaign_contributions",
    "campaign_status",
    "plugin",
]
