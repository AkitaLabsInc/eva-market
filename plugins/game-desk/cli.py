"""CLI for ``eva game status|search|detail|freebies|news|players``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_NEWS_LIMIT,
    MAX_NEWS_LIMIT,
    MAX_QUERY_LENGTH,
    GameDeskError,
    GameDeskStore,
)

ROOT_HELP = (
    "Usage: eva game status [--json]\n"
    "       eva game search QUERY [--cc CA|US] [--json]\n"
    "       eva game detail APPID [--json]\n"
    "       eva game freebies [--cc CA|US] [--json]\n"
    "       eva game news APPID [--limit N] [--json]\n"
    "       eva game players APPID [--json]\n"
    "\n"
    "  status    Game Desk sources, region, limits and caveats (no network)\n"
    "  search    Search the Steam store by title (limit not needed: first 10)\n"
    "  detail    Steam store details for an appid (price, genres, is_free, ...)\n"
    "  freebies  Current Epic free games plus Steam featured specials\n"
    "  news      Recent Steam news for an appid (limit 1-10, default 5)\n"
    "  players   Current Steam player count for an appid\n"
    "\n"
    "Region defaults to CA (CAD); --cc US switches to USD. Steam prices may lag\n"
    "the store page — final checkout is authoritative. Epic freebies use an\n"
    "unofficial public storefront endpoint that may change or be unavailable.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: BaseException) -> CliResult:
    return CliResult(f"✗ Game Desk {what} failed ({type(exc).__name__}).", 1)


def _money(value: Any, currency: Any) -> str:
    if value is None:
        return "price n/a"
    code = currency or "CAD"
    return f"{value:.2f} {code}"


def _format_status(result: Mapping[str, Any]) -> str:
    sources = result.get("sources") or {}
    steam_store = sources.get("steam_store") or {}
    steam_api = sources.get("steam_web_api") or {}
    epic = sources.get("epic_freebies") or {}
    key_state = (
        f"Steam key configured ({result.get('steam_key_source')}; not sent by keyless tools)"
        if result.get("steam_key_configured")
        else "Steam key not configured (not required; all tools are keyless)"
    )
    lines = [
        f"Game Desk {result.get('version', '0.1.0')} — region {result.get('region', 'CA')} "
        f"({result.get('currency', 'CAD')}) · timeout {result.get('timeout_seconds', '—')}s",
        f"  Steam store: {'verified' if steam_store.get('verified') else 'unverified'} · "
        f"keyless · {steam_store.get('base_url', '—')}",
        f"  Steam Web API: {'verified' if steam_api.get('verified') else 'unverified'} · "
        f"keyless · {steam_api.get('base_url', '—')}",
        f"  Epic freebies: {'verified' if epic.get('verified') else 'unverified'} · "
        f"unofficial · {epic.get('url', '—')}",
        f"  {key_state}",
    ]
    for note in result.get("notes") or []:
        lines.append(f"  - {note}")
    return "\n".join(lines)


def _format_search(result: Mapping[str, Any]) -> str:
    query = result.get("query") or {}
    rows = result.get("results") or []
    lines = [
        f"Steam search for {query.get('query')!r} ({result.get('region', 'CA')}/"
        f"{result.get('currency', 'CAD')}): {result.get('count', len(rows))} result(s) "
        f"of {result.get('total') if result.get('total') is not None else '?'} "
        f"(fetched {result.get('fetched_at')})"
    ]
    if not rows:
        lines.append("  No games matched.")
    for item in rows:
        platforms = ",".join(item.get("platforms") or []) or "platforms n/a"
        lines.append(
            f"  #{item.get('appid', '—')} {item.get('name', '—')} — "
            f"{_money(item.get('price'), item.get('currency'))} · {platforms}"
        )
        if item.get("image_url"):
            lines.append(f"      image: {item['image_url']}")
    if result.get("skipped"):
        lines.append(f"  skipped {result['skipped']} unusable item(s)")
    lines.append("  " + str(result.get("note") or ""))
    return "\n".join(lines)


def _format_detail(result: Mapping[str, Any]) -> str:
    item = result.get("result") or {}
    lines = [f"{item.get('name', '—')} (Steam appid {item.get('appid', '—')})"]
    meta_bits = [str(item.get("type") or "game")]
    if item.get("release_date"):
        meta_bits.append(str(item["release_date"]))
    if item.get("coming_soon"):
        meta_bits.append("coming soon")
    meta_bits.append("free-to-play" if item.get("is_free") else _money(item.get("price"), item.get("currency")))
    if item.get("discount_percent"):
        meta_bits.append(f"-{item['discount_percent']}%")
    lines.append("  " + " · ".join(meta_bits))
    if item.get("short_description"):
        lines.append(f"  {item['short_description']}")
    if item.get("developers"):
        lines.append("  developers: " + ", ".join(item["developers"]))
    if item.get("publishers"):
        lines.append("  publishers: " + ", ".join(item["publishers"]))
    if item.get("genres"):
        lines.append("  genres: " + ", ".join(item["genres"]))
    if item.get("categories"):
        lines.append("  categories: " + ", ".join(item["categories"][:12]))
    metacritic = item.get("metacritic") or {}
    if metacritic.get("score") is not None:
        lines.append(f"  metacritic: {metacritic['score']}")
    if item.get("platforms"):
        lines.append("  platforms: " + ", ".join(item["platforms"]))
    if item.get("url"):
        lines.append(f"  url: {item['url']}")
    if item.get("header_image"):
        lines.append(f"  header: {item['header_image']}")
    for note in result.get("notes") or []:
        lines.append(f"  - {note}")
    return "\n".join(lines)


def _format_freebies(result: Mapping[str, Any]) -> str:
    rows = result.get("results") or []
    counts = result.get("counts") or {}
    lines = [
        f"Freebies and specials ({result.get('region', 'CA')}/{result.get('currency', 'CAD')}): "
        f"{result.get('count', len(rows))} item(s) — Epic freebies "
        f"{counts.get('epic_freebies', 0)}, Steam specials {counts.get('steam_specials', 0)} "
        f"(fetched {result.get('fetched_at')})"
    ]
    if not rows:
        lines.append("  No current freebies or specials returned.")
    for item in rows:
        source = item.get("source", "—")
        price = ""
        if source == "epic":
            price = " · FREE"
        elif item.get("final_price") is not None:
            price = (
                f" · {_money(item.get('final_price'), item.get('currency'))}"
                f" (was {_money(item.get('original_price'), item.get('currency'))})"
            )
        ends = f" · ends {item['ends']}" if item.get("ends") else ""
        lines.append(
            f"  [{source}] {item.get('title', '—')} — {item.get('deal') or '—'}{price}{ends}"
        )
        if item.get("url"):
            lines.append(f"      {item['url']}")
    for name in ("epic", "steam"):
        meta = (result.get("sources") or {}).get(name) or {}
        if meta and not meta.get("ok"):
            lines.append(f"  ! {name} unavailable: {meta.get('error', 'unknown error')}")
    lines.append("  " + str(result.get("note") or ""))
    return "\n".join(lines)


def _format_news(result: Mapping[str, Any]) -> str:
    rows = result.get("results") or []
    lines = [
        f"Steam news for appid {result.get('appid', '—')}: {result.get('count', len(rows))} "
        f"item(s) (limit {result.get('limit', DEFAULT_NEWS_LIMIT)}, fetched "
        f"{result.get('fetched_at')})"
    ]
    if not rows:
        lines.append("  No recent news returned.")
    for item in rows:
        date = f" · {item['date']}" if item.get("date") else ""
        lines.append(f"  - {item.get('title', '—')}{date}")
        if item.get("contents_short"):
            lines.append(f"      {item['contents_short']}")
        if item.get("url"):
            lines.append(f"      {item['url']}")
    lines.append("  " + str(result.get("note") or ""))
    return "\n".join(lines)


def _format_players(result: Mapping[str, Any]) -> str:
    return (
        f"Steam appid {result.get('appid', '—')}: {result.get('current_players', 0):,} "
        f"player(s) in game right now (fetched {result.get('fetched_at')})\n"
        f"  {result.get('note') or ''}"
    )


def register(plugin) -> None:
    @plugin.cli_command(
        "game", "Game Desk — Steam store data and Epic free-games offers"
    )
    def game_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "game status",
        "Game Desk sources, region, limits and caveats (no network)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def game_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = GameDeskStore(ctx.services).status()
        except GameDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "game search",
        "Search the Steam store by title",
        arguments=(
            CliArgument("query", f"Game title to search for (up to {MAX_QUERY_LENGTH} chars)"),
            CliArgument("--cc", "Region code: CA (default) or US", choices=("CA", "US")),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def game_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return CliResult("✗ query is required.", 1)
        try:
            result = GameDeskStore(ctx.services).search(
                query=query, cc=args.get("cc")
            )
        except GameDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "game detail",
        "Steam store details for an appid",
        arguments=(
            CliArgument("appid", "Steam application (app) id, e.g. 620"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def game_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        appid = args.get("appid")
        if appid is None or (isinstance(appid, str) and not appid.strip()):
            return CliResult("✗ appid is required.", 1)
        try:
            result = GameDeskStore(ctx.services).detail(appid=appid)
        except GameDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("detail", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_detail(result))

    @plugin.cli_command(
        "game freebies",
        "Current Epic free games plus Steam featured specials",
        arguments=(
            CliArgument("--cc", "Region code: CA (default) or US", choices=("CA", "US")),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def game_freebies_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = GameDeskStore(ctx.services).freebies(cc=args.get("cc"))
        except GameDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("freebies", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_freebies(result))

    @plugin.cli_command(
        "game news",
        "Recent Steam news for an appid",
        arguments=(
            CliArgument("appid", "Steam application (app) id, e.g. 620"),
            CliArgument(
                "--limit",
                f"Max news items (1-{MAX_NEWS_LIMIT}, default {DEFAULT_NEWS_LIMIT})",
                kind=int,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def game_news_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        appid = args.get("appid")
        if appid is None or (isinstance(appid, str) and not appid.strip()):
            return CliResult("✗ appid is required.", 1)
        try:
            result = GameDeskStore(ctx.services).news(
                appid=appid, limit=args.get("limit")
            )
        except GameDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("news", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_news(result))

    @plugin.cli_command(
        "game players",
        "Current Steam player count for an appid",
        arguments=(
            CliArgument("appid", "Steam application (app) id, e.g. 620"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def game_players_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        appid = args.get("appid")
        if appid is None or (isinstance(appid, str) and not appid.strip()):
            return CliResult("✗ appid is required.", 1)
        try:
            result = GameDeskStore(ctx.services).players(appid=appid)
        except GameDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("players", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_players(result))
