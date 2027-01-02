"""Word Desk for Eva — keyless dictionary, thesaurus, rhymes and autocomplete.

Tools (toolset ``word``):
- ``word_status``   sources, limits, key deadline, attribution and caveats (no network)
- ``word_define``   definitions, phonetics, examples and synonyms per part of speech
- ``word_related``  synonyms, antonyms, rhymes or "means like" words from Datamuse
- ``word_suggest``  prefix autocomplete from Datamuse /sug

CLI: ``eva word status | define | related | suggest``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DefineParams, RelatedParams, SuggestParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "word"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📚",
    summary="Show word desk sources and limits",
)
def word_status(ctx: ToolCall) -> object:
    """Report word desk sources, limits, key deadlines, attribution and caveats.

    No network request. Returns {ok, plugin, keyless, sources, attribution,
    disclaimer, limits, endpoints, caveats, verified, verified_notes, notes}.
    Sources are the Free Dictionary API (keyless, community/open-source, content
    largely Wiktionary with per-entry license/sourceUrls) and Datamuse (keyless
    today; its API page says an API key is required in all requests from
    2027-02-01, 100,000 requests/day per key — this plugin sends no Datamuse key
    because the mechanism is unpublished). Both are not authoritative, results
    are not offensive-content filtered (no filtering claim), and Datamuse scores
    only rank results.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📖",
    summary="Define a word with phonetics and examples",
)
def word_define(ctx: ToolCall, args: DefineParams) -> object:
    """Fetch definitions for one English word from the Free Dictionary API.

    `word` must be a single word of 1-64 ASCII letters, hyphens or apostrophes
    (e.g. serendipity, well-known, can't); it is lower-cased for lookup.
    `limit` caps definitions returned per part of speech (1-10, default 3).
    Returns {ok, service, word, phonetic?, audio?, meanings:[{part_of_speech,
    definitions:[{definition, example?, synonyms?}]}], source_urls?, source,
    attribution, disclaimer, request_url}. Meanings are merged across response
    entries by partOfSpeech; empty examples/synonyms and missing phonetics/audio
    are omitted; source_urls are deduped. HTTP 404 or an empty entry list
    returns ToolError reason=not_found. Other errors are returned as
    hermes_sdk.ToolError (never raised): invalid_word, invalid_limit,
    rate_limited (details.retry_after), invalid_response, network_error,
    http_error, internal_error. Definitions are community/Wiktionary-derived
    and not authoritative; no offensive-content filtering is applied.
    """
    return _tools.handle_define(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔗",
    summary="Find synonyms, antonyms, rhymes or similar words",
)
def word_related(ctx: ToolCall, args: RelatedParams) -> object:
    """Fetch related words from Datamuse for one English word.

    `kind` is synonyms (rel_syn, default), antonyms (rel_ant), rhymes (rel_rhy)
    or means_like (ml, reverse-dictionary association). `limit` is 1-20
    (default 10). Returns {ok, service, word, kind, count, results:[{word,
    score?}], source, attribution, disclaimer, request_url, note?}. Datamuse's
    score is a ranking value only and is omitted when absent/non-numeric; some
    rhymes and means_like results are multi-word phrases. An empty result set is
    a successful response with count=0 and a note, not an error. Errors are
    returned as hermes_sdk.ToolError (never raised): invalid_word, invalid_kind,
    invalid_limit, rate_limited (details.retry_after), invalid_response,
    network_error, http_error, internal_error. Datamuse is keyless through
    2027-01-31 but requires an API key from 2027-02-01 (not implemented here).
    Results are not offensive-content filtered and are not authoritative.
    """
    return _tools.handle_related(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="💡",
    summary="Suggest words from a prefix",
)
def word_suggest(ctx: ToolCall, args: SuggestParams) -> object:
    """Fetch prefix suggestions from Datamuse /sug.

    `prefix` must be 1-64 ASCII letters, hyphens or apostrophes starting with a
    letter (e.g. seren). `limit` is 1-10 (default 5). Returns {ok, service,
    prefix, count, results:[{word, score?}], source, attribution, disclaimer,
    request_url, note?}. Suggestions are sorted by popularity and may include
    spell-corrections or semantically similar terms, so the prefix is not
    guaranteed to be a prefix of every result. Errors are returned as
    hermes_sdk.ToolError (never raised): invalid_prefix, invalid_limit,
    rate_limited (details.retry_after), invalid_response, network_error,
    http_error, internal_error. Datamuse is keyless through 2027-01-31 but
    requires an API key from 2027-02-01 (not implemented here). Results are not
    offensive-content filtered.
    """
    return _tools.handle_suggest(ctx.services, args)


__all__ = [
    "DefineParams",
    "RelatedParams",
    "SuggestParams",
    "TOOLSET",
    "plugin",
    "word_define",
    "word_related",
    "word_status",
    "word_suggest",
]
