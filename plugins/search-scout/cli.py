"""CLI for ``eva search status|web|news|answer``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import SearchError, SearchScout

ROOT_HELP = (
    "Usage: eva search status [--json]\n"
    "       eva search web <query> [--providers tavily,brave,perplexity] [--limit N]\n"
    "                            [--freshness day|week|month|year] [--json]\n"
    "       eva search news <query> [--days N] [--providers tavily,brave,perplexity]\n"
    "                             [--limit N] [--json]\n"
    "       eva search answer <query> [--freshness day|week|month|year] [--json]\n"
    "\n"
    "  status   Configured search providers, key sources, model and limits (no network)\n"
    "  web      Federated web search (Tavily, Brave Search, Perplexity); limit 1-20\n"
    "  news     Federated news search with look-back days (default 7)\n"
    "  answer   Perplexity-synthesized answer with numbered citations\n"
    "\n"
    "Keys come from settings or TAVILY_API_KEY / BRAVE_API_KEY / PERPLEXITY_API_KEY\n"
    "and are never shown. Queries leave this machine to the selected providers.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _limit_arg(args: Mapping[str, Any]) -> tuple[int | None, str | None]:
    raw = args.get("limit")
    if raw is None:
        return 10, None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None, "limit must be an integer between 1 and 20."
    if value < 1 or value > 20:
        return None, "limit must be between 1 and 20."
    return value, None


def _days_arg(args: Mapping[str, Any]) -> tuple[int | None, str | None]:
    raw = args.get("days")
    if raw is None:
        return 7, None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None, "days must be an integer between 1 and 365."
    if value < 1 or value > 365:
        return None, "days must be between 1 and 365."
    return value, None


def _short_snippet(value: Any, limit: int = 200) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def _format_results(result: Mapping[str, Any]) -> str:
    state = "partial" if result.get("partial") else "complete"
    ok = ", ".join(result.get("providers_ok") or []) or "—"
    header = (
        f"✓ {result.get('mode')} · {result.get('count', 0)} result(s) · "
        f"providers ok: {ok} · {state}"
    )
    errors = result.get("errors") or []
    if errors:
        header += " · failed: " + "; ".join(
            f"{item.get('provider')} ({item.get('reason')})" for item in errors
        )
    lines = [header]
    for index, row in enumerate(result.get("results") or [], start=1):
        extras = ""
        if row.get("providers"):
            extras += f" · {'/'.join(row['providers'])}"
        if row.get("published"):
            extras += f" · {row['published']}"
        lines.append(f"{index}. {row.get('title') or '(untitled)'} — {row.get('url')}{extras}")
        snippet = _short_snippet(row.get("snippet"))
        if snippet:
            lines.append(f"   {snippet}")
    if not result.get("results"):
        lines.append("No results.")
    for provider, answer in (result.get("answers") or {}).items():
        lines.append("")
        lines.append(f"Answer ({provider}): {answer}")
    return "\n".join(lines)


def _format_answer(result: Mapping[str, Any]) -> str:
    lines = [
        f"Answer ({result.get('provider')} · {result.get('model')}):",
        str(result.get("answer") or ""),
        "",
    ]
    citations = result.get("citations") or []
    if citations:
        lines.append("Citations:")
        for position, citation in enumerate(citations, start=1):
            index = citation.get("index") or position
            lines.append(
                f"  [{index}] {citation.get('title') or '(untitled)'} — {citation.get('url')}"
            )
    else:
        lines.append("No citations returned.")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command(
        "search", "Search Scout — federated search across Tavily, Brave Search and Perplexity"
    )
    def search_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "search status",
        "Configured search providers, key sources, model and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def search_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = SearchScout(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ status failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        parts = []
        for name in ("tavily", "brave", "perplexity"):
            provider = result["providers"][name]
            label = name
            if provider["configured"]:
                label += f"=configured ({provider['key_source']})"
            else:
                label += "=not configured"
            parts.append(label)
        return CliResult(
            "Search Scout: "
            + " · ".join(parts)
            + f" · model {result['models']['perplexity']}"
            + f" · timeout {result['settings']['request_timeout_seconds']}s"
        )

    @plugin.cli_command(
        "search web",
        "Federated web search across configured providers",
        arguments=(
            CliArgument("query", "Search query"),
            CliArgument("--providers", "Comma-separated: tavily,brave,perplexity"),
            CliArgument("--limit", "Maximum merged results (1-20)", kind=int),
            CliArgument("--freshness", "Recency filter: day, week, month, year"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def search_web_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return CliResult("✗ query is required.", 1)
        limit, problem = _limit_arg(args)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        try:
            result = SearchScout(ctx.services).search_web(
                query,
                providers=args.get("providers") or None,
                limit=limit,
                freshness=args.get("freshness") or None,
            )
        except SearchError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ web search failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_results(result))

    @plugin.cli_command(
        "search news",
        "Federated news search with a look-back window",
        arguments=(
            CliArgument("query", "News search query"),
            CliArgument("--days", "Look-back window in days (1-365)", kind=int),
            CliArgument("--providers", "Comma-separated: tavily,brave,perplexity"),
            CliArgument("--limit", "Maximum merged results (1-20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def search_news_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return CliResult("✗ query is required.", 1)
        limit, problem = _limit_arg(args)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        days, days_problem = _days_arg(args)
        if days_problem:
            return CliResult(f"✗ {days_problem}", 1)
        try:
            result = SearchScout(ctx.services).search_news(
                query,
                providers=args.get("providers") or None,
                limit=limit,
                days=days,
            )
        except SearchError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ news search failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_results(result))

    @plugin.cli_command(
        "search answer",
        "Perplexity-synthesized answer with numbered citations",
        arguments=(
            CliArgument("query", "Question or prompt for Perplexity"),
            CliArgument("--freshness", "Recency filter: day, week, month, year"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def search_answer_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return CliResult("✗ query is required.", 1)
        try:
            result = SearchScout(ctx.services).search_answer(
                query, freshness=args.get("freshness") or None
            )
        except SearchError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ answer lookup failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_answer(result))
