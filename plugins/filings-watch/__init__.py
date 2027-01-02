"""Filings Watch for Eva — SEC EDGAR recent filings and company facts."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import FactsParams, RecentParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "filings"


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="Filings Watch status and ticker cache")
def filings_status(ctx: ToolCall) -> object:
    """Report filings-watch source URLs, limits, SEC User-Agent state and ticker cache.

    Shows whether the ticker cache exists (count, fetched_at, TTL) and whether the
    sec_user_agent setting is still the placeholder default. Does not echo the configured
    User-Agent and makes no network request. Returns {ok, plugin, sources, sec_user_agent,
    ticker_cache, limits, settings}.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📄", summary="List recent SEC EDGAR filings for a ticker")
def filings_recent(ctx: ToolCall, args: RecentParams) -> object:
    """List a company's recent SEC EDGAR filings, optionally filtered by form type.

    Resolves `ticker` through SEC's company_tickers.json (cached in the plugin data
    directory for ticker_cache_ttl_hours, default 168) to a zero-padded 10-digit CIK, then
    reads data.sec.gov/submissions/CIK##########.json. `forms` is a CSV of form types
    (e.g. '10-K,10-Q,8-K'); a token also matches amendments like 10-K/A. `limit` is clamped
    to 1-100 (default 10). Each filing: {accession_number, form, filing_date, report_date,
    acceptance_datetime, primary_document, primary_doc_description, items, is_xbrl, url}
    where url is the Archives document link when a primary document exists. Returns
    {source, ticker, cik, company, tickers, forms_filter, limit, total_recent, matched,
    count, truncated, ticker_cache, filings}. Only the `filings.recent` block (about the
    latest 1000 filings) is searched; older filings stored in separate files are not
    fetched. Unknown tickers return ticker_not_found; bad ticker/form input returns
    invalid_arguments.
    """
    return _tools.recent(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Read SEC XBRL company facts for a ticker")
def filings_facts(ctx: ToolCall, args: FactsParams) -> object:
    """Read XBRL company facts from SEC data.sec.gov for a ticker.

    Resolves the ticker to a CIK (ticker map cached) and fetches
    data.sec.gov/api/xbrl/companyfacts/CIK##########.json. With `concept` (case-insensitive
    exact name, searched in us-gaap, ifrs-full then dei, e.g. Revenues or NetIncomeLoss):
    returns {source, ticker, cik, company, ticker_cache, found: true, concept, taxonomy,
    label, description, units, limit, total, count, truncated, facts}; each fact row is
    {unit, start, end, val, accn, fy, fp, form, filed, frame}, newest end date first, up
    to `limit` (clamped 1-100, default 12). If the concept is not found, returns
    found: false with `suggestions` (substring/close matches) instead of an error. Without
    `concept`, returns found: null plus taxonomies counts and up to 200 available concept
    names (us-gaap first). Unknown tickers return ticker_not_found; invalid input returns
    invalid_arguments.
    """
    return _tools.facts(ctx.services, args)
