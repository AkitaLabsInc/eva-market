"""Offline SDK TestHost suite for finance-news tools, polling and CLI (no network)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from hermes_sdk import CronJob, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from conftest import PLUGIN_ID, fixture_bytes

UTC = timezone.utc
FED = "https://www.federalreserve.gov/feeds/press_monetary.xml"
SEC = "https://www.sec.gov/news/pressreleases.rss"
BLS = "https://www.bls.gov/feed/bls_latest.rss"
BEA = "https://www.bea.gov/rss/news.xml"
USER = "https://feeds.example.org/markets.xml"
ITEM_KEYS = {
    "id",
    "title",
    "link",
    "source",
    "source_kind",
    "published",
    "summary",
    "matched_watch",
    "priority",
}


class FakeCron:
    """Minimal CronService recording creates/removes; optionally fails creates."""

    def __init__(self, *, fail: BaseException | None = None):
        self.fail = fail
        self.jobs: dict[str, CronJob] = {}
        self.created: list[dict] = []
        self.removed: list[str] = []
        self._next = 0

    def create(
        self,
        schedule,
        prompt,
        *,
        name=None,
        deliver=None,
        skills=(),
        repeat=None,
        paused=False,
        paused_reason=None,
        timezone=None,
        enabled_toolsets=None,
    ):
        call = {
            "schedule": schedule,
            "prompt": prompt,
            "name": name,
            "deliver": deliver,
            "skills": tuple(skills),
            "repeat": repeat,
            "timezone": timezone,
        }
        self.created.append(call)
        if self.fail is not None:
            raise self.fail
        self._next += 1
        job_id = f"job{self._next:09d}"
        job = CronJob(
            id=job_id,
            name=name or "",
            prompt=prompt,
            schedule=schedule,
            skills=tuple(skills),
            deliver=deliver or "local",
            state="scheduled",
            next_run_at=schedule,
            last_run_at=None,
            last_status=None,
            timezone=timezone,
        )
        self.jobs[job_id] = job
        return job

    def remove(self, job_id):
        self.removed.append(job_id)
        if job_id not in self.jobs:
            raise LookupError(job_id)
        del self.jobs[job_id]

    def get(self, job_id):
        return self.jobs.get(job_id)

    def list(self):
        return tuple(self.jobs.values())

    def preview_next_run(self, schedule, *, timezone=None):
        return None

    def delivery_platforms(self, job_id=None):
        return None

    @property
    def agent_scheduling_allowed(self):
        return True


def make_host(plugin_module, *, settings=None, cron=None):
    cfg = {"timezone": "UTC"}
    if settings:
        cfg.update(settings)
    services = FakeServices(settings=cfg, cron=cron, session_id="chat-1")
    return TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)


def stub_fetch(monkeypatch, news_module, feeds):
    """Replace news.fetch_entries with an in-memory feed table keyed by URL."""
    calls: list[str] = []

    def fake_fetch(url, *, max_items=50, summary_chars=400, now=None, timeout=20.0):
        calls.append(url)
        value = feeds.get(url)
        if isinstance(value, Exception):
            raise value
        if not value:
            return []
        entries = []
        for raw in value:
            item = dict(raw)
            item.setdefault("published", now)
            item["summary"] = news_module.truncate(
                news_module.strip_html(item.get("summary", "")), summary_chars
            )
            entries.append(item)
        entries.sort(key=lambda item: item["published"], reverse=True)
        return entries[:max_items]

    monkeypatch.setattr(news_module, "fetch_entries", fake_fetch)
    return calls


def item(title, link, *, hours_ago=1.0, summary="", now=None):
    moment = now or datetime.now(UTC)
    return {
        "title": title,
        "link": link,
        "summary": summary,
        "published": moment - timedelta(hours=hours_ago),
    }


# ── sources / watch tools ──────────────────────────────────────────────────────


def test_news_sources_tool_lifecycle_and_validation(plugin_module):
    host = make_host(plugin_module)
    with host:
        listed = host.call_tool("news_sources", {"action": "list"})
        assert listed["count"] == 6
        assert {source["kind"] for source in listed["sources"]} <= {"fed", "sec", "bls", "bea"}
        assert sum(1 for source in listed["sources"] if source["enabled"]) == 4
        assert all(set(source) == {"id", "name", "url", "kind", "enabled", "last_polled_at", "last_status", "last_error"} for source in listed["sources"])

        added = host.call_tool(
            "news_sources",
            {"action": "add", "url": USER, "name": "Example Markets", "kind": "user"},
        )
        assert added["action"] == "add"
        assert added["source"]["name"] == "Example Markets"
        assert added["source"]["enabled"] is True and added["source"]["kind"] == "user"

        duplicate = host.call_tool("news_sources", {"action": "add", "url": "https://www.feeds.example.org/markets.xml/"})
        assert isinstance(duplicate, ToolError) and "already registered" in duplicate.message

        private = host.call_tool("news_sources", {"action": "add", "url": "http://10.0.0.9/feed.xml"})
        assert isinstance(private, ToolError) and "Private feed hosts" in private.message

        bad_kind = host.call_tool(
            "news_sources", {"action": "add", "url": "https://ok.example.org/feed.xml", "kind": "blog"}
        )
        assert isinstance(bad_kind, ToolError) and "kind" in bad_kind.message

        disabled = host.call_tool("news_sources", {"action": "disable", "name": "Example Markets"})
        assert disabled["source"]["enabled"] is False
        enabled = host.call_tool("news_sources", {"action": "enable", "name": "Example Markets"})
        assert enabled["source"]["enabled"] is True

        removed = host.call_tool("news_sources", {"action": "remove", "url": USER})
        assert removed["removed"]["name"] == "Example Markets"
        missing = host.call_tool("news_sources", {"action": "remove", "name": "Example Markets"})
        assert isinstance(missing, ToolError) and "No source matches" in missing.message

        # a curated default can be disabled, and stays disabled
        off = host.call_tool("news_sources", {"action": "disable", "name": "BLS - Latest Economic Indicators"})
        assert off["source"]["enabled"] is False
        still = host.call_tool("news_sources", {"action": "list"})
        assert sum(1 for source in still["sources"] if source["enabled"]) == 3


def test_tool_argument_schema_rejects_unknown_action(plugin_module):
    host = make_host(plugin_module)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("news_sources", {"action": "explode"})
        with pytest.raises(ArgumentError):
            host.call_tool("news_watch", {"action": "explode"})


def test_news_watch_tool_list_add_remove(plugin_module):
    host = make_host(plugin_module)
    with host:
        assert host.call_tool("news_watch", {"action": "list"}) == {"watch": [], "count": 0}
        added = host.call_tool(
            "news_watch", {"action": "add", "keywords_or_tickers": ["NVDA", "rate cut", "NVDA"]}
        )
        assert added["added"] == ["NVDA", "rate cut"] and added["skipped"] == []
        assert added["watch"] == ["NVDA", "rate cut"] and added["count"] == 2
        listed = host.call_tool("news_watch", {"action": "list"})
        assert listed == {"watch": ["NVDA", "rate cut"], "count": 2}
        removed = host.call_tool("news_watch", {"action": "remove", "keywords_or_tickers": "nvda, FOMC"})
        assert removed["removed"] == ["NVDA"] and removed["missing"] == ["FOMC"]
        assert removed["watch"] == ["rate cut"]
        empty = host.call_tool("news_watch", {"action": "add"})
        assert isinstance(empty, ToolError) and "needs keywords_or_tickers" in empty.message


# ── polling ────────────────────────────────────────────────────────────────────


def test_news_poll_ingests_dedupes_scores_and_advances_cursor(plugin_module, news_module, monkeypatch):
    now = datetime.now(UTC)
    feeds = {
        FED: [
            {
                "title": "Federal Reserve issues FOMC statement",
                "link": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm",
                "summary": "The Committee decided to lower the target range for the federal funds rate.",
                "published": datetime(2026, 12, 9, 19, 0, tzinfo=UTC),
            },
            {
                "title": "Minutes of the FOMC, December 8-9, 2026",
                "link": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261230a.htm",
                "summary": "Minutes.",
                "published": datetime(2026, 12, 30, 19, 0, tzinfo=UTC),
            },
        ],
        SEC: [
            {
                "title": "SEC charges firm in $68 million fraud",
                "link": "https://www.sec.gov/newsroom/press-releases/2026-137",
                "summary": "Fraud case with asset freeze.",
                "published": datetime(2026, 12, 21, 16, 52, 41, tzinfo=UTC),
            },
            {  # duplicate of a Fed item by normalised title, different link
                "title": "federal reserve ISSUES fomc statement!",
                "link": "https://other.example.org/reprint",
                "summary": "dup",
                "published": datetime(2026, 12, 9, 20, 0, tzinfo=UTC),
            },
        ],
        BLS: [
            {
                "title": "Major Economic Indicators Latest Numbers",
                "link": "https://www.bls.gov/bls/",
                "summary": "Consumer Price Index (CPI): -0.1% in Nov 2026. Payroll Employment: -6,000(p).",
                "published": now - timedelta(hours=4),
            }
        ],
        BEA: [
            {
                "title": "Personal Income and Outlays, November 2026",
                "link": "https://www.bea.gov/news/2026/personal-income-and-outlays-november-2026",
                "summary": "Inflation eased; consumer spending rose.",
                "published": now - timedelta(hours=6),
            }
        ],
    }
    calls = stub_fetch(monkeypatch, news_module, feeds)
    host = make_host(plugin_module)  # watch_only defaults to true
    try:
        with host:
            watch = host.call_tool("news_watch", {"action": "add", "keywords_or_tickers": ["CPI", "NVDA"]})
            assert watch["watch"] == ["CPI", "NVDA"]

            first = host.call_tool("news_poll", {})
            assert first["errors"] == []
            assert first["sources_polled"] == 4
            assert set(calls) == {FED, SEC, BLS, BEA}
            assert first["new"] == 5  # 2 Fed + 1 SEC (duplicate dropped) + BLS + BEA
            assert first["high"] == 1  # only the BLS item (official + CPI watch hit)
            assert first["cursor"].endswith("Z") and len(first["cursor"]) > 20

            published = [entry["published"] for entry in first["items"]]
            assert published == sorted(published, reverse=True)
            by_title = {entry["title"]: entry for entry in first["items"]}
            assert all(set(entry) == ITEM_KEYS for entry in first["items"])

            bls = by_title["Major Economic Indicators Latest Numbers"]
            assert bls["source"] == "BLS - Latest Economic Indicators"
            assert bls["source_kind"] == "bls"
            assert bls["matched_watch"] == ["CPI"] and bls["priority"] == "high"

            fed = by_title["Federal Reserve issues FOMC statement"]
            assert fed["source_kind"] == "fed" and fed["priority"] == "normal"
            assert fed["matched_watch"] == [] and len(fed["id"]) == 64

            bea = by_title["Personal Income and Outlays, November 2026"]
            assert bea["source_kind"] == "bea" and bea["priority"] == "normal"

            # the normalised-title duplicate from SEC never entered the cache
            assert sum(1 for entry in first["items"] if "fomc statement" in entry["title"].lower()) == 1

            # second poll with unchanged feeds: nothing new, cursor advances, no text
            second = host.call_tool("news_poll", {"deliver_text": True})
            assert second["new"] == 0 and second["items"] == [] and second["high"] == 0
            assert second["text"] == "" and "text" in second
            assert second["cursor"] != first["cursor"] and second["cursor"] > first["cursor"]
            assert "errors" in second and second["errors"] == []
    finally:
        host.dispose()


def test_poll_alert_text_defaults_to_high_priority_only(plugin_module, news_module, monkeypatch):
    now = datetime.now(UTC)
    feeds = {
        FED: [
            {
                "title": "Federal Reserve announces emergency rate cut",
                "link": "https://www.federalreserve.gov/em",
                "summary": "Emergency action.",
                "published": now - timedelta(minutes=30),
            }
        ],
        SEC: [
            {
                "title": "SEC charges adviser with fraud",
                "link": "https://www.sec.gov/1",
                "summary": "Fraud case.",
                "published": now - timedelta(hours=1),
            }
        ],
        BLS: [],
        BEA: [],
    }
    stub_fetch(monkeypatch, news_module, feeds)
    host = make_host(plugin_module)
    try:
        with host:
            result = host.call_tool("news_poll", {"deliver_text": True})
            assert result["new"] == 2 and result["high"] == 1
            assert len(result["items"]) == 2  # structured items keep everything
            text = result["text"]
            assert text.startswith("Finance news: 1 new item(s), 1 high priority")
            assert "emergency rate cut" in text and "[HIGH]" in text
            assert "SEC charges adviser" not in text
            assert "https://www.federalreserve.gov/em" in text

            # a normal-only poll yields an empty alert line under watch_only
            feeds[BLS] = [
                {
                    "title": "Quiet BLS update",
                    "link": "https://www.bls.gov/bls/",
                    "summary": "No market-moving terms here.",
                    "published": now,
                }
            ]
            second = host.call_tool("news_poll", {"deliver_text": True})
            assert second["new"] == 1 and second["high"] == 0
            assert second["text"] == ""
    finally:
        host.dispose()


def test_watch_only_false_puts_every_new_item_in_alert_text(plugin_module, news_module, monkeypatch):
    now = datetime.now(UTC)
    feeds = {
        FED: [],
        SEC: [
            {
                "title": "SEC charges adviser with fraud",
                "link": "https://www.sec.gov/1",
                "summary": "Fraud case.",
                "published": now - timedelta(hours=1),
            }
        ],
        BLS: [],
        BEA: [],
    }
    stub_fetch(monkeypatch, news_module, feeds)
    host = make_host(plugin_module, settings={"watch_only": False})
    try:
        with host:
            result = host.call_tool("news_poll", {"deliver_text": True})
            assert result["new"] == 1 and result["high"] == 0
            assert result["text"].startswith("Finance news: 1 new item(s), 0 high priority")
            assert "[NORMAL]" in result["text"] and "SEC charges adviser" in result["text"]
            assert "https://www.sec.gov/1" in result["text"]
            # deliver_text false omits the text field entirely
            plain = host.call_tool("news_poll", {})
            assert "text" not in plain
    finally:
        host.dispose()


def test_poll_incremental_delivery_errors_and_explicit_cursor(plugin_module, news_module, monkeypatch):
    now = datetime.now(UTC)
    feeds = {
        FED: [
            {
                "title": "Fed publishes first statement",
                "link": "https://www.federalreserve.gov/one",
                "summary": "First.",
                "published": now - timedelta(hours=2),
            }
        ],
        SEC: RuntimeError("boom"),
        BLS: [],
        BEA: [],
    }
    stub_fetch(monkeypatch, news_module, feeds)
    host = make_host(plugin_module)
    try:
        with host:
            first = host.call_tool("news_poll", {})
            assert first["new"] == 1
            assert first["errors"] == [
                {"source": "SEC - Press Releases", "url": SEC, "error": "boom"}
            ]
            sources = host.call_tool("news_sources", {"action": "list"})["sources"]
            sec = next(source for source in sources if source["url"] == SEC)
            assert sec["last_status"] == "error" and sec["last_error"] == "boom"
            fed = next(source for source in sources if source["url"] == FED)
            assert fed["last_status"] == "ok" and fed["last_error"] is None

            # SEC recovers with one new item
            feeds[SEC] = [
                {
                    "title": "SEC charges first adviser",
                    "link": "https://www.sec.gov/first",
                    "summary": "New.",
                    "published": now - timedelta(minutes=20),
                }
            ]
            second = host.call_tool("news_poll", {})
            assert [entry["title"] for entry in second["items"]] == ["SEC charges first adviser"]
            assert second["errors"] == []

            third = host.call_tool("news_poll", {})
            assert third["new"] == 0 and third["items"] == []

            # an explicit older cursor replays what was first seen after it
            replay = host.call_tool("news_poll", {"since_cursor": first["cursor"]})
            assert [entry["title"] for entry in replay["items"]] == ["SEC charges first adviser"]

            # a malformed cursor is refused without touching state
            bad = host.call_tool("news_poll", {"since_cursor": "yesterday"})
            assert isinstance(bad, ToolError) and "since_cursor" in bad.message

            # a future cursor does not rewind the stored cursor or replay items
            future = host.call_tool("news_poll", {"since_cursor": "2999-01-01T00:00:00Z"})
            assert future["new"] == 0
            steady = host.call_tool("news_poll", {})
            assert steady["new"] == 0 and steady["items"] == []
    finally:
        host.dispose()


def test_poll_with_real_fixture_feeds_end_to_end(plugin_module, news_module, monkeypatch):
    fixtures = {
        FED: fixture_bytes("fed_monetary.xml"),
        SEC: fixture_bytes("sec_press.xml"),
        BLS: fixture_bytes("bls_latest.xml"),
        BEA: fixture_bytes("bea_news.xml"),
    }
    monkeypatch.setattr(news_module, "fetch_feed_bytes", lambda url, timeout=20.0: fixtures[url])
    host = make_host(plugin_module)
    try:
        with host:
            result = host.call_tool("news_poll", {})
            assert result["errors"] == []
            assert result["new"] == 7  # 2 Fed + 2 SEC + 1 BLS + 2 BEA
            titles = [entry["title"] for entry in result["items"]]
            assert "Minutes of the Federal Open Market Committee, December 8-9, 2026" in titles
            assert "Major Economic Indicators Latest Numbers" in titles
            assert all(len(entry["summary"]) <= 400 for entry in result["items"])
            assert all(entry["published"].endswith("Z") for entry in result["items"])
            bls = next(entry for entry in result["items"] if entry["source_kind"] == "bls")
            assert bls["published"] == "2026-12-30T15:02:04Z"
            assert len(bls["summary"]) <= 400 and "Consumer Price Index (CPI):" in bls["summary"]
            latest = host.call_tool("news_latest", {"limit": 3})
            assert latest["count"] == 3
            assert latest["items"][0]["title"].startswith("Minutes of the Federal Open Market Committee")
    finally:
        host.dispose()


def test_settings_limit_items_summary_chars_and_shape_results(plugin_module, news_module, monkeypatch):
    now = datetime.now(UTC)
    long_summary = "<p>" + "word " * 200 + "</p>"
    feeds = {
        FED: [
            item(f"Fed item {index}", f"https://www.federalreserve.gov/{index}", hours_ago=index, summary=long_summary, now=now)
            for index in range(1, 6)
        ],
        SEC: [],
        BLS: [],
        BEA: [],
    }
    stub_fetch(monkeypatch, news_module, feeds)
    host = make_host(plugin_module, settings={"summary_chars": 60, "max_items_per_source": 3})
    try:
        with host:
            result = host.call_tool("news_poll", {})
            assert result["new"] == 3
            assert all(len(entry["summary"]) <= 60 for entry in result["items"])
            assert all("<p>" not in entry["summary"] for entry in result["items"])
    finally:
        host.dispose()


# ── latest / search / symbol ───────────────────────────────────────────────────


def test_latest_search_symbol_tools_and_aliases(plugin_module, news_module, monkeypatch):
    now = datetime.now(UTC)
    feeds = {
        FED: [],
        SEC: [],
        BLS: [],
        BEA: [
            {
                "title": "Personal Income and Outlays, November 2026",
                "link": "https://www.bea.gov/news/1",
                "summary": "PCE inflation eased; consumer spending rose.",
                "published": now - timedelta(hours=2),
            }
        ],
    }
    stub_fetch(monkeypatch, news_module, feeds)
    host = make_host(plugin_module, settings={"symbol_aliases": "PCE=personal consumption; NVDA=Nvidia, GPU"})
    try:
        with host:
            added = host.call_tool("news_watch", {"action": "add", "keywords_or_tickers": "inflation, NVDA"})
            assert added["added"] == ["inflation", "NVDA"]
            poll = host.call_tool("news_poll", {})
            assert poll["new"] == 1
            bea = poll["items"][0]
            assert bea["priority"] == "high" and bea["matched_watch"] == ["inflation"]
            assert bea["source_kind"] == "bea"

            latest = host.call_tool("news_latest", {"limit": 5})
            assert latest["count"] == 1
            assert latest["items"][0]["title"] == "Personal Income and Outlays, November 2026"
            assert latest["items"][0]["priority"] == "high"
            assert host.call_tool("news_latest", {"limit": 5, "source": "bea"})["count"] == 1
            assert host.call_tool("news_latest", {"limit": 5, "source": "sec"})["count"] == 0
            assert host.call_tool("news_latest", {"limit": 5, "source": "BEA - News Releases"})["count"] == 1

            search = host.call_tool("news_search", {"query": "PCE", "days": 7})
            assert search["count"] == 1 and search["items"][0]["id"] == bea["id"]
            assert search["query"] == "PCE" and search["days"] == 7
            assert host.call_tool("news_search", {"query": "unrelated", "days": 7})["count"] == 0
            blank = host.call_tool("news_search", {"query": "   "})
            assert isinstance(blank, ToolError) and "query" in blank.message

            symbol = host.call_tool("news_symbol", {"ticker": "PCE", "days": 7})
            assert symbol["ticker"] == "PCE"
            assert symbol["aliases"] == ["personal consumption"]
            assert symbol["count"] == 1 and symbol["items"][0]["id"] == bea["id"]

            # a user feed with a ticker alias
            host.call_tool(
                "news_sources", {"action": "add", "url": USER, "name": "Example Markets", "kind": "user"}
            )
            feeds[USER] = [
                {
                    "title": "Nvidia unveils new GPU",
                    "link": "https://feeds.example.org/gpu",
                    "summary": "NVDA shares rise.",
                    "published": now - timedelta(minutes=5),
                }
            ]
            poll2 = host.call_tool("news_poll", {})
            assert poll2["new"] == 1
            nvda = host.call_tool("news_symbol", {"ticker": "NVDA", "days": 7})
            assert nvda["ticker"] == "NVDA" and nvda["aliases"] == ["Nvidia", "GPU"]
            assert nvda["count"] == 1
            assert nvda["items"][0]["title"] == "Nvidia unveils new GPU"
            assert nvda["items"][0]["priority"] == "normal"  # user feed (0) + watch NVDA (2)
    finally:
        host.dispose()


# ── CLI ────────────────────────────────────────────────────────────────────────


def test_cli_parent_sources_watch_latest_and_poll(plugin_module, news_module, monkeypatch):
    now = datetime.now(UTC)
    feeds = {
        FED: [
            {
                "title": "Federal Reserve issues FOMC statement",
                "link": "https://www.federalreserve.gov/1",
                "summary": "Rate cut discussed; inflation.",
                "published": now - timedelta(hours=1),
            }
        ],
        SEC: [],
        BLS: [],
        BEA: [],
    }
    stub_fetch(monkeypatch, news_module, feeds)
    host = make_host(plugin_module, settings={"timezone": "America/New_York"})
    try:
        with host:
            parent = host.run_command("finance-news", [])
            assert parent.status == 0 and "sources, latest, watch, poll, schedule" in parent.text

            sources = host.run_command("finance-news sources", [])
            assert sources.status == 0
            assert "Federal Reserve - Monetary Policy" in sources.text
            assert "6 source(s), 4 enabled" in sources.text

            empty = host.run_command("finance-news latest", [])
            assert empty.status == 0 and "No items yet" in empty.text

            watched = host.run_command("finance-news watch", ["--add", "rate cut", "--add", "CPI"])
            assert watched.status == 0 and "added: rate cut, CPI" in watched.text
            listed = host.run_command("finance-news watch", [])
            assert "2 watch term(s): rate cut, CPI" in listed.text
            removed = host.run_command("finance-news watch", ["--remove", "CPI"])
            assert "removed: CPI" in removed.text

            polled = host.run_command("finance-news poll", [])
            assert polled.status == 0
            assert "Polled 4 source(s): 1 new item(s), 1 high priority." in polled.text
            assert "[HIGH]" in polled.text and "(watch: rate cut)" in polled.text
            assert "https://www.federalreserve.gov/1" in polled.text

            latest = host.run_command("finance-news latest", ["--limit", "1"])
            assert latest.status == 0 and "1 item(s), newest first:" in latest.text
            assert "Federal Reserve issues FOMC statement" in latest.text
            assert "[HIGH]" in latest.text and "(watch: rate cut)" in latest.text
            assert "EST" in latest.text or "EDT" in latest.text  # America/New_York display timezone

            filtered = host.run_command("finance-news latest", ["--source", "sec"])
            assert filtered.status == 0 and "No items yet" in filtered.text

            again = host.run_command("finance-news poll", [])
            assert again.status == 0 and "0 new item(s)" in again.text
    finally:
        host.dispose()


def test_cli_schedule_creates_replaces_and_removes_cron_job(plugin_module):
    cron = FakeCron()
    host = make_host(
        plugin_module,
        cron=cron,
        settings={"deliver": "telegram", "timezone": "America/New_York"},
    )
    try:
        with host:
            result = host.run_command("finance-news schedule", ["--minutes", "30"])
            assert result.status == 0 and "every 30 minute(s)" in result.text
            assert len(cron.jobs) == 1
            call = cron.created[0]
            assert call["name"] == "finance-news-poll"
            assert call["schedule"] == "30m"
            assert call["deliver"] == "telegram"
            assert call["timezone"] == "America/New_York"
            assert "news_poll" in call["prompt"] and "deliver_text=true" in call["prompt"]
            first_job = next(iter(cron.jobs))

            second = host.run_command("finance-news schedule", ["--minutes", "60"])
            assert second.status == 0 and len(cron.jobs) == 1
            assert cron.removed == [first_job]
            assert cron.created[1]["schedule"] == "60m"

            off = host.run_command("finance-news schedule", ["--off"])
            assert off.status == 0 and cron.jobs == {}
            assert "No finance-news poll job is scheduled" in host.run_command("finance-news schedule", ["--off"]).text
    finally:
        host.dispose()


def test_cli_schedule_uses_interval_setting_and_validates_minutes(plugin_module):
    cron = FakeCron()
    host = make_host(plugin_module, cron=cron, settings={"poll_interval_minutes": 20})
    try:
        with host:
            created = host.run_command("finance-news schedule", [])
            assert created.status == 0
            assert cron.created[0]["schedule"] == "20m"
            assert cron.created[0]["deliver"] is None
            bad = host.run_command("finance-news schedule", ["--minutes", "0"])
            assert bad.status == 1 and "between 1 and 1440" in bad.text
            bad = host.run_command("finance-news schedule", ["--minutes", "1441"])
            assert bad.status == 1
    finally:
        host.dispose()


def test_cli_schedule_guards_permission_errors_and_missing_cron(plugin_module):
    denied = FakeCron(fail=PermissionError("scheduled runs may not create cron jobs"))
    host = make_host(plugin_module, cron=denied)
    try:
        with host:
            result = host.run_command("finance-news schedule", ["--minutes", "15"])
            assert result.status == 1
            assert "not scheduled: this is a cron run and cron.allow_agent_scheduling is off" in result.text
    finally:
        host.dispose()

    host2 = make_host(plugin_module)  # FakeServices with no cron service
    try:
        with host2:
            result = host2.run_command("finance-news schedule", ["--minutes", "15"])
            assert result.status == 1
            assert "not scheduled: Eva's cron service did not confirm it" in result.text
    finally:
        host2.dispose()


def test_cli_poll_reports_source_errors(plugin_module, news_module, monkeypatch):
    feeds = {FED: [], SEC: RuntimeError("The feed answered HTTP 503."), BLS: [], BEA: []}
    stub_fetch(monkeypatch, news_module, feeds)
    host = make_host(plugin_module)
    try:
        with host:
            result = host.run_command("finance-news poll", [])
            assert result.status == 0
            assert "Polled 4 source(s): 0 new item(s), 0 high priority." in result.text
            assert "1 source error(s):" in result.text
            assert "The feed answered HTTP 503." in result.text
    finally:
        host.dispose()
