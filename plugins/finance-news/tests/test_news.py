"""Offline tests for finance-news feed parsing, normalisation, scoring and fetch guards.

Every fixture under tests/fixtures is a trimmed copy of a real feed captured on
2026-12-31 (first 1-2 entries), plus small synthetic Atom/RDF and broken samples.
No test touches the network: HTTP is replaced by fakes where a fetch is exercised.
"""

from __future__ import annotations

import gzip
import socket
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from conftest import fixture_bytes

UTC = timezone.utc
FETCHED = datetime(2026, 12, 31, 21, 0, 0, tzinfo=UTC)


# ── real-feed fixtures ─────────────────────────────────────────────────────────


def test_parse_fed_monetary_rss(news_module):
    items = news_module.parse_feed(fixture_bytes("fed_monetary.xml"), fetched_at=FETCHED)
    assert len(items) == 2
    first = items[0]
    assert first["title"] == "Minutes of the Federal Open Market Committee, December 8-9, 2026"
    assert (
        first["link"]
        == "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261230a.htm"
    )
    assert first["summary"].startswith("Minutes of the Federal Open Market Committee")
    assert first["published"] == datetime(2026, 12, 30, 19, 0, tzinfo=UTC)
    assert items[1]["title"] == "Federal Reserve issues FOMC statement"


def test_parse_sec_press_normalises_title_and_timezone(news_module):
    items = news_module.parse_feed(fixture_bytes("sec_press.xml"), fetched_at=FETCHED)
    assert len(items) == 2
    title = items[0]["title"]
    assert title.startswith("SEC Charges Broad Street Capital Markets")
    assert "\n" not in title and title == title.strip()
    assert items[0]["published"] == datetime(2026, 12, 21, 16, 52, 41, tzinfo=UTC)
    assert items[0]["summary"].startswith("The Securities and Exchange Commission today charged Holmdel")
    assert len(items[0]["summary"]) <= 400
    assert items[1]["published"] == datetime(2026, 12, 18, 21, 12, 39, tzinfo=UTC)


def test_parse_bls_strips_html_summary(news_module):
    items = news_module.parse_feed(fixture_bytes("bls_latest.xml"), fetched_at=FETCHED)
    assert len(items) == 1
    item = items[0]
    assert item["title"] == "Major Economic Indicators Latest Numbers"
    assert item["published"] == datetime(2026, 12, 30, 15, 2, 4, tzinfo=UTC)
    assert "<" not in item["summary"] and "&" not in item["summary"]
    assert "Consumer Price Index (CPI):" in item["summary"]
    assert "Payroll Employment:" in item["summary"]
    assert "News Release" in item["summary"]  # anchor text kept, tags dropped
    assert "  " not in item["summary"]


def test_parse_bea_uses_item_description_not_nested_data(news_module):
    items = news_module.parse_feed(fixture_bytes("bea_news.xml"), fetched_at=FETCHED)
    assert len(items) == 2
    first = items[0]
    assert first["title"] == "Personal Income and Outlays, November 2026"
    assert first["link"] == "https://www.bea.gov/news/2026/personal-income-and-outlays-november-2026"
    assert first["summary"].startswith("Personal income increased $94.3 billion")
    assert "<p>" not in first["summary"] and "percentChange" not in first["summary"]
    assert first["published"] == datetime(2026, 12, 23, 13, 30, tzinfo=UTC)


def test_parse_census_entries_with_empty_links(news_module):
    items = news_module.parse_feed(fixture_bytes("census_press.xml"), fetched_at=FETCHED)
    assert len(items) == 2
    assert all(item["link"] == "" for item in items)
    assert items[0]["title"].startswith("2021-2025 American Community Survey")
    assert items[0]["summary"].startswith("The U.S. Census Bureau will release")


def test_parse_sec_litigation_decodes_edt(news_module):
    items = news_module.parse_feed(fixture_bytes("sec_litigation.xml"), fetched_at=FETCHED)
    assert len(items) == 2
    assert items[0]["title"] == "Joseph C. Lewis, et al."
    assert items[0]["published"] == datetime(2023, 7, 26, 13, 44, 12, tzinfo=UTC)
    assert items[0]["summary"] == "SEC Charges Investor Joseph C. Lewis and Associates with Insider Trading"


def test_parse_atom_feed(news_module):
    items = news_module.parse_feed(fixture_bytes("atom_example.xml"), fetched_at=FETCHED)
    assert len(items) == 2
    first, second = items
    assert first["title"] == "Central Bank announces an emergency rate cut of 50 basis points"
    assert first["link"] == "https://example.org/news/emergency-rate-cut"
    assert first["summary"] == (
        "The committee cut the policy rate in an emergency decision, citing labour-market risks."
    )
    assert first["published"] == datetime(2026, 12, 31, 11, 30, tzinfo=UTC)
    assert second["title"] == "Quarterly Inflation Report published"
    assert second["link"] == "https://example.org/news/inflation-report"
    assert second["summary"].startswith("Inflation fell for a third month")
    assert second["published"] == datetime(2026, 12, 30, 8, 0, tzinfo=UTC)


def test_parse_rdf_feed(news_module):
    items = news_module.parse_feed(fixture_bytes("rdf_example.xml"), fetched_at=FETCHED)
    assert [item["title"] for item in items] == [
        "Regulator fines bank over sanctions breaches",
        "Merger review extended",
    ]
    assert items[0]["summary"] == "The regulator imposed a fine for sanctions violations."
    assert items[0]["published"] == datetime(2026, 12, 29, 15, 0, tzinfo=UTC)
    assert items[1]["published"] == datetime(2026, 12, 28, 13, 15, tzinfo=UTC)


# ── tolerance and text helpers ─────────────────────────────────────────────────


def test_broken_and_empty_bodies_raise_feed_error_not_parser_error(news_module):
    with pytest.raises(news_module.FeedError):
        news_module.parse_feed(fixture_bytes("broken.xml"))
    with pytest.raises(news_module.FeedError):
        news_module.parse_feed(b"")
    with pytest.raises(news_module.FeedError):
        news_module.parse_feed(b"<?xml version='1.0'?><rss><channel><item>")
    assert news_module.parse_feed(b"<?xml version='1.0'?><rss><channel><title>empty</title></channel></rss>") == []


def test_parse_tolerates_bom_control_bytes_and_str_input(news_module):
    body = (
        b'\xef\xbb\xbf<?xml version="1.0"?><rss version="2.0"><channel><item>'
        b"<title>Fed\x01 cuts rates</title><link>https://example.org/x</link>"
        b"<pubDate>Wed, 30 Dec 2026 19:00:00 GMT</pubDate></item></channel></rss>"
    )
    items = news_module.parse_feed(body, fetched_at=FETCHED)
    assert items[0]["title"] == "Fed cuts rates"
    assert items[0]["link"] == "https://example.org/x"
    text = '<?xml version="1.0"?><rss version="2.0"><channel><item><title>Str input</title><link>https://example.org/s</link></item></channel></rss>'
    items = news_module.parse_feed(text, fetched_at=FETCHED)
    assert items[0]["title"] == "Str input"
    assert items[0]["published"] == FETCHED


def test_missing_or_unreadable_date_falls_back_to_fetch_time(news_module):
    body = (
        b'<rss version="2.0"><channel>'
        b"<item><title>No date</title><link>https://example.org/a</link></item>"
        b"<item><title>Bad date</title><link>https://example.org/b</link><pubDate>soon</pubDate></item>"
        b"</channel></rss>"
    )
    items = news_module.parse_feed(body, fetched_at=FETCHED)
    assert [item["published"] for item in items] == [FETCHED, FETCHED]


def test_parse_entry_date_accepts_rfc822_and_iso_and_rejects_junk(news_module):
    parse = news_module.parse_entry_date
    assert parse("Wed, 30 Dec 2026 19:00:00 GMT") == datetime(2026, 12, 30, 19, 0, tzinfo=UTC)
    assert parse("Wed, 26 Jul 2023 09:44:12 EDT") == datetime(2023, 7, 26, 13, 44, 12, tzinfo=UTC)
    assert parse("2026-12-31T11:30:00Z") == datetime(2026, 12, 31, 11, 30, tzinfo=UTC)
    assert parse("2026-12-30T09:00:00+01:00") == datetime(2026, 12, 30, 8, 0, tzinfo=UTC)
    assert parse("2026-12-31") == datetime(2026, 12, 31, 0, 0, tzinfo=UTC)
    assert parse("not a date") is None
    assert parse("") is None
    assert parse(None) is None


def test_parse_cursor_accepts_iso_and_rejects_junk(news_module):
    assert news_module.parse_cursor("2026-12-31T21:00:00Z") == datetime(2026, 12, 31, 21, 0, tzinfo=UTC)
    assert news_module.parse_cursor("  ") is None
    with pytest.raises(ValueError):
        news_module.parse_cursor("yesterday")


def test_strip_html_collapses_markup_and_truncate_respects_limit(news_module):
    cleaned = news_module.strip_html(
        "<p>Hello&nbsp;<b>world</b> &amp; friends</p><script>bad()</script>"
    )
    assert cleaned == "Hello world & friends"
    long = "x" * 500
    cut = news_module.truncate(long, 400)
    assert len(cut) == 400 and cut.endswith("…")
    assert news_module.truncate("short", 400) == "short"
    assert len(news_module.clean_summary("<p>" + "word " * 200 + "</p>", 50)) <= 50


def test_canonical_link_and_title_normalisation_for_dedupe(news_module):
    news = news_module
    canonical = "https://example.com/news/story?a=1&b=2"
    assert news.canonical_link("https://www.Example.com/news/story/?utm_source=x&b=2&a=1#top") == canonical
    assert news.canonical_link("http://example.com/news/story?a=1&b=2") == canonical
    assert news.canonical_link("https://example.com:443/news/story/?a=1&b=2&utm_medium=email") == canonical
    assert news.canonical_link("not a url") == "not a url"
    assert news.normalise_title("  Fed's  Rate-Cut?  ") == "fed s rate cut"
    assert news.item_id("https://example.com/x/", "A") == news.item_id("https://www.example.com/x", "B")
    assert news.item_id("", "Same Title") == news.item_id("", "same   title!")
    assert news.item_id("", "") == ""


# ── watch matching and priority scoring ────────────────────────────────────────


def test_watch_terms_match_whole_words_case_insensitively(news_module):
    news = news_module
    assert news.find_terms(
        "NVIDIA (NVDA) jumps after FOMC; rate cuts priced", ["NVDA", "rate cut", "cpi"]
    ) == ["NVDA", "rate cut"]
    assert news.find_terms("NVDAX jumps", ["NVDA"]) == []
    assert news.find_terms("MicroStrategy buys more", ["NVDA"]) == []
    assert news.find_terms("Rate  Cut expected; TARIFFS hit", ["rate cut", "tariff"]) == [
        "rate cut",
        "tariff",
    ]
    assert news.find_terms("The FOMC meets; CPI and payrolls due", ["FOMC", "CPI", "payrolls"]) == [
        "FOMC",
        "CPI",
        "payrolls",
    ]


def test_priority_scoring_rules_are_transparent(news_module):
    news = news_module

    def score(kind, title, summary="", watch=()):
        return news.score_item(
            {"title": title, "summary": summary, "source_kind": kind}, watch
        )

    assert (lambda r: (r["score"], r["priority"]))(score("fed", "FOMC statement")) == (2, "normal")
    official_watch = score("sec", "SEC charges firm", "fraud case", watch=["fraud"])
    assert official_watch["score"] == 4 and official_watch["priority"] == "high"
    assert official_watch["matched_watch"] == ["fraud"]
    official_breaking = score("bls", "CPI rises after tariff announcement")
    assert (official_breaking["score"], official_breaking["priority"]) == (3, "high")
    assert set(official_breaking["breaking"]) == {"cpi", "tariff"}
    watch_breaking = score("user", "Company announces merger", watch=["company"])
    assert (watch_breaking["score"], watch_breaking["priority"]) == (3, "high")
    assert (lambda r: (r["score"], r["priority"]))(score("user", "Bankruptcy filing")) == (1, "normal")
    assert (lambda r: (r["score"], r["priority"]))(score("user", "Quiet day")) == (0, "normal")
    assert (lambda r: (r["score"], r["priority"]))(score("treasury", "Auction results")) == (2, "normal")
    # one +2 however many watch terms hit, one +1 however many breaking terms hit
    many = score("fed", "Emergency rate cut after tariff", watch=["rate cut", "tariff"])
    assert (many["score"], many["priority"]) == (5, "high")
    assert many["matched_watch"] == ["rate cut", "tariff"]


def test_public_item_shape_matches_tool_contract(news_module):
    item = {
        "id": "abc",
        "title": "Fed cuts rates",
        "link": "https://example.org/a",
        "source": "Federal Reserve - Monetary Policy",
        "source_kind": "fed",
        "published": "2026-12-31T12:00:00Z",
        "summary": "The Fed cut rates.",
        "extra": "hidden",
    }
    public = news_module.public_item(item, ["rates"])
    assert set(public) == {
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
    assert public["priority"] == "high" and public["matched_watch"] == ["rates"]


def test_default_sources_are_official_and_verified(news_module):
    defaults = news_module.DEFAULT_SOURCES
    assert len(defaults) == 6
    enabled = {entry["url"] for entry in defaults if entry["enabled"]}
    assert enabled == {
        "https://www.federalreserve.gov/feeds/press_monetary.xml",
        "https://www.sec.gov/news/pressreleases.rss",
        "https://www.bls.gov/feed/bls_latest.rss",
        "https://www.bea.gov/rss/news.xml",
    }
    assert all(entry["kind"] in news_module.OFFICIAL_KINDS for entry in defaults)
    urls = {entry["url"] for entry in defaults}
    assert "https://home.treasury.gov/rss/press.xml" not in urls  # 404 on 2026-12-31
    assert "https://www.sec.gov/litigation/litreleases.rss" not in urls  # 404; /rss/ path works


# ── URL guards, redirects, size limits and fetch mapping ───────────────────────


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "ftp://example.com/feed.xml",
        "https://user:pass@example.com/feed.xml",
        "https://example.com:8080/feed.xml",
        "https://example.com:abc/feed.xml",
        "http://localhost/feed.xml",
        "https://printer.local/feed.xml",
        "https://intranet.internal/feed.xml",
        "http://127.0.0.1/feed.xml",
        "http://10.0.0.5/feed.xml",
        "http://192.168.1.10/feed.xml",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/feed.xml",
        "https:///feed.xml",
    ],
)
def test_validate_feed_url_blocks_non_public_or_odd_urls(news_module, bad):
    with pytest.raises(ValueError):
        news_module.validate_feed_url(bad)


def test_validate_feed_url_accepts_public_http_and_https(news_module):
    assert (
        news_module.validate_feed_url("https://www.sec.gov/news/pressreleases.rss")
        == "https://www.sec.gov/news/pressreleases.rss"
    )
    assert news_module.validate_feed_url(" http://example.org/feed.xml ") == "http://example.org/feed.xml"


def test_resolve_public_blocks_private_or_mixed_resolution(news_module, monkeypatch):
    public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("151.101.1.69", 0))
    private = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 0))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [public])
    news_module.resolve_public("www.sec.gov")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [private])
    with pytest.raises(ValueError):
        news_module.resolve_public("evil.example")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [public, private])
    with pytest.raises(ValueError):
        news_module.resolve_public("mixed.example")

    def no_dns(*args, **kwargs):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    with pytest.raises(ValueError):
        news_module.resolve_public("nope.example")


def test_safe_redirect_caps_hops_and_revalidates_targets(news_module, monkeypatch):
    news = news_module
    monkeypatch.setattr(news, "resolve_public", lambda host: None)
    handler = news.SafeRedirectHandler()
    request = Request("https://www.sec.gov/news/pressreleases.rss")
    for hop in range(news.MAX_REDIRECTS):
        nxt = handler.redirect_request(request, None, 302, "Found", {}, f"https://www.sec.gov/step{hop}")
        assert nxt.full_url == f"https://www.sec.gov/step{hop}"
    with pytest.raises(news.FeedError):
        handler.redirect_request(request, None, 302, "Found", {}, "https://www.sec.gov/too-many")
    with pytest.raises(ValueError):
        news.SafeRedirectHandler().redirect_request(request, None, 302, "Found", {}, "http://127.0.0.1/private")
    with pytest.raises(ValueError):
        news.SafeRedirectHandler().redirect_request(request, None, 302, "Found", {}, "file:///etc/passwd")
    # a cross-host redirect must not carry the old Host header (BEA -> apps.bea.gov)
    moved = news.SafeRedirectHandler().redirect_request(
        request, None, 301, "Moved Permanently", {}, "https://apps.bea.gov/rss/rss.xml"
    )
    assert moved.full_url == "https://apps.bea.gov/rss/rss.xml"
    assert moved.host == "apps.bea.gov"
    assert "Host" not in moved.headers
    assert moved.get_header("User-agent") == request.get_header("User-agent")


def test_decode_body_handles_gzip_layers_and_size_caps(news_module):
    news = news_module
    payload = b"<rss/>"
    assert news.decode_body(gzip.compress(payload)) == payload
    assert news.decode_body(gzip.compress(gzip.compress(payload)), declared_gzip=True) == payload
    with pytest.raises(news.FeedError):
        news.decode_body(b"not gzip", declared_gzip=True)
    with pytest.raises(news.FeedError):
        news.decode_body(b"x" * (news.MAX_BYTES + 1))
    with pytest.raises(news.FeedError):
        news.decode_body(gzip.compress(b"0" * (news.MAX_BYTES + 10)))
    triple = gzip.compress(gzip.compress(gzip.compress(payload)))
    with pytest.raises(news.FeedError):
        news.decode_body(triple)


class _FakeResponse:
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
        self._body = body
        self.status = status
        self.headers = headers or {}

    def read(self, amount: int = -1) -> bytes:
        return self._body if amount < 0 else self._body[:amount]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fetch_feed_bytes_guards_maps_errors_and_caps_size(news_module, monkeypatch):
    news = news_module
    monkeypatch.setattr(news, "resolve_public", lambda host: None)
    seen: dict = {}

    class FakeOpener:
        def __init__(self, response):
            self.response = response

        def open(self, request, timeout=None):
            seen["url"] = request.full_url
            seen["timeout"] = timeout
            seen["agent"] = request.get_header("User-agent")
            if isinstance(self.response, Exception):
                raise self.response
            return self.response

    monkeypatch.setattr(news, "build_opener", lambda handler: FakeOpener(_FakeResponse(b"<rss/>")))
    assert news.fetch_feed_bytes("https://example.org/feed.xml", timeout=5) == b"<rss/>"
    assert seen["url"] == "https://example.org/feed.xml" and seen["timeout"] == 5
    assert seen["agent"] == news.USER_AGENT

    monkeypatch.setattr(
        news,
        "build_opener",
        lambda handler: FakeOpener(HTTPError("https://example.org/feed.xml", 403, "Forbidden", {}, None)),
    )
    with pytest.raises(news.FeedError) as info:
        news.fetch_feed_bytes("https://example.org/feed.xml")
    assert "HTTP 403" in str(info.value)

    monkeypatch.setattr(
        news,
        "build_opener",
        lambda handler: FakeOpener(_FakeResponse(b"x" * (news.MAX_COMPRESSED_BYTES + 1))),
    )
    with pytest.raises(news.FeedError):
        news.fetch_feed_bytes("https://example.org/feed.xml")

    monkeypatch.setattr(news, "build_opener", lambda handler: FakeOpener(_FakeResponse(b"", status=204)))
    with pytest.raises(news.FeedError):
        news.fetch_feed_bytes("https://example.org/feed.xml")

    with pytest.raises(ValueError):
        news.fetch_feed_bytes("http://127.0.0.1/feed.xml")


def test_fetch_entries_sorts_caps_and_truncates_summaries(news_module, monkeypatch):
    news = news_module
    body = (
        b'<rss version="2.0"><channel>'
        b"<item><title>Old</title><link>https://example.org/old</link><description>old</description>"
        b"<pubDate>Mon, 01 Dec 2025 10:00:00 GMT</pubDate></item>"
        b"<item><title>New</title><link>https://example.org/new</link><description>&lt;p&gt;"
        + b"long " * 100
        + b"&lt;/p&gt;</description><pubDate>Wed, 30 Dec 2026 10:00:00 GMT</pubDate></item>"
        b"<item><title>Mid</title><link>https://example.org/mid</link><description>mid</description>"
        b"<pubDate>Tue, 29 Dec 2026 10:00:00 GMT</pubDate></item>"
        b"</channel></rss>"
    )
    monkeypatch.setattr(news, "fetch_feed_bytes", lambda url, timeout=20.0: body)
    entries = news.fetch_entries(
        "https://example.org/feed.xml", max_items=2, summary_chars=40, now=FETCHED
    )
    assert [entry["title"] for entry in entries] == ["New", "Mid"]
    assert len(entries[0]["summary"]) <= 40 and entries[0]["summary"].endswith("…")
