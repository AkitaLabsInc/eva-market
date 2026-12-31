"""SEC EDGAR for Eva — keyless official US SEC filings, full-text search, XBRL financials and
Form 4 insider trades.

Tools (toolset ``sec_edgar``):
- ``edgar_company``          company profile (ticker/name/CIK → name, SIC, addresses, filing counts)
- ``edgar_filings``          recent filings by form type, with links
- ``edgar_search``           EDGAR full-text search (EFTS) with form/date/company filters
- ``edgar_financials``       XBRL statement metrics (income / balance / cashflow, annual or quarterly)
- ``edgar_concept``          one raw XBRL concept (us-gaap/ifrs-full/dei/... tag)
- ``edgar_document``         filing index listing or filing document text (paged)
- ``edgar_insider_trades``   recent Form 4 ownership filings parsed into trade rows
- ``edgar_filing_changes``   filings filed in the last N days (watch/cron friendly)

CLI: ``eva edgar company|filings|search|financials|insider|document|changes …``.

Data comes from data.sec.gov, www.sec.gov and efts.sec.gov with no API key. The SEC asks for
at most 10 requests/second and a descriptive User-Agent naming an organisation and contact
email: set ``EVA_SEC_USER_AGENT`` (declared optional env) or the ``user_agent`` setting to
something like ``Your Name you@example.com``. Responses are cached as JSON under
``services.data_dir/cache`` (TTLs configurable) and requests are serialised through one
rate limiter.
"""

from __future__ import annotations

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    ChangesParams,
    CompanyParams,
    ConceptParams,
    DocumentParams,
    FilingsParams,
    FinancialsParams,
    InsiderParams,
    SearchParams,
)

plugin = Plugin()

TOOLSET = "sec_edgar"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏛️",
    summary="SEC EDGAR company profile by ticker, name or CIK",
)
def edgar_company(ctx: ToolCall, args: CompanyParams) -> object:
    """Look up an SEC registrant: official name, ticker(s) and exchange(s), CIK, SIC code and
    description, state of incorporation, former names, business address, website, fiscal year
    end, and recent filing counts (last 12 months) with the latest filing date.

    `company` accepts a ticker ('AAPL'), a company name ('Apple Inc'), or a CIK ('320193' or
    '0000320193'). Tickers and names are resolved with the SEC's official company_tickers.json
    index. No API key is needed; responses are cached for 10 minutes (submissions) and 24
    hours (ticker index)."""
    return _tools.handle_company(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📄",
    summary="Recent SEC filings for a company, filtered by form type",
)
def edgar_filings(ctx: ToolCall, args: FilingsParams) -> object:
    """List a company's recent SEC filings from its submissions feed, newest first.

    `forms` filters by form type — one ('10-K'), a comma-separated string ('10-K,10-Q,8-K') or
    a list; omit it for the default 10-K, 10-Q and 8-K. Each row carries form, filed date,
    accession, report period/date, items, primary document and a direct Archives URL. `limit`
    caps the rows (1-200, default 25). Data is the official data.sec.gov submissions JSON
    (cached 10 minutes)."""
    return _tools.handle_filings(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔍",
    summary="Full-text search across SEC EDGAR filings",
)
def edgar_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search the text of EDGAR filings (the SEC's full-text search, EFTS).

    `query` is words, a quoted phrase, or EDGAR Boolean syntax (see the SEC full-text search
    tips); `forms`, `date_from`/`date_to` (YYYY-MM-DD) and `company` (ticker/name/CIK) narrow
    it. Results carry company, CIK, form, filed date, accession, file name, a direct Archives
    URL, the matched text highlights where EFTS provides them, score and total hit count.
    EFTS is an undocumented SEC endpoint: unusual responses are reported honestly. Cached 5
    minutes."""
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧮",
    summary="XBRL financial statement metrics from SEC company facts",
)
def edgar_financials(ctx: ToolCall, args: FinancialsParams) -> object:
    """Get standard statement metrics computed from the SEC's XBRL companyfacts for a filer.

    `statement` is 'income' (revenue, cost of revenue, gross profit, R&D, SG&A, operating
    income, interest, tax, net income, EPS), 'balance' (cash, short/long-term investments,
    receivables, inventory, total assets, debt, liabilities, equity, shares outstanding) or
    'cashflow' (operating/investing/financing cash flow, capex, depreciation, dividends,
    buybacks). `periodic` is 'annual' or 'quarterly'; `limit` caps periods (1-20, default 8).
    Every value cites its XBRL tag, unit, period end and filing date. Company facts are
    cached for 12 hours (big documents)."""
    return _tools.handle_financials(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📊",
    summary="One raw XBRL concept for a company (us-gaap tag)",
)
def edgar_concept(ctx: ToolCall, args: ConceptParams) -> object:
    """Return one XBRL concept's observations for a company from SEC companyconcept
    (e.g. tag='Revenues' or 'NetIncomeLoss', taxonomy='us-gaap').

    Useful when a metric is not in the standard statement map. Values are grouped by unit with
    periods (start/end, value, form, filed, frame). Cached 12 hours."""
    return _tools.handle_concept(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📑",
    summary="Read an SEC filing's text or list its documents",
)
def edgar_document(ctx: ToolCall, args: DocumentParams) -> object:
    """Fetch a filing document's text (HTML cleaned) or list a filing's documents.

    `document` is a URL on www.sec.gov (document or index URL), an accession number
    (0000320193-25-000073 or 000032019325000073) or CIK:ACCESSION. A filing index URL returns
    its document list with sizes and URLs; a document URL returns cleaned text with metadata
    (title, char counts, truncation flag). `max_chars` (500-200000, default 12000) and
    `offset` page through long documents; only the requested window is returned. Documents are
    cached for 1 hour. Redirects are not followed."""
    return _tools.handle_document(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🕵️",
    summary="Recent Form 4 insider trades for a company",
)
def edgar_insider_trades(ctx: ToolCall, args: InsiderParams) -> object:
    """Parse a company's most recent Form 4 ownership filings into trade rows.

    Each Form 4's XML is fetched from the Archives and reduced to reporting owner, relationship
    (officer title, director, 10% owner), transaction date, transaction code, security, shares,
    price, acquired/disposed flag, shares owned after and direct/indirect ownership; forms
    whose XML cannot be read are still listed with an error note. `limit` caps the number of
    Form 4 filings parsed (1-100, default 25). This is informational, not investment advice."""
    return _tools.handle_insider(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📅",
    summary="New SEC filings for a company within the last N days",
)
def edgar_filing_changes(ctx: ToolCall, args: ChangesParams) -> object:
    """List filings a company made in the last `since_days` days (1-365, default 7).

    Designed for scheduled checks (pair with an Eva cron job): returns the cutoff date, the
    count and the filings with form, filed date, accession, items and URL. Submissions data is
    cached 10 minutes, so frequent polls are cheap on the SEC."""
    return _tools.handle_changes(ctx.services, args)


# ── CLI: eva edgar … ─────────────────────────────────────────────────────────


@plugin.cli_command("edgar", "SEC EDGAR: company, filings, search, financials, insider, document")
def edgar_cli(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "edgar company",
    "Company profile from SEC EDGAR",
    arguments=(CliArgument("ticker", help="Ticker, name or CIK"),),
)
def edgar_company_cli(ctx: CliContext, args) -> CliResult:
    return _cli.company(ctx, args)


@plugin.cli_command(
    "edgar filings",
    "Recent SEC filings",
    arguments=(
        CliArgument("ticker", help="Ticker, name or CIK"),
        CliArgument("--forms", help="Form types, comma-separated (default 10-K,10-Q,8-K)"),
        CliArgument("--limit", kind=int, default=25, help="Maximum filings (default 25)"),
    ),
)
def edgar_filings_cli(ctx: CliContext, args) -> CliResult:
    return _cli.filings(ctx, args)


@plugin.cli_command(
    "edgar search",
    "EDGAR full-text search",
    arguments=(
        CliArgument("query", help="Search query"),
        CliArgument("--forms", help="Form filter, e.g. 8-K"),
        CliArgument("--company", help="Restrict to a company (ticker/name/CIK)"),
        CliArgument("--date-from", help="Start date YYYY-MM-DD"),
        CliArgument("--date-to", help="End date YYYY-MM-DD"),
        CliArgument("--limit", kind=int, default=20, help="Maximum hits (default 20)"),
    ),
)
def edgar_search_cli(ctx: CliContext, args) -> CliResult:
    return _cli.search(ctx, args)


@plugin.cli_command(
    "edgar financials",
    "XBRL statement metrics",
    arguments=(
        CliArgument("ticker", help="Ticker, name or CIK"),
        CliArgument(
            "--statement",
            choices=("income", "balance", "cashflow"),
            default="income",
            help="Statement (default income)",
        ),
        CliArgument(
            "--periodic",
            choices=("annual", "quarterly"),
            default="annual",
            help="Period type (default annual)",
        ),
        CliArgument("--limit", kind=int, default=8, help="Periods (default 8)"),
    ),
)
def edgar_financials_cli(ctx: CliContext, args) -> CliResult:
    return _cli.financials(ctx, args)


@plugin.cli_command(
    "edgar insider",
    "Recent Form 4 insider trades",
    arguments=(
        CliArgument("ticker", help="Ticker, name or CIK"),
        CliArgument("--limit", kind=int, default=25, help="Form 4 filings to parse (default 25)"),
    ),
)
def edgar_insider_cli(ctx: CliContext, args) -> CliResult:
    return _cli.insider(ctx, args)


@plugin.cli_command(
    "edgar document",
    "Read a filing document or list its documents",
    arguments=(
        CliArgument("reference", help="URL, accession number, or CIK:ACCESSION"),
        CliArgument("--max-chars", kind=int, default=12000, help="Characters (default 12000)"),
        CliArgument("--offset", kind=int, default=0, help="Start offset"),
    ),
)
def edgar_document_cli(ctx: CliContext, args) -> CliResult:
    return _cli.document(ctx, args)


@plugin.cli_command(
    "edgar changes",
    "Filings in the last N days",
    arguments=(
        CliArgument("ticker", help="Ticker, name or CIK"),
        CliArgument("--since-days", kind=int, default=7, help="Look back days (default 7)"),
    ),
)
def edgar_changes_cli(ctx: CliContext, args) -> CliResult:
    return _cli.changes(ctx, args)


__all__ = [
    "ChangesParams",
    "CompanyParams",
    "ConceptParams",
    "DocumentParams",
    "FilingsParams",
    "FinancialsParams",
    "InsiderParams",
    "SearchParams",
    "TOOLSET",
    "edgar_company",
    "edgar_concept",
    "edgar_document",
    "edgar_filing_changes",
    "edgar_filings",
    "edgar_financials",
    "edgar_insider_trades",
    "edgar_search",
    "plugin",
]
