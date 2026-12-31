"""Offline tests for the finance-news SQLite store: defaults, dedupe, watch, queries."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

UTC = timezone.utc
NOW = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)


def entry(title: str, link: str, summary: str = "", published: datetime | None = None) -> dict:
    return {
        "title": title,
        "link": link,
        "summary": summary,
        "published": published or NOW,
    }


def test_first_open_seeds_verified_defaults_once(store_module, tmp_path):
    data_dir = tmp_path / "data"
    with store_module.open_db(data_dir) as conn:
        sources = store_module.list_sources(conn)
    assert len(sources) == 6
    enabled = {source["url"] for source in sources if source["enabled"]}
    assert enabled == {
        "https://www.federalreserve.gov/feeds/press_monetary.xml",
        "https://www.sec.gov/news/pressreleases.rss",
        "https://www.bls.gov/feed/bls_latest.rss",
        "https://www.bea.gov/rss/news.xml",
    }
    assert {source["kind"] for source in sources} <= {"fed", "sec", "bls", "bea"}
    assert (data_dir / store_module.DB_NAME).is_file()

    # Removing every source is remembered: a later open does not re-seed.
    with store_module.open_db(data_dir) as conn:
        for source in store_module.list_sources(conn):
            store_module.remove_source(conn, str(source["id"]))
    with store_module.open_db(data_dir) as conn:
        assert store_module.list_sources(conn) == []


def test_source_registry_add_find_enable_and_remove(store_module, tmp_path):
    with store_module.open_db(tmp_path / "d") as conn:
        added = store_module.add_source(
            conn, "https://feeds.example.org/markets.xml", name="Example Markets", kind="user"
        )
        assert added["kind"] == "user" and added["enabled"] is True
        assert added["url"] == "https://feeds.example.org/markets.xml"

        # duplicate url (www / trailing slash / scheme variants canonicalise the same)
        for duplicate in (
            "https://www.feeds.example.org/markets.xml/",
            "http://feeds.example.org/markets.xml",
        ):
            try:
                store_module.add_source(conn, duplicate)
            except ValueError as exc:
                assert "already registered" in str(exc)
            else:
                raise AssertionError("duplicate feed URL was accepted")

        # duplicate name
        try:
            store_module.add_source(conn, "https://other.example.org/feed.xml", name="example markets")
        except ValueError as exc:
            assert "name" in str(exc)
        else:
            raise AssertionError("duplicate source name was accepted")

        # bad kind / bad url
        try:
            store_module.add_source(conn, "https://ok.example.org/feed.xml", kind="blog")
        except ValueError as exc:
            assert "kind" in str(exc)
        else:
            raise AssertionError("unknown kind was accepted")
        try:
            store_module.add_source(conn, "http://10.0.0.9/feed.xml")
        except ValueError:
            pass
        else:
            raise AssertionError("private feed URL was accepted")

        assert store_module.find_source(conn, "Example Markets")["id"] == added["id"]
        assert store_module.find_source(conn, str(added["id"]))["name"] == "Example Markets"
        assert store_module.find_source(conn, "https://www.feeds.example.org/markets.xml")["id"] == added["id"]
        assert store_module.find_source(conn, "Example Mark")["id"] == added["id"]  # unique part

        # default name comes from the host
        unnamed = store_module.add_source(conn, "https://feeds.example.net/rss.xml")
        assert unnamed["name"] == "feeds.example.net" and unnamed["kind"] == "user"
        # now "Example" is ambiguous (Example Markets and feeds.example.net)
        assert store_module.find_source(conn, "Example") is None
        assert store_module.find_source(conn, "nothing-like-this") is None

        disabled = store_module.set_enabled(conn, "Example Markets", False)
        assert disabled["enabled"] is False
        assert store_module.set_enabled(conn, "missing", True) is None

        removed = store_module.remove_source(conn, "Example Markets")
        assert removed is not None and removed["name"] == "Example Markets"
        assert store_module.remove_source(conn, "Example Markets") is None
        assert any(source["name"] == "feeds.example.net" for source in store_module.list_sources(conn))


def test_ingest_dedupes_by_canonical_link_and_normalised_title(store_module, tmp_path):
    now = datetime(2026, 12, 31, 21, 0, tzinfo=UTC)
    fed = {"id": 1, "name": "Federal Reserve - Monetary Policy", "kind": "fed"}
    other = {"id": 2, "name": "User feed", "kind": "user"}
    with store_module.open_db(tmp_path / "d") as conn:
        first = store_module.ingest_entries(
            conn,
            fed,
            [
                entry(
                    "Fed holds rates steady",
                    "https://www.federalreserve.gov/news/a/?utm_source=rss",
                    "First copy.",
                    now,
                ),
                entry("Second story", "https://www.federalreserve.gov/news/b", "", now),
            ],
            now,
        )
        assert first == 2

        # same link with a different title; same title with a different link; tracking variant
        again = store_module.ingest_entries(
            conn,
            other,
            [
                entry("Different title, same link", "http://federalreserve.gov/news/a?utm_medium=email", "", now),
                entry("fed holds RATES steady!", "https://other.example.org/reprint", "", now),
                entry("Second story", "https://www.federalreserve.gov/news/b/", "", now),
            ],
            now,
        )
        assert again == 0
        rows = conn.execute("SELECT * FROM items ORDER BY published_ts, title").fetchall()
        assert len(rows) == 2
        assert {row["source_name"] for row in rows} == {"Federal Reserve - Monetary Policy"}
        assert all(len(row["id"]) == 64 for row in rows)


def test_ingest_backfills_link_for_linkless_feed_and_ids_are_hashes(store_module, tmp_path):
    now = datetime(2026, 12, 31, 21, 0, tzinfo=UTC)
    census = {"id": 3, "name": "Census - News Releases", "kind": "user"}
    feed = {"id": 4, "name": "User feed", "kind": "user"}
    with store_module.open_db(tmp_path / "d") as conn:
        added = store_module.ingest_entries(
            conn,
            census,
            [entry("Population estimates released", "", "x", now)],
            now,
        )
        assert added == 1
        row = conn.execute("SELECT * FROM items").fetchone()
        assert len(row["id"]) == 64 and row["link"] == "" and row["canonical_link"] == ""

        added = store_module.ingest_entries(
            conn,
            feed,
            [entry("Population estimates released", "https://example.org/pop", "y", now)],
            now,
        )
        assert added == 0
        row = conn.execute("SELECT * FROM items").fetchone()
        assert row["link"] == "https://example.org/pop"
        assert conn.execute("SELECT COUNT(*) AS c FROM items").fetchone()["c"] == 1


def test_ingest_skips_entries_with_neither_title_nor_link(store_module, tmp_path):
    now = datetime(2026, 12, 31, 21, 0, tzinfo=UTC)
    feed = {"id": 1, "name": "Feed", "kind": "user"}
    with store_module.open_db(tmp_path / "d") as conn:
        assert store_module.ingest_entries(conn, feed, [{"title": "", "link": "", "summary": ""}], now) == 0
        assert store_module.ingest_entries(conn, feed, [{"title": "Only a title", "link": ""}], now) == 1
        row = conn.execute("SELECT * FROM items").fetchone()
        assert row["title"] == "Only a title" and row["link"] == ""


def test_watchlist_add_dedupe_remove_and_order(store_module, tmp_path):
    with store_module.open_db(tmp_path / "d") as conn:
        outcome = store_module.add_watch(conn, ["NVDA", "  cpi ", "NVDA", "rate cut", "", "Rate   Cut"])
        assert outcome["added"] == ["NVDA", "cpi", "rate cut"]
        assert outcome["skipped"] == ["NVDA", "Rate Cut"]
        assert store_module.list_watch(conn) == ["NVDA", "cpi", "rate cut"]

        outcome = store_module.remove_watch(conn, ["nvda", "FOMC"])
        assert outcome["removed"] == ["NVDA"] and outcome["missing"] == ["FOMC"]
        assert store_module.list_watch(conn) == ["cpi", "rate cut"]


def test_latest_items_only_from_enabled_sources_newest_first(store_module, tmp_path):
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    with store_module.open_db(tmp_path / "d") as conn:
        sources = {source["name"]: source for source in store_module.list_sources(conn)}
        user = store_module.add_source(
            conn, "https://feeds.example.org/x.xml", name="Example", kind="user"
        )
        store_module.ingest_entries(
            conn,
            sources["Federal Reserve - Monetary Policy"],
            [
                entry("Older Fed item", "https://www.federalreserve.gov/1", "", now - timedelta(hours=3)),
                entry("Newer Fed item", "https://www.federalreserve.gov/2", "", now - timedelta(hours=1)),
            ],
            now,
        )
        store_module.ingest_entries(
            conn,
            user,
            [entry("User feed item", "https://feeds.example.org/1", "", now)],
            now,
        )
        items = store_module.latest_items(conn, limit=10, watch_terms=["fed"])
        assert [item["title"] for item in items] == [
            "User feed item",
            "Newer Fed item",
            "Older Fed item",
        ]
        assert items[0]["priority"] == "normal" and items[0]["matched_watch"] == []
        assert items[1]["matched_watch"] == ["fed"] and items[1]["priority"] == "high"
        assert [
            item["title"]
            for item in store_module.latest_items(conn, limit=10, source="fed", watch_terms=[])
        ] == ["Newer Fed item", "Older Fed item"]
        assert [
            item["title"]
            for item in store_module.latest_items(conn, limit=10, source="Example", watch_terms=[])
        ] == ["User feed item"]
        assert len(store_module.latest_items(conn, limit=1, watch_terms=[])) == 1

        store_module.set_enabled(conn, "Example", False)
        items = store_module.latest_items(conn, limit=10, watch_terms=[])
        assert [item["title"] for item in items] == ["Newer Fed item", "Older Fed item"]
        assert store_module.latest_items(conn, limit=10, source="Example", watch_terms=[]) == []


def test_search_items_substring_and_days_window(store_module, tmp_path):
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    with store_module.open_db(tmp_path / "d") as conn:
        source = store_module.add_source(
            conn, "https://feeds.example.org/x.xml", name="Example", kind="user"
        )
        store_module.ingest_entries(
            conn,
            source,
            [
                entry(
                    "Chipmaker beats estimates",
                    "https://example.org/1",
                    "Guidance raised",
                    now - timedelta(days=1),
                ),
                entry("Old chipmaker story", "https://example.org/2", "", now - timedelta(days=20)),
            ],
            now,
        )
        hits = store_module.search_items(conn, "CHIPMAKER", days=7, limit=10, watch_terms=[], now=now)
        assert [item["title"] for item in hits] == ["Chipmaker beats estimates"]
        hits = store_module.search_items(conn, "guidance raised", days=7, limit=10, watch_terms=[], now=now)
        assert hits[0]["title"] == "Chipmaker beats estimates"
        assert len(store_module.search_items(conn, "chipmaker", days=30, limit=10, watch_terms=[], now=now)) == 2
        assert len(store_module.search_items(conn, "chipmaker", days=30, limit=1, watch_terms=[], now=now)) == 1
        assert store_module.search_items(conn, "   ", days=7, limit=10, watch_terms=[], now=now) == []


def test_items_matching_terms_for_symbol_and_aliases(store_module, tmp_path):
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    with store_module.open_db(tmp_path / "d") as conn:
        source = store_module.add_source(
            conn, "https://feeds.example.org/x.xml", name="Example", kind="user"
        )
        store_module.ingest_entries(
            conn,
            source,
            [
                entry("Nvidia unveils new GPU", "https://example.org/1", "", now - timedelta(days=1)),
                entry("NVDA falls after guidance", "https://example.org/2", "", now - timedelta(days=2)),
                entry("AMD launches chip", "https://example.org/3", "", now - timedelta(days=3)),
                entry("NVDAX is not a ticker", "https://example.org/4", "", now - timedelta(days=4)),
            ],
            now,
        )
        watch = ["NVDA", "GPU"]
        items = store_module.items_matching_terms(
            conn, ["NVDA", "Nvidia"], days=7, limit=50, watch_terms=watch, now=now
        )
        assert [item["title"] for item in items] == [
            "Nvidia unveils new GPU",
            "NVDA falls after guidance",
        ]
        assert items[0]["matched_watch"] == ["GPU"]
        assert items[1]["matched_watch"] == ["NVDA"]
        assert "NVDAX is not a ticker" not in [item["title"] for item in items]
        assert store_module.items_matching_terms(conn, [], days=7, limit=50, watch_terms=watch, now=now) == []


def test_items_since_filters_on_first_seen(store_module, tmp_path):
    t0 = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    feed = {"id": 1, "name": "Feed", "kind": "user"}
    with store_module.open_db(tmp_path / "d") as conn:
        store_module.ingest_entries(conn, feed, [entry("First", "https://example.org/1", "", t0)], t0)
        store_module.ingest_entries(
            conn,
            feed,
            [entry("Second", "https://example.org/2", "", t0 - timedelta(days=30))],
            t0 + timedelta(minutes=5),
        )
        assert [item["title"] for item in store_module.items_since(conn, None, [])] == ["First", "Second"]
        assert [
            item["title"] for item in store_module.items_since(conn, t0.timestamp(), [])
        ] == ["Second"]
        assert store_module.items_since(conn, (t0 + timedelta(minutes=10)).timestamp(), []) == []
