"""Scholar Desk for Eva — keyless literature search via OpenAlex, PubMed and Europe PMC.

Tools (toolset ``scholar-desk``):
- ``scholar_status``  sources, endpoints, limits, polite-pool notes and caveats (no network)
- ``scholar_search``  search OpenAlex, PubMed and/or Europe PMC; merge/dedupe by DOI/PMID
- ``scholar_detail``  one work by OpenAlex id/DOI, PubMed PMID or Europe PMC id
- ``scholar_author``  OpenAlex author search or author profile with top works

No API key is required. HTTP is HTTPS-only to fixed allowlisted hosts with a
descriptive User-Agent, timeout and 8 MiB body cap; no cache, telemetry or
subprocess is used.
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ScholarAuthorParams, ScholarDetailParams, ScholarSearchParams

plugin = Plugin()
TOOLSET = "scholar-desk"


@plugin.tool(toolset=TOOLSET, emoji="🎓", summary="Scholar Desk sources, limits and caveats")
def scholar_status(ctx: ToolCall) -> object:
    """Report literature sources, endpoints, limits, polite-pool notes and caveats (no network).

    Returns {ok, plugin, version, keyless, verified_on, sources, limits, settings,
    timeout_seconds, user_agent, polite_pool, attribution, caveats, notes}. Sources cover
    OpenAlex works/work/author endpoints, PubMed esearch/esummary/efetch and Europe PMC
    search. Caveats state that no source covers all literature, citation counts vary,
    OpenAlex search is filtered to type:article, preprints are included upstream, and
    the plugin never bypasses paywalls. Keyless; makes no network request.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🔬", summary="Search OpenAlex, PubMed and Europe PMC")
def scholar_search(ctx: ToolCall, args: ScholarSearchParams) -> object:
    """Search scholarly literature keyless via OpenAlex, PubMed and/or Europe PMC.

    `query` is required (1-256 chars). `source` is 'all' (default: queries all three,
    merges and deduplicates by DOI/PMID), 'openalex', 'pubmed' or 'europepmc'.
    `from_year`/`to_year` bound the publication year (inclusive, 1800-2100).
    `sort` is 'relevance' (default) or 'cited'; PubMed exposes no citation count, so
    cited_by is null for PubMed rows and PubMed cannot be citation-sorted.
    `limit` is 1-25 (omit for the plugin's default_search_limit, default 10).

    Returns {ok, plugin, query, source, from_year, to_year, sort, sort_applied, limit,
    count, counts, returned, results, partial, errors, notes, verified_on}. Each result
    is {source, id, title, authors (first 5), authors_total, year, venue, doi, pmid,
    cited_by, open_access, open_access_url, url}. `counts` are upstream totals per
    source (not deduplicated); `count` is their sum. Under source='all' a failing
    source is disclosed in errors with partial=true rather than failing the call; if
    every selected source fails the ToolError is returned.

    Metadata comes from upstream indexes. Citation counts vary by source and date;
    preprints are not peer reviewed; abstracts are not returned in search rows (use
    scholar_detail). Errors include invalid_query, invalid_source, invalid_sort,
    invalid_year, rate_limit (HTTP 429), network, http, not_found and
    bad_upstream_response.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📄", summary="One paper's metadata and short abstract")
def scholar_detail(ctx: ToolCall, args: ScholarDetailParams) -> object:
    """Fetch one scholarly work by OpenAlex id/DOI, PubMed PMID or Europe PMC id.

    `id` accepts an OpenAlex work id (W4396721167), a DOI (10.xxxx/... or doi.org URL),
    a numeric PubMed PMID, or a Europe PMC id (PPR.../PMC...). `source` optionally pins
    'openalex', 'pubmed' or 'europepmc'; otherwise it is inferred (DOI/W id -> openalex,
    digits -> pubmed, otherwise europepmc).

    OpenAlex detail returns title, full author list, year, venue, DOI, PMID, abstract
    rebuilt from abstract_inverted_index and capped at 2000 chars, cited_by, topics,
    concepts, open_access_url and url. PubMed detail fetches esummary plus efetch XML
    for the abstract (structured labels preserved) and MeSH topics; a failed abstract
    fetch degrades to abstract_short=null with abstract_note. Europe PMC detail returns
    the core record's abstract, MeSH topics and OA link. Missing abstracts are null.

    Returns {ok, plugin, source, id, title, authors, authors_total, year, venue, doi,
    pmid, abstract_short, abstract_truncated, abstract_chars, cited_by, topics, concepts,
    open_access, open_access_url, url, type, publication_date, verified_on} plus
    source-specific fields (volume/issue/pages for PubMed, pmcid for Europe PMC).
    No paywall bypass: only metadata and links exposed upstream are returned.
    """
    return _tools.detail(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="👩‍🔬", summary="OpenAlex author search or profile")
def scholar_author(ctx: ToolCall, args: ScholarAuthorParams) -> object:
    """Find OpenAlex authors by name or fetch one author profile with top works.

    Provide exactly one of `author_id` (A5086198262 or its openalex.org URL) or `query`
    (author name). `limit` is 1-25 (omit for default_search_limit, default 10).

    With `author_id` returns {ok, plugin, source, id, name, institution, institutions,
    works_count, cited_by_count, orcid, topics, top_works, url, limit, verified_on}
    where `top_works` lists the author's most-cited works ({id, title, year, cited_by,
    doi, venue, url}) unless `include_works` is false. With `query` returns
    {ok, plugin, source, query, limit, count, returned, results, verified_on} where each
    result has the same author fields with top_works=[].

    OpenAlex author search is name-based and ambiguous (homonyms, name variants);
    use an author_id for precision. Citation counts are OpenAlex snapshots.
    """
    return _tools.author(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "ScholarAuthorParams",
    "ScholarDetailParams",
    "ScholarSearchParams",
    "plugin",
    "scholar_author",
    "scholar_detail",
    "scholar_search",
    "scholar_status",
]
