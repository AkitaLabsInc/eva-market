"""Parliament Desk for Eva — Canadian, UK and US state parliament data.

Tools (toolset ``parliament-desk``):
- ``parliament_status``   sources, coverage, verification notes, settings and limits (no network)
- ``parliament_members``  Canadian MPs (OpenParliament) and UK Commons/Lords members (Hansard)
- ``parliament_bills``    Canadian federal bills (OpenParliament) and US state bills (OpenStates, optional key)
- ``parliament_debates``  Canadian House speeches (OpenParliament) and UK debates (Hansard)
- ``parliament_votes``    Canadian House votes (OpenParliament) and UK divisions (Hansard)

OpenParliament and Hansard are keyless. OpenStates needs a free API key (plugin setting
``openstates_api_key`` or ``OPENSTATES_API_KEY``). HTTPS only, fixed base URLs, timeouts,
4 MB body cap, no redirects, sequential bounded requests; no cache, telemetry or subprocesses.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from .tools import (
    BillsParams,
    DebatesParams,
    MembersParams,
    VotesParams,
    handle_bills,
    handle_debates,
    handle_members,
    handle_status,
    handle_votes,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "parliament-desk"


@plugin.tool(toolset=TOOLSET, emoji="🏛️", summary="Parliament Desk sources, coverage and limits")
def parliament_status(ctx: ToolCall) -> object:
    """Summarize the parliament-desk data sources, coverage and safety limits.

    No network request is made. Returns {ok, plugin, version, sources, coverage, tools,
    settings, limits, notes}. `sources.openparliament` and `sources.hansard` carry verified
    flags and notes from live probes on 2027-01-02; `sources.openstates` reports whether
    the optional API key is configured and where it came from (never the key itself).
    """
    return handle_status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="👥", summary="MPs and members (Canada / UK)")
def parliament_members(ctx: ToolCall, args: MembersParams) -> object:
    """Look up legislators in Canada (House of Commons MPs) or the UK (Commons/Lords).

    `country='ca'` uses OpenParliament's current-MP list. `query` matches names and
    `riding` matches riding or province, both case-insensitive locally over the current
    list (former MPs are not included). `country='uk'` uses Hansard's member search with
    `query` as searchTerm and `house` Commons (default) or Lords; current members are
    searched first, and if no current member matches the query is repeated including
    former members (current=false, house_end_date set). `limit` is 1-25 (default 10).

    Returns {country, source, query, count, matched, truncated, members, fetched_at,
    notes}. Each member is {name, party, riding, province, email, url, source, ...};
    email is null (neither API publishes it here) and UK rows add house, member_id,
    current, house_end_date and constituency_country.
    """
    return handle_members(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📜", summary="Bills (Canada / US states)")
def parliament_bills(ctx: ToolCall, args: BillsParams) -> object:
    """Search bills in Canada (OpenParliament) or US state legislatures (OpenStates v3).

    `country='ca'` (default): without `session`, only bills introduced in the last 730
    days are scanned; pass `session` like '45-1' for a full session. `query` is matched
    locally on English/French title and bill number (the API has no keyword filter).
    Selected bills are enriched from their detail endpoint for short_title, status and
    sponsor. `country='us'` needs the optional OpenStates API key and `jurisdiction`
    (two-letter state code, e.g. 'ca', 'ny', 'tx'); `query` is sent as q=. `country='uk'`
    returns a clear unsupported tool error because Hansard has no bills (bills.parliament.uk
    is link-only). `limit` is 1-25 (default 10).

    Returns {country, source, query, session, count, matched, truncated, bills, fetched_at,
    notes} (plus jurisdiction for US). Each bill is {id, number, title, short_title, status,
    sponsor, introduced, session, url, source, ...}.
    """
    return handle_bills(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🗣️", summary="Debates and speeches (Canada / UK)")
def parliament_debates(ctx: ToolCall, args: DebatesParams) -> object:
    """Recent debates or keyword-matched speeches in Canada or the UK.

    `country='ca'`: reads recent House sitting days from OpenParliament /debates/ and then
    non-procedural speeches from /speeches/?document=<sitting> (committee speeches are not
    included). Speaker, date and excerpt_short come from the speech record. `query` is
    matched locally across up to 5 recent sitting days because the API has no speech
    keyword search. Procedural remarks and very short interjections (under 20 characters)
    are skipped. `country='uk'`: Hansard /search/debates.json for `house` Commons
    (default) or Lords; `query` is sent as searchTerm. Hansard search returns title, date
    and section only — speaker and excerpt_short are null; follow `url` for the debate
    detail JSON. `limit` is 1-25 (default 10).

    Returns {country, source, query, count, matched, truncated, debates, fetched_at,
    notes}. Each row is {date, speaker, topic, excerpt_short, url, source, ...}.
    """
    return handle_debates(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🗳️", summary="Votes and divisions (Canada / UK)")
def parliament_votes(ctx: ToolCall, args: VotesParams) -> object:
    """Recent votes/divisions in Canada (House of Commons) or the UK (Commons/Lords).

    `country='ca'`: OpenParliament /votes/, latest first. `query` is matched locally on
    description/result/bill over the latest 200 votes. `country='uk'`: Hansard
    /search/divisions.json for `house` Commons (default) or Lords; `query` is sent as
    searchTerm. `limit` is 1-20 (default 10).

    Returns {country, source, query, count, matched, truncated, votes, fetched_at, notes}.
    Each vote is {date, subject, result, votes_for, votes_against, url, source, ...}.
    For UK rows `result` is the Hansard text after the vote when supplied, otherwise it is
    derived from AyesCount/NoesCount and `result_derived` is true; `passed` is derived.
    """
    return handle_votes(ctx.services, args)


__all__ = [
    "BillsParams",
    "DebatesParams",
    "MembersParams",
    "TOOLSET",
    "VotesParams",
    "parliament_bills",
    "parliament_debates",
    "parliament_members",
    "parliament_status",
    "parliament_votes",
    "plugin",
]
