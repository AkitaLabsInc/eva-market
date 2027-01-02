"""Entity Desk for Eva — keyless GLEIF LEI search, detail and relationships.

Tools (toolset ``entity``):
- ``entity_status``         GLEIF endpoints, limits, caveats and verification notes (no network)
- ``entity_search``         search LEI records by legal name (optional country filter)
- ``entity_detail``         one normalized LEI record
- ``entity_relationships``  reported direct parent and direct children for an LEI

CLI: ``eva entity status | search | detail | relationships``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DetailParams, RelationshipsParams, SearchParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "entity"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏛️",
    summary="Show GLEIF entity desk status and endpoints",
)
def entity_status(ctx: ToolCall) -> object:
    """Report GLEIF LEI API endpoints, coverage, limits, caveats and verification notes.

    No network request. Returns {ok, plugin, keyless, source, api_base, coverage,
    lei_format, limits, timeout_seconds, sources, caveats, verified, verified_notes,
    notes}. An LEI record is an identity record, not a company-registry extract;
    coverage varies and status/relationships must be verified on the live record.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search GLEIF LEI records by legal name",
)
def entity_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search GLEIF LEI records by legal name.

    `query` is the legal name or part of it (e.g. 'Apple Inc.'). `country` optionally
    filters the legal address by ISO 3166-1 alpha-2 code (e.g. 'US'); `page` is
    1-based; `limit` is 1-25 (default 10). Returns {ok, service, query, country, page,
    limit, count, total, pages, results, source, request_url, note?}; each result is
    {lei, name, country, city, status, entity_status, registration_status,
    jurisdiction, url}. `status` is an alias of `entity_status` (GLEIF entity.status,
    e.g. ACTIVE); `registration_status` is GLEIF registration.status (e.g. ISSUED,
    LAPSED). GLEIF legal-name filtering is not a ranked identity lookup, so confirm
    the exact entity with entity_detail. Zero matches return count=0 with a note.
    """
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📄",
    summary="Fetch a GLEIF LEI record detail",
)
def entity_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch one GLEIF LEI record by its 20-character LEI.

    `lei` must be 20 alphanumeric characters (case-insensitive; format checked, check
    digits not validated). Returns {ok, service, source, lei, name, legal_address,
    headquarters_address, jurisdiction, legal_form, entity_status, registration_status,
    initial_registration, last_update, next_renewal, managing_lou, category,
    registered_as, registered_at, conformity_flag, other_names, url, request_url}.
    Addresses are {lines, city, region, country, postal_code}; legal_form is {id,
    other} or null. Missing LEIs return a not_found tool error.
    """
    return _tools.handle_detail(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌳",
    summary="Fetch direct parent and children for an LEI",
)
def entity_relationships(ctx: ToolCall, args: RelationshipsParams) -> object:
    """Fetch GLEIF-reported direct parent and direct children for an LEI.

    `lei` is a 20-character LEI; `limit` caps direct children returned (1-25, default
    25). Returns {ok, service, source, lei, name, parent, children, children_total,
    truncated, limit, url, request_url, note?}. `parent` is {lei, name?} or null when
    GLEIF reports no direct parent; `children` is a list of {lei, name?}. These are
    accounting-consolidation reports, not a complete ownership chart, and entities may
    file a reporting exception. Returns a tool error for an unknown LEI or when a
    relationship endpoint is unavailable.
    """
    return _tools.handle_relationships(ctx.services, args)


__all__ = [
    "DetailParams",
    "RelationshipsParams",
    "SearchParams",
    "TOOLSET",
    "entity_detail",
    "entity_relationships",
    "entity_search",
    "entity_status",
    "plugin",
]
