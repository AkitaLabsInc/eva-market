"""Search Scout for Eva — federated web/news search across Tavily, Brave and Perplexity."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import AnswerParams, NewsParams, WebParams

plugin = Plugin()
TOOLSET = "search-scout"
_cli.register(plugin)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧭",
    summary="Search provider status, key sources, model and limits",
)
def search_status(ctx: ToolCall) -> object:
    """Configured search providers, key availability and settings (no network).

    Reports whether Tavily, Brave Search and Perplexity keys are present and where
    each came from (setting or environment), the Perplexity model, effective
    limits, and last-check notes covering which endpoint/auth shapes were verified
    against documentation and unauthenticated probes. Keys are never included.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔍",
    summary="Federated web search across Tavily, Brave Search and Perplexity",
)
def search_web(ctx: ToolCall, args: WebParams) -> object:
    """Search the web across configured providers and merge the results.

    Query: ``query`` (1-600 chars), optional ``providers`` CSV (tavily, brave,
    perplexity; omit for every configured provider), ``limit`` 1-20 and optional
    ``freshness`` (day, week, month, year).

    Tavily queries POST https://api.tavily.com/search (Bearer auth; topic=general,
    time_range). Brave queries GET https://api.search.brave.com/res/v1/web/search
    (X-Subscription-Token; freshness pd/pw/pm/py). Perplexity queries
    POST https://api.perplexity.ai/chat/completions with the configured
    perplexity_model and keeps its cited sources and answer.

    Results are normalized to {provider, providers, title, url, snippet, score?,
    published?}, deduped by URL and ranked by reciprocal rank fusion. A failing
    provider is reported in errors with partial=true while other providers still
    return results; all providers failing returns a ToolError.
    """
    return _tools.web(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📰",
    summary="Federated news search with a look-back window",
)
def search_news(ctx: ToolCall, args: NewsParams) -> object:
    """Search recent news across configured providers with a recency bias.

    Query: ``query`` (1-400 chars), optional ``providers`` CSV, ``limit`` 1-20 and
    ``days`` 1-365 (default 7). Tavily uses topic=news, start_date and
    include_published_date; Brave uses GET /res/v1/news/search with a freshness
    preset or custom date range; Perplexity uses a news-biased prompt and
    search_recency_filter. Results use the same normalized shape, URL dedupe and
    reciprocal-rank-fusion ordering as search_web, with partial-result reporting
    per provider.
    """
    return _tools.news(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="💬",
    summary="Perplexity synthesized answer with numbered citations",
)
def search_answer(ctx: ToolCall, args: AnswerParams) -> object:
    """Ask Perplexity for a synthesized answer with numbered source citations.

    Query: ``query`` (1-2000 chars) and optional ``freshness`` (day, week, month,
    year). Calls POST https://api.perplexity.ai/chat/completions with
    perplexity_model (default sonar) and returns {answer, citations, model,
    usage?}. Requires perplexity_api_key or PERPLEXITY_API_KEY; citations preserve
    Perplexity's citation order so inline [n] markers map to citation index n.
    """
    return _tools.answer(ctx.services, args)
