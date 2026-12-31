"""Finance News for Eva — a finance breaking-news stream from official/public feeds.

Tools (toolset ``finance_news``): ``news_sources``, ``news_watch``, ``news_latest``,
``news_search``, ``news_symbol`` and ``news_poll``. CLI: ``eva finance-news`` with
``sources``, ``latest``, ``watch``, ``poll`` and ``schedule``.

Feeds are public RSS 2.0/Atom/RDF URLs fetched directly from their hosts (stdlib
``urllib``) with the guards in :mod:`news`. State — feed registry, watchlist, cached
items and poll cursor — is one SQLite file under ``services.data_dir``.

Priority scoring (transparent; see README.md): +2 for an official source (fed, sec,
treasury, bls, bea), +2 when any watchlist term matches title+summary, +1 when any
breaking term matches the title; ``high`` at 3 or more, else ``normal``. A watchlist
hit adds +2 once however many terms match, and a breaking keyword adds +1 once.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall, ToolError, ToolParams
from pydantic import Field

from . import news, store

logger = logging.getLogger(__name__)
plugin = Plugin()

TOOLSET = "finance_news"
JOB_NAME = "finance-news-poll"
MAX_ALERT_ITEMS = 15
DEFAULT_TIMEZONE = "America/New_York"

# ── settings ───────────────────────────────────────────────────────────────────


def _raw_setting(services, key: str, default: object) -> object:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _bool_setting(services, key: str, default: bool) -> bool:
    value = _raw_setting(services, key, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    return default


def _int_setting(services, key: str, default: int, low: int, high: int) -> int:
    value = _raw_setting(services, key, default)
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _config(services) -> dict:
    tz_name = str(_raw_setting(services, "timezone", DEFAULT_TIMEZONE) or "").strip()
    return {
        "poll_interval_minutes": _int_setting(services, "poll_interval_minutes", 15, 1, 1440),
        "max_items_per_source": _int_setting(services, "max_items_per_source", 50, 1, 200),
        "summary_chars": _int_setting(services, "summary_chars", 400, 20, 4000),
        "watch_only": _bool_setting(services, "watch_only", True),
        "timezone": tz_name or DEFAULT_TIMEZONE,
        "deliver": str(_raw_setting(services, "deliver", "") or "").strip(),
        "symbol_aliases": str(_raw_setting(services, "symbol_aliases", "") or ""),
    }


def _zone(tz_name: str):
    try:
        return ZoneInfo(str(tz_name))
    except Exception:
        return timezone.utc


def _valid_tz_name(tz_name: str) -> str | None:
    try:
        ZoneInfo(str(tz_name))
        return str(tz_name)
    except Exception:
        return None


def _display_time(published_iso: str, tz_name: str) -> str:
    try:
        moment = datetime.fromisoformat(str(published_iso).replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(_zone(tz_name)).strftime("%Y-%m-%d %H:%M %Z")
    except (TypeError, ValueError):
        return str(published_iso)


# ── argument helpers ───────────────────────────────────────────────────────────


def _term_list(raw: object) -> list[str]:
    """Turn a tool/CLI value into individual watch terms.

    A string is split on commas and newlines (so "NVDA, CPI, rate cut" works); a list
    keeps each element whole so multi-word phrases survive.
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = re.split(r"[,\n]+", raw)
    elif isinstance(raw, (list, tuple)):
        parts = [str(item) for item in raw]
    else:
        parts = [str(raw)]
    terms: list[str] = []
    for part in parts:
        term = " ".join(str(part).split()).strip()
        if term and term not in terms:
            terms.append(term)
    return terms


def _parse_aliases(raw: str) -> dict[str, list[str]]:
    """Parse ``NVDA=Nvidia, GPU; AAPL=Apple`` into a case-folded alias map."""
    mapping: dict[str, list[str]] = {}
    for group in re.split(r"[;\n]+", str(raw or "")):
        if "=" not in group:
            continue
        key, values = group.split("=", 1)
        key = " ".join(key.split()).strip().casefold()
        if not key:
            continue
        bucket = mapping.setdefault(key, [])
        for value in values.split(","):
            term = " ".join(value.split()).strip()
            if term and term not in bucket:
                bucket.append(term)
    return mapping


def _symbol_terms(ticker: str, cfg: dict, watch_terms: list[str]) -> tuple[str, list[str]]:
    """The ticker itself plus its configured aliases (and a watch entry equal to it)."""
    display = ticker.upper() if ticker.isascii() else ticker
    aliases: list[str] = []
    seen = {display.casefold()}
    for term in _parse_aliases(cfg["symbol_aliases"]).get(ticker.casefold(), []):
        if term.casefold() not in seen:
            seen.add(term.casefold())
            aliases.append(term)
    for term in watch_terms:
        if term.casefold() == ticker.casefold() and term.casefold() not in seen:
            seen.add(term.casefold())
            aliases.append(term)
    return display, aliases


def _clamp_int(value: object, default: int, low: int, high: int) -> int:
    try:
        number = int(value) if value is not None else default
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


# ── polling and alert rendering ────────────────────────────────────────────────


def _render_alerts(items: list[dict], cfg: dict) -> str:
    """One compact alert line per item, capped at MAX_ALERT_ITEMS."""
    if not items:
        return ""
    shown = items[:MAX_ALERT_ITEMS]
    high = sum(1 for item in items if item["priority"] == "high")
    header = f"Finance news: {len(items)} new item(s), {high} high priority"
    if len(items) > len(shown):
        header += f" (showing {len(shown)})"
    lines = [header]
    for item in shown:
        tag = "HIGH" if item["priority"] == "high" else "NORMAL"
        when = _display_time(item["published"], cfg["timezone"])
        line = f"- [{tag}] {item['title']} — {item['source']} — {when}"
        if item.get("link"):
            line += f" — {item['link']}"
        lines.append(line)
    return "\n".join(lines)


def _run_poll(services, *, since_cursor: str | None = None, deliver_text: bool = False) -> dict:
    """Fetch every enabled feed, ingest unseen items and report new ones since the cursor.

    The cursor is the UTC time a poll finished; an item is "new" when Eva first stored
    it after the effective cursor (explicit ``since_cursor``, else the stored
    ``last_poll_cursor``, else everything cached). Dedupe guarantees an item is only
    ever ingested once. When ``deliver_text`` is true the result carries ``text``: the
    alert lines, filtered to high-priority items when ``watch_only`` is true.
    """
    cfg = _config(services)
    since_dt = news.parse_cursor(since_cursor) if since_cursor else None
    started = news.utcnow()
    with store.open_db(services.data_dir) as conn:
        if since_dt is None:
            stored = store.get_meta(conn, "last_poll_cursor")
            if stored:
                since_dt = news.parse_cursor(stored)
        sources = [source for source in store.list_sources(conn) if source["enabled"]]
        errors: list[dict] = []
        polled_at = news.iso_utc(started)
        for source in sources:
            try:
                entries = news.fetch_entries(
                    source["url"],
                    max_items=cfg["max_items_per_source"],
                    summary_chars=cfg["summary_chars"],
                    now=started,
                )
                store.ingest_entries(conn, source, entries, started)
                store.mark_source(conn, source["id"], polled_at, "ok", "")
            except Exception as exc:  # one broken feed never stops the poll
                message = " ".join(str(exc).split()) or exc.__class__.__name__
                if len(message) > 200:
                    message = message[:199] + "…"
                errors.append({"source": source["name"], "url": source["url"], "error": message})
                store.mark_source(conn, source["id"], polled_at, "error", message)
        finished = news.utcnow()
        cursor = news.iso_utc_us(finished)
        # The stored cursor never moves backwards, even when a caller passes an older
        # or future cursor for a one-off query.
        previous_cursor = store.get_meta(conn, "last_poll_cursor")
        if previous_cursor:
            try:
                previous_dt = news.parse_cursor(previous_cursor)
            except ValueError:
                previous_dt = None
            if previous_dt is not None and previous_dt > finished:
                cursor = previous_cursor
        watch_terms = store.list_watch(conn)
        since_ts = since_dt.timestamp() if since_dt is not None else None
        new_items = store.items_since(conn, since_ts, watch_terms)
        store.set_meta(conn, "last_poll_cursor", cursor)
        store.set_meta(conn, "last_poll_at", cursor)
        conn.commit()
    high = [item for item in new_items if item["priority"] == "high"]
    alerts = high if cfg["watch_only"] else new_items
    result = {
        "cursor": cursor,
        "new": len(new_items),
        "high": len(high),
        "sources_polled": len(sources),
        "errors": errors,
        "items": new_items,
    }
    if deliver_text:
        result["text"] = _render_alerts(alerts, cfg)
    return result


# ── tool inputs ────────────────────────────────────────────────────────────────


class SourcesArgs(ToolParams, extra="ignore"):
    action: Literal["list", "add", "remove", "enable", "disable"] = Field(
        default="list", description="list, add, remove, enable or disable"
    )
    url: str | None = Field(
        default=None, description="Feed URL for add; or the URL of the source to change"
    )
    name: str | None = Field(
        default=None, description="Display name on add; or the name of the source to change"
    )
    kind: str | None = Field(
        default=None, description="Source kind on add: fed, sec, treasury, bls, bea or user (default user)"
    )


class WatchArgs(ToolParams, extra="ignore"):
    action: Literal["list", "add", "remove"] = Field(default="list", description="list, add or remove")
    keywords_or_tickers: list[str] | str | None = Field(
        default=None,
        description="Watch terms for add/remove: a list, or a comma/newline-separated string "
        "(tickers like NVDA, macro terms like CPI or rate cut, company names)",
    )


class LatestArgs(ToolParams, extra="ignore"):
    limit: int = Field(default=20, description="Items to return (1-100)")
    source: str | None = Field(
        default=None, description="Only this source: name, kind (fed/sec/bls/bea/user) or id"
    )


class SearchArgs(ToolParams, extra="ignore"):
    query: str = Field(description="Text to find in cached titles and summaries (case-insensitive)")
    days: int = Field(default=7, description="Look back this many days (1-3650)")
    limit: int = Field(default=20, description="Items to return (1-100)")


class SymbolArgs(ToolParams, extra="ignore"):
    ticker: str = Field(description="Ticker symbol, e.g. NVDA; aliases come from the symbol_aliases setting")
    days: int = Field(default=7, description="Look back this many days (1-3650)")


class PollArgs(ToolParams, extra="ignore"):
    since_cursor: str | None = Field(
        default=None,
        description="ISO 8601 UTC cursor from a previous poll; omit to use the stored cursor",
    )
    deliver_text: bool = Field(
        default=False, description="Include the alert text (high-priority only when watch_only is true)"
    )


# ── tools ──────────────────────────────────────────────────────────────────────


@plugin.tool(toolset=TOOLSET, emoji="📚", summary="List, add, remove, enable or disable finance news feeds")
def news_sources(ctx: ToolCall, args: SourcesArgs) -> dict | ToolError:
    """Manage the finance-news feed registry. `action=list` returns every source with
    id, name, url, kind (fed, sec, treasury, bls, bea or user), enabled flag and last
    poll status. `add` needs `url` and accepts optional `name` and `kind` (default
    user); only public HTTP(S) RSS/Atom feed URLs can be added. `remove`, `enable` and
    `disable` take `url` or `name` (or a numeric id). The plugin ships curated official
    feeds; removing or disabling one is permanent until added again."""
    services = ctx.services
    action = str(args.action or "list").strip().lower()
    ident = args.url or args.name
    try:
        with store.open_db(services.data_dir) as conn:
            if action == "list":
                sources = store.list_sources(conn)
                return {"sources": sources, "count": len(sources)}
            if action == "add":
                if not args.url:
                    return ToolError("news_sources add needs a url.")
                try:
                    source = store.add_source(conn, args.url, name=args.name, kind=args.kind)
                except ValueError as exc:
                    return ToolError(str(exc))
                return {"action": "add", "source": source}
            if action == "remove":
                if not ident:
                    return ToolError("news_sources remove needs a url or name.")
                removed = store.remove_source(conn, ident)
                if removed is None:
                    return ToolError("No source matches that url, name or id.")
                return {"action": "remove", "removed": removed}
            if action in ("enable", "disable"):
                if not ident:
                    return ToolError(f"news_sources {action} needs a url or name.")
                updated = store.set_enabled(conn, ident, action == "enable")
                if updated is None:
                    return ToolError("No source matches that url, name or id.")
                return {"action": action, "source": updated}
    except Exception as exc:
        return ToolError(f"finance-news sources {action} failed: {exc}")
    return ToolError("unknown action")


@plugin.tool(toolset=TOOLSET, emoji="👀", summary="Manage the finance-news watchlist (tickers, macro terms, company names)")
def news_watch(ctx: ToolCall, args: WatchArgs) -> dict | ToolError:
    """Maintain the watchlist used to score and filter finance news. `action=list`
    returns the current terms. `add` and `remove` take `keywords_or_tickers`: a list
    or a comma/newline-separated string; entries are ticker symbols (NVDA), macro
    terms (CPI, FOMC, payrolls, tariff, rate cut) or company names. Matching is
    case-insensitive and whole-word over each item's title and summary. A matching
    item gains +2 priority and is listed in `matched_watch`."""
    services = ctx.services
    action = str(args.action or "list").strip().lower()
    terms = _term_list(args.keywords_or_tickers)
    try:
        with store.open_db(services.data_dir) as conn:
            if action == "list":
                watch = store.list_watch(conn)
                return {"watch": watch, "count": len(watch)}
            if action not in ("add", "remove"):
                return ToolError("unknown action")
            if not terms:
                return ToolError("news_watch add or remove needs keywords_or_tickers.")
            if action == "add":
                outcome = store.add_watch(conn, terms)
                watch = store.list_watch(conn)
                return {
                    "action": "add",
                    "added": outcome["added"],
                    "skipped": outcome["skipped"],
                    "watch": watch,
                    "count": len(watch),
                }
            outcome = store.remove_watch(conn, terms)
            watch = store.list_watch(conn)
            return {
                "action": "remove",
                "removed": outcome["removed"],
                "missing": outcome["missing"],
                "watch": watch,
                "count": len(watch),
            }
    except Exception as exc:
        return ToolError(f"finance-news watch {action} failed: {exc}")


@plugin.tool(toolset=TOOLSET, emoji="🗞️", summary="Latest finance news across enabled feeds, newest first")
def news_latest(ctx: ToolCall, args: LatestArgs) -> dict | ToolError:
    """Recent items across enabled sources, newest first. Each item has id (hash),
    title, link, source, source_kind, published (ISO UTC), summary (plain text, cut to
    summary_chars), matched_watch (watchlist terms found) and priority (high or
    normal). Use `source` to limit by feed name, kind or id; `limit` is 1-100.
    Items are cached by news_poll; run it first if the list is empty."""
    services = ctx.services
    limit = _clamp_int(args.limit, 20, 1, 100)
    source = (args.source or "").strip() or None
    try:
        with store.open_db(services.data_dir) as conn:
            watch = store.list_watch(conn)
            items = store.latest_items(conn, limit=limit, source=source, watch_terms=watch)
    except Exception as exc:
        return ToolError(f"finance-news latest failed: {exc}")
    return {"items": items, "count": len(items)}


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search cached finance news by text")
def news_search(ctx: ToolCall, args: SearchArgs) -> dict | ToolError:
    """Case-insensitive substring search over cached item titles and summaries from
    the last `days` days, newest first. Does not fetch; the cache is filled by
    news_poll. Returns items in the same shape as news_latest."""
    services = ctx.services
    query = " ".join(str(args.query or "").split())
    if not query:
        return ToolError("news_search needs a non-empty query.")
    days = _clamp_int(args.days, 7, 1, 3650)
    limit = _clamp_int(args.limit, 20, 1, 100)
    try:
        with store.open_db(services.data_dir) as conn:
            watch = store.list_watch(conn)
            items = store.search_items(
                conn, query, days=days, limit=limit, watch_terms=watch
            )
    except Exception as exc:
        return ToolError(f"finance-news search failed: {exc}")
    return {"query": query, "days": days, "items": items, "count": len(items)}


@plugin.tool(toolset=TOOLSET, emoji="📈", summary="Finance news for one ticker and its aliases")
def news_symbol(ctx: ToolCall, args: SymbolArgs) -> dict | ToolError:
    """Cached items from the last `days` days matching a ticker as a whole word, plus
    any aliases configured for it in the `symbol_aliases` setting (for example
    `NVDA=Nvidia, GPU; AAPL=Apple`) and a watchlist entry equal to the ticker. Matching
    is case-insensitive over title and summary. Returns ticker, aliases, items (same
    shape as news_latest) and count."""
    services = ctx.services
    ticker = " ".join(str(args.ticker or "").split())
    if not ticker:
        return ToolError("news_symbol needs a ticker.")
    days = _clamp_int(args.days, 7, 1, 3650)
    cfg = _config(services)
    try:
        with store.open_db(services.data_dir) as conn:
            watch = store.list_watch(conn)
            display, aliases = _symbol_terms(ticker, cfg, watch)
            terms = [display, *aliases]
            items = store.items_matching_terms(
                conn, terms, days=days, limit=50, watch_terms=watch
            )
    except Exception as exc:
        return ToolError(f"finance-news symbol failed: {exc}")
    return {"ticker": display, "aliases": aliases, "days": days, "items": items, "count": len(items)}


@plugin.tool(toolset=TOOLSET, emoji="📡", summary="Poll all enabled finance feeds for new items since a cursor")
def news_poll(ctx: ToolCall, args: PollArgs) -> dict | ToolError:
    """Fetch every enabled feed, store unseen items and return those first seen after
    the cursor, newest first. Call with no `since_cursor` to use (and advance) the
    saved cursor; the returned `cursor` is what the next run should pass, or simply
    omit it again. Each item has id, title, link, source, source_kind, published,
    summary, matched_watch and priority (high/normal). `errors` lists feeds that failed
    this run without stopping the others. With `deliver_text=true` the result also has
    `text`: one line per alert item, restricted to high-priority items when the
    `watch_only` setting is true (default) and empty when there is nothing to alert."""
    services = ctx.services
    try:
        return _run_poll(
            services,
            since_cursor=args.since_cursor,
            deliver_text=bool(args.deliver_text),
        )
    except ValueError as exc:
        return ToolError(str(exc))
    except Exception as exc:
        return ToolError(f"finance-news poll failed: {exc}")


# ── CLI ────────────────────────────────────────────────────────────────────────


def _format_item(item: dict, tz_name: str) -> str:
    when = _display_time(item["published"], tz_name)
    watch = f"  (watch: {', '.join(item['matched_watch'])})" if item["matched_watch"] else ""
    head = f"{when}  [{item['priority'].upper()}]  {item['title']} — {item['source']}{watch}"
    if item.get("link"):
        head += f"\n    {item['link']}"
    return head


@plugin.cli_command("finance-news", "Finance breaking-news stream: official feeds, watchlist, poll and schedule")
def finance_news_cli(ctx: CliContext, args) -> CliResult:
    subcommands = "sources, latest, watch, poll, schedule"
    return CliResult(
        "Finance News — official finance RSS/Atom feeds with watchlists, dedupe and priority scoring.\n"
        f"Subcommands: {subcommands}.\n"
        "Run `eva finance-news <subcommand> --help` for options."
    )


@plugin.cli_command("finance-news sources", "List configured feeds and their last poll status")
def finance_news_sources_cli(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    cfg = _config(services)
    try:
        with store.open_db(services.data_dir) as conn:
            sources = store.list_sources(conn)
    except Exception as exc:
        return CliResult(f"Could not read finance-news sources: {exc}", 1)
    if not sources:
        return CliResult("No finance-news sources configured. Add feeds with the news_sources tool.")
    lines = []
    for source in sources:
        state = "enabled " if source["enabled"] else "disabled"
        line = f"[{source['id']}] {state} {source['kind']:<8} {source['name']}  {source['url']}"
        if source["last_status"]:
            when = _display_time(source["last_polled_at"], cfg["timezone"]) if source["last_polled_at"] else ""
            line += f"  — last poll {source['last_status']} {when}".rstrip()
            if source["last_error"]:
                line += f": {source['last_error']}"
        lines.append(line)
    enabled = sum(1 for source in sources if source["enabled"])
    lines.append(f"{len(sources)} source(s), {enabled} enabled")
    return CliResult("\n".join(lines))


@plugin.cli_command(
    "finance-news latest",
    "Show the latest cached news items",
    arguments=(
        CliArgument("--limit", kind=int, default=20, help="Items to show (1-100, default 20)"),
        CliArgument("--source", help="Only this source name, kind or id"),
    ),
)
def finance_news_latest_cli(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    cfg = _config(services)
    limit = _clamp_int(args.get("limit"), 20, 1, 100)
    source = str(args.get("source") or "").strip() or None
    try:
        with store.open_db(services.data_dir) as conn:
            watch = store.list_watch(conn)
            items = store.latest_items(conn, limit=limit, source=source, watch_terms=watch)
    except Exception as exc:
        return CliResult(f"Could not read finance-news items: {exc}", 1)
    if not items:
        return CliResult("No items yet. Run `eva finance-news poll` to fetch the enabled feeds.")
    lines = [f"{len(items)} item(s), newest first:"]
    lines.extend(_format_item(item, cfg["timezone"]) for item in items)
    return CliResult("\n".join(lines))


@plugin.cli_command(
    "finance-news watch",
    "List, add or remove watchlist terms",
    arguments=(
        CliArgument("--add", repeat=True, help="Add a ticker/keyword (repeatable)"),
        CliArgument("--remove", repeat=True, help="Remove a ticker/keyword (repeatable)"),
    ),
)
def finance_news_watch_cli(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    added_terms = list(args.get("add") or ())
    removed_terms = list(args.get("remove") or ())
    try:
        with store.open_db(services.data_dir) as conn:
            notes: list[str] = []
            if added_terms:
                outcome = store.add_watch(conn, added_terms)
                if outcome["added"]:
                    notes.append("added: " + ", ".join(outcome["added"]))
                if outcome["skipped"]:
                    notes.append("already present: " + ", ".join(outcome["skipped"]))
            if removed_terms:
                outcome = store.remove_watch(conn, removed_terms)
                if outcome["removed"]:
                    notes.append("removed: " + ", ".join(outcome["removed"]))
                if outcome["missing"]:
                    notes.append("not found: " + ", ".join(outcome["missing"]))
            watch = store.list_watch(conn)
    except Exception as exc:
        return CliResult(f"Could not update the finance-news watchlist: {exc}", 1)
    lines = notes
    if watch:
        lines.append(f"{len(watch)} watch term(s): " + ", ".join(watch))
    else:
        lines.append("Watchlist is empty. Add terms with: eva finance-news watch --add NVDA --add CPI")
    return CliResult("\n".join(lines))


@plugin.cli_command("finance-news poll", "Fetch enabled feeds now and show new items")
def finance_news_poll_cli(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    cfg = _config(services)
    try:
        result = _run_poll(services, deliver_text=False)
    except Exception as exc:
        return CliResult(f"finance-news poll failed: {exc}", 1)
    lines = [
        f"Polled {result['sources_polled']} source(s): {result['new']} new item(s), "
        f"{result['high']} high priority."
    ]
    for item in result["items"][:50]:
        lines.append(_format_item(item, cfg["timezone"]))
    if len(result["items"]) > 50:
        lines.append(f"...and {len(result['items']) - 50} more.")
    if result["errors"]:
        lines.append(f"{len(result['errors'])} source error(s):")
        for error in result["errors"]:
            lines.append(f"- {error['source']} ({error['url']}): {error['error']}")
    return CliResult("\n".join(lines))


def _poll_prompt(cfg: dict) -> str:
    which = "high-priority " if cfg["watch_only"] else ""
    empty = f"Finance news: no new {which}items."
    return (
        "Poll the finance-news feeds and report new market-moving headlines. "
        "Call the news_poll tool with deliver_text=true and no since_cursor. "
        "Reply with the returned text exactly as given and nothing else. "
        f"If the text is empty, reply exactly: {empty}"
    )


@plugin.cli_command(
    "finance-news schedule",
    "Create or remove the Eva cron job that polls finance-news feeds",
    arguments=(
        CliArgument("--minutes", kind=int, help="Poll every N minutes (1-1440); default from poll_interval_minutes"),
        CliArgument("--off", flag=True, help="Remove the scheduled poll job"),
    ),
)
def finance_news_schedule_cli(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    cfg = _config(services)
    try:
        cron = services.cron
        jobs = [job for job in cron.list() if getattr(job, "name", "") == JOB_NAME]
    except Exception:
        return CliResult("not scheduled: Eva's cron service did not confirm it", 1)
    if args.get("off"):
        if not jobs:
            return CliResult("No finance-news poll job is scheduled.")
        try:
            for job in jobs:
                cron.remove(job.id)
        except Exception:
            return CliResult("not scheduled: Eva's cron service did not confirm it", 1)
        return CliResult(f"Removed the finance-news poll job ({len(jobs)}).")
    minutes = args.get("minutes")
    if minutes is None:
        minutes = cfg["poll_interval_minutes"]
    try:
        minutes = int(minutes)
    except (TypeError, ValueError):
        return CliResult("--minutes must be a whole number of minutes (1-1440).", 1)
    if not 1 <= minutes <= 1440:
        return CliResult("--minutes must be between 1 and 1440.", 1)
    try:
        job = cron.create(
            f"{minutes}m",
            _poll_prompt(cfg),
            name=JOB_NAME,
            deliver=cfg["deliver"] or None,
            timezone=_valid_tz_name(cfg["timezone"]),
        )
    except PermissionError:
        return CliResult("not scheduled: this is a cron run and cron.allow_agent_scheduling is off", 1)
    except ValueError as exc:
        return CliResult(f"not scheduled: {exc}", 1)
    except Exception:
        return CliResult("not scheduled: Eva's cron service did not confirm it", 1)
    # A new job is live; retire any previous finance-news poll jobs (a failure here
    # leaves the new job in place and is not worth failing the command for).
    for old in jobs:
        if old.id == job.id:
            continue
        try:
            cron.remove(old.id)
        except Exception:
            logger.warning("finance-news: could not remove previous poll job %s", old.id)
    return CliResult(f"Scheduled finance-news poll every {minutes} minute(s) (job {job.id}).")


__all__ = [
    "JOB_NAME",
    "LatestArgs",
    "PollArgs",
    "SearchArgs",
    "SourcesArgs",
    "SymbolArgs",
    "TOOLSET",
    "WatchArgs",
    "finance_news_cli",
    "news_latest",
    "news_poll",
    "news_search",
    "news_sources",
    "news_symbol",
    "news_watch",
    "plugin",
]
