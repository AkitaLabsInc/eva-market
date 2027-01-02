"""Policy Watch for Eva — Federal Register, Congress.gov and GOV.UK policy search."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import PolicySearchParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "policy"


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="Policy Watch status and sources")
def policy_status(ctx: ToolCall) -> object:
    """Report policy-watch sources, limits and settings.

    Sources: Federal Register documents (keyless), Congress.gov bills (requires a free
    congress_api_key) and GOV.UK search (keyless). Shows whether the Congress.gov key is
    configured and notes that the Congress.gov bills endpoint has no keyword search.
    Returns {ok, plugin, sources, limits, settings}. Makes no network request.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🏛️", summary="Search US and UK policy sources")
def policy_search(ctx: ToolCall, args: PolicySearchParams) -> object:
    """Search Federal Register documents, Congress.gov bills and GOV.UK content by query.

    `sources` is a CSV of federal_register, congress, govuk (aliases fr, uk, all); empty
    means all three. `limit` applies per source and is clamped to 1-100 (default 10).
    Each result has the common shape {source, id, title, date, type, url, summary, meta}:
    Federal Register meta carries agencies; Congress meta carries congress, number,
    bill_type, origin_chamber, latest_action and dates; GOV.UK meta carries organisations
    and document_type. Returns {query, sources_requested, sources_ok, limit_per_source,
    count, results, totals, errors, partial, notes}.

    Congress.gov: a free API key is required for the congress source (setting
    congress_api_key, sent as X-Api-Key). If it is missing and other sources are
    available, congress is skipped and recorded in `errors` with reason missing_api_key
    (partial=true); if congress is the only source (or every source fails), the tool
    returns a ToolError with reason missing_api_key. The Congress.gov /v3/bill endpoint has
    no keyword search: policy-watch fetches the latest 250 bills (API max) and keeps bills
    whose title contains every query word; `notes.congress` states the coverage. A failing
    source does not stop the others; upstream failures are reported per source in `errors`
    (invalid_query, auth, rate_limited, http, network, parse) or raised as ToolError when
    nothing succeeded.
    """
    return _tools.search(ctx.services, args)
