"""Charity Desk for Eva — keyless US nonprofit lookup via ProPublica Nonprofit Explorer.

Tools (toolset ``charity-desk``):
- ``charity_status``  source, coverage, limits, caveats and verification notes
- ``charity_search``  organization search (name/city, optional state and page)
- ``charity_detail``  one organization's profile and Form 990 filings by EIN

CLI: ``eva charity status | search | detail``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DetailParams, SearchParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "charity-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🤝",
    summary="Show charity desk source, limits and due-diligence caveats",
)
def charity_status(ctx: ToolCall) -> object:
    """Report ProPublica Nonprofit Explorer API v2 endpoints, limits and caveats.

    No network request. Returns {ok, plugin, version, toolset, keyless,
    verified_on, source, endpoints, coverage, limits, timeout_seconds,
    attribution, caveats, notes}. Data comes from IRS filings via ProPublica;
    financial figures are self-reported and this is not legal or tax advice.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search US nonprofits (ProPublica Nonprofit Explorer)",
)
def charity_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search U.S. nonprofits via ProPublica Nonprofit Explorer search.json.

    `query` (required) is name/city/keyword text; optional `state` is a
    2-letter USPS code sent as state[id]; `page` is zero-indexed (ProPublica
    returns 25 rows per page); `limit` (1-25, default 10) trims the returned
    rows. Returns {ok, query, state, page, limit, count, total_results,
    num_pages, cur_page, api_per_page, results, notes, attribution,
    fetched_at}; each result is {ein, name, city, state, ntee_code, url}.
    Search hits carry no financial data — use charity_detail with the EIN.
    """
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📄",
    summary="Fetch a nonprofit's profile and Form 990 filings",
)
def charity_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch one organization's profile and filings by EIN.

    `ein` is 9 digits (optionally XX-XXXXXXX). Returns {ok, ein, name, address,
    city, state, zip, ntee_code, subsection, subsection_code, ruling_date,
    filings, filing_count, filings_with_figures, filings_pdf_only, url, notes,
    attribution, fetched_at}. Each filing is {year, tax_period, form, pdf_url,
    revenue, expenses, assets, liabilities}; figures come from
    filings_with_data and are null for PDF-only filings. An EIN ProPublica
    does not know returns a not_found tool error. Figures are self-reported;
    verify the EIN and official filings before relying on them.
    """
    return _tools.handle_detail(ctx.services, args)


__all__ = [
    "DetailParams",
    "SearchParams",
    "TOOLSET",
    "charity_detail",
    "charity_search",
    "charity_status",
    "plugin",
]
