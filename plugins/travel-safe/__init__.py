"""Travel Safe for Eva — UK FCDO government travel advice via the GOV.UK Content API."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import CountriesParams, CountryParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "travel-safe"


@plugin.tool(toolset=TOOLSET, emoji="🧳", summary="Travel Safe sources, coverage and caveats")
def travel_status(ctx: ToolCall) -> object:
    """Report Travel Safe sources, coverage, other-government links and caveats (no network).

    Returns {ok, plugin, version, toolset, tools, verified_on, timeout_seconds,
    settings, endpoints, sources, limits, docs_url, caveats, notes}. The integrated
    source is UK FCDO foreign travel advice via the keyless GOV.UK Content API
    (index + country pages; 226 pages when verified 2027-01-02). US State
    Department (RSS/HTML) and Global Affairs Canada links are reported as
    link-only because this plugin is UK FCDO only.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🌍", summary="Search FCDO travel advice countries")
def travel_countries(ctx: ToolCall, args: CountriesParams) -> object:
    """Search the index of UK FCDO foreign travel advice country pages.

    Fetches GET https://www.gov.uk/api/content/foreign-travel-advice and reads
    links.children. Optional query is matched locally (case/accent-insensitive)
    against country name, slug, title and FCDO synonyms (e.g. 'america' -> USA,
    'dubai' -> united-arab-emirates). limit is 1-200 (default 50). Results are
    alphabetical by name.

    Returns {ok, source, query, limit, count, matched, total, truncated, results,
    fetched_at, source_url, note, notes}. Each result is {slug, name, url} where
    url is the official GOV.UK page.
    """
    return _tools.countries(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📄", summary="Country travel advice, alerts and sections")
def travel_advice(ctx: ToolCall, args: CountryParams) -> object:
    """Fetch one country's UK FCDO travel advice page as plain text.

    country is a slug or name/synonym (e.g. 'france', 'usa', 'United States',
    'UAE', 'Dubai'). Slug-like inputs are fetched directly from
    GET https://www.gov.uk/api/content/foreign-travel-advice/<slug>; otherwise
    names and synonyms are resolved against the FCDO index (ambiguous names
    return a ToolError reason 'ambiguous').

    Returns {ok, source, country, country_slug, title, updated, reviewed_at,
    change_description, alert_status, warnings_hint, summary_short, section_count,
    sections, source_url, api_url, fetched_at, note, notes}.

    sections are all details.parts, each {title, slug, text_short, text_length,
    text_truncated, url}. HTML bodies are converted to plain text with
    html.parser (entities decoded, scripts/styles dropped) and text_short is
    capped at 2000 characters. summary_short is the first 500 characters of the
    summary/warnings-and-insurance part. alert_status is FCDO's official
    structured alert flag list (may be empty). warnings_hint quotes 'advise
    against' wording from the summary part only; it is quoted text, not a
    classification. updated/reviewed_at/source_url identify the official page
    that prevails.
    """
    return _tools.advice(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⚠️", summary="Quoted FCDO advisory/warning excerpts")
def travel_warnings(ctx: ToolCall, args: CountryParams) -> object:
    """Extract exact quoted advisory/warning wording plus official alert flags.

    Fetches the country's FCDO page (slug or name/synonym resolution as in
    travel_advice) and scans the 'Warnings and insurance' (or 'Summary') and
    'Safety and security' sections for paragraphs containing 'advise against'
    (kind 'advisory') or 'warning' (kind 'warning'). Excerpts are exact quotes
    (2000-char section text is not used here; paragraphs over 600 chars are
    excerpted around the match with ellipses).

    Returns {ok, source, country, country_slug, updated, source_url, alert_status,
    official_alert, count, advisory_count, warning_count, excerpts_truncated,
    excerpts, fetched_at, note, notes}. Each excerpt is {section, section_slug,
    url, kind, matched_terms, text}. alert_status is FCDO's official structured
    flag list; no risk score or classification is invented. Generic 'warning'
    mentions (e.g. 'without warning') are context, not advisories. Returns a
    ToolError reason 'no_warnings' when no alert flag or wording is found.
    """
    return _tools.warnings(ctx.services, args)


__all__ = [
    "TOOLSET",
    "CountriesParams",
    "CountryParams",
    "plugin",
    "travel_advice",
    "travel_countries",
    "travel_status",
    "travel_warnings",
]
