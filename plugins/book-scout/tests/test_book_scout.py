"""Book Scout: Open Library, Gutendex, detail, author and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from book_scout_test_support import ROOT, load_package, submodule

FIXTURES = ROOT / "tests" / "fixtures"

USER_AGENT = "Eva Book Scout/0.1 (contact@example.invalid)"

SEARCH_KEYS = {
    "source",
    "id",
    "key",
    "title",
    "authors",
    "year",
    "isbn",
    "isbn_total",
    "subjects",
    "subjects_total",
    "language",
    "languages",
    "cover_url",
    "read_url",
    "editions",
    "source_url",
}

OL_DETAIL_KEYS = {
    "source",
    "id",
    "key",
    "title",
    "authors",
    "authors_detail",
    "authors_total",
    "first_publish_year",
    "description",
    "description_truncated",
    "description_chars",
    "subjects",
    "subjects_total",
    "publishers",
    "publishers_total",
    "isbn",
    "isbn_total",
    "edition_count",
    "editions",
    "language",
    "languages",
    "cover_url",
    "read_url",
    "links",
    "links_total",
    "source_url",
    "attribution",
}

GUT_DETAIL_KEYS = {
    "source",
    "id",
    "key",
    "title",
    "authors",
    "authors_detail",
    "year",
    "isbn",
    "isbn_total",
    "language",
    "languages",
    "description",
    "description_truncated",
    "description_chars",
    "summaries_total",
    "subjects",
    "subjects_total",
    "bookshelves",
    "bookshelves_total",
    "translators",
    "formats",
    "cover_url",
    "read_url",
    "copyright",
    "media_type",
    "download_count",
    "editions",
    "source_url",
    "attribution",
}


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="book-scout",
    )


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None):
        self._body = raw if raw is not None else json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["book_author", "book_detail", "book_search", "book_status"]
    assert all(tool.toolset == "book-scout" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: book-scout" in text
    assert "label: Book Scout" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "  default_search_limit:" in text
    assert "openlibrary.org" in text
    assert "covers.openlibrary.org" in text
    assert "gutendex.com" in text
    assert "no api key" in text.lower()
    assert "telemetry" in text.lower()
    assert "public domain" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["book", "book author", "book detail", "book search", "book status"]
    assert not any(name.startswith("book-scout") for name in cli_names)


def test_status_reports_sources_limits_and_attribution_without_network(tmp_path):
    store_mod = submodule("store")
    called = []
    services = _services(tmp_path, request_timeout_seconds=7, default_search_limit=5)
    store = store_mod.BookStore(services, fetcher=lambda url, headers: called.append(url))
    result = store.status()
    assert called == []

    assert result["ok"] is True
    assert result["plugin"] == "book-scout"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["timeout_seconds"] == 7.0
    assert result["settings"] == {
        "request_timeout_seconds": 7.0,
        "default_search_limit": 5,
    }
    assert result["sources"]["openlibrary_search"]["endpoint"] == (
        "https://openlibrary.org/search.json"
    )
    assert result["sources"]["openlibrary_work"]["endpoint"] == (
        "https://openlibrary.org{key}.json"
    )
    assert result["sources"]["openlibrary_author"]["endpoint"] == (
        "https://openlibrary.org/authors/{author_id}.json"
    )
    assert result["sources"]["gutenberg_search"]["endpoint"] == (
        "https://gutendex.com/books/"
    )
    assert result["sources"]["gutenberg_book"]["endpoint"] == (
        "https://gutendex.com/books/{id}/"
    )
    limits = result["limits"]
    assert limits["search_limit_max"] == 25
    assert limits["default_search_limit"] == 5
    assert limits["gutenberg_page_size"] == 32
    assert limits["gutenberg_language_filter"] == "en"
    assert limits["response_bytes_max"] == 8 * 1024 * 1024
    assert "Open Library" in result["attribution"]["openlibrary"]
    assert "Project Gutenberg" in result["attribution"]["gutenberg"]
    caveats = " ".join(result["caveats"]).lower()
    assert "community-edited" in caveats
    assert "public domain" in caveats
    assert "third-party" in caveats
    notes = " ".join(result["notes"]).lower()
    assert "no api key" in notes
    assert "2027-01-02" in notes


def test_settings_clamp_to_documented_ranges(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=999, default_search_limit=99)
    status = store_mod.BookStore(services).status()
    assert status["timeout_seconds"] == 120.0
    assert status["settings"]["default_search_limit"] == 25

    services = _services(tmp_path, request_timeout_seconds=0, default_search_limit=0)
    status = store_mod.BookStore(services).status()
    assert status["timeout_seconds"] == 1.0
    assert status["settings"]["default_search_limit"] == 1


def test_ol_search_normalizes_live_shape(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"openlibrary.org/search.json": _fixture("ol_search_dune.json")})
    services = _services(tmp_path)
    result = store_mod.BookStore(services, fetcher=fetch).search(
        "  dune frank herbert ", source="openlibrary"
    )

    assert result["ok"] is True
    assert result["query"] == "dune frank herbert"
    assert result["source"] == "openlibrary"
    assert result["count"] == 131
    assert result["counts"] == {"openlibrary": 131}
    assert result["partial"] is False and result["errors"] == []
    assert result["returned"] == 2
    assert "Open Library" in result["attribution"]
    for row in result["results"]:
        assert set(row) == SEARCH_KEYS

    first = result["results"][0]
    assert first["source"] == "openlibrary"
    assert first["id"] == "/works/OL893414W"
    assert first["key"] == "/works/OL893414W"
    assert first["title"] == "Dune"
    assert first["authors"] == ["Frank Herbert"]
    assert first["year"] == 1965
    assert first["isbn"] == [
        "0575068566",
        "9780340960196",
        "059309932X",
        "0441010628",
        "9606232239",
    ]
    assert first["isbn_total"] == 8
    assert first["subjects"] == [
        "Dune (Imaginary place)",
        "Fiction",
        "Science fiction",
        "Subject 1",
        "Subject 2",
    ]
    assert first["subjects_total"] == 21
    assert first["language"] == "eng"
    assert first["languages"] == ["eng", "fre", "ger"]
    assert first["cover_url"] == "https://covers.openlibrary.org/b/id/11481354-M.jpg"
    assert first["read_url"] == "https://archive.org/details/dune0000herb"
    assert first["editions"] == 156
    assert first["source_url"] == "https://openlibrary.org/works/OL893414W"

    sparse = result["results"][1]
    assert sparse["id"] == "/works/OL0000002W"
    assert sparse["authors"] == ["A. Author"]  # deduped case-insensitively
    assert sparse["year"] == 1999  # numeric string parsed
    assert sparse["editions"] == 12
    assert sparse["isbn"] == [] and sparse["isbn_total"] == 0
    assert sparse["cover_url"] is None
    assert sparse["read_url"] is None

    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "openlibrary.org"
    assert parsed.path == "/search.json"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["q"] == ["dune frank herbert"]
    assert query["limit"] == ["10"]
    assert query["fields"] == [",".join(store_mod.OL_SEARCH_FIELDS)]
    assert headers["User-Agent"] == USER_AGENT
    assert headers["Accept"] == "application/json"


def test_gutendex_search_normalizes_live_shape(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"gutendex.com": _fixture("gut_search_pride.json")})
    services = _services(tmp_path)
    result = store_mod.BookStore(services, fetcher=fetch).search(
        "pride", source="gutenberg", limit=2
    )

    assert result["source"] == "gutenberg"
    assert result["count"] == 38
    assert result["counts"] == {"gutenberg": 38}
    assert result["returned"] == 2
    assert "Project Gutenberg" in result["attribution"]
    for row in result["results"]:
        assert set(row) == SEARCH_KEYS

    first = result["results"][0]
    assert first["source"] == "gutenberg"
    assert first["id"] == "1342"
    assert first["key"] == "1342"
    assert first["title"] == "Pride and Prejudice"
    assert first["authors"] == ["Austen, Jane"]
    assert first["year"] is None
    assert first["isbn"] == [] and first["isbn_total"] == 0
    assert first["subjects"] == [
        "Subject 1",
        "Subject 2",
        "Subject 3",
        "Subject 4",
        "Subject 5",
    ]
    assert first["subjects_total"] == 8
    assert first["language"] == "en"
    assert first["languages"] == ["en"]
    assert first["cover_url"] == (
        "https://www.gutenberg.org/cache/epub/1342/pg1342.cover.medium.jpg"
    )
    assert first["read_url"] == "https://www.gutenberg.org/ebooks/1342.html.images"
    assert first["editions"] is None
    assert first["source_url"] == "https://www.gutenberg.org/ebooks/1342"

    sparse = result["results"][1]
    assert sparse["id"] == "11"
    assert sparse["authors"] == []
    assert sparse["subjects"] == []
    assert sparse["cover_url"] is None and sparse["read_url"] is None

    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.netloc == "gutendex.com"
    assert parsed.path == "/books/"
    query = urllib.parse.parse_qs(parsed.query)
    assert query == {"search": ["pride"], "languages": ["en"], "page": ["1"]}
    assert headers["User-Agent"] == USER_AGENT


def test_search_all_interleaves_and_degrades_on_source_failure(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    both = {
        "openlibrary.org/search.json": _fixture("ol_search_dune.json"),
        "gutendex.com": _fixture("gut_search_pride.json"),
    }
    fetch, calls = _fetcher(both)
    result = store_mod.BookStore(services, fetcher=fetch).search("dune", limit=4)

    assert result["source"] == "all"
    assert result["counts"] == {"openlibrary": 131, "gutenberg": 38}
    assert result["count"] == 169
    assert result["partial"] is False and result["errors"] == []
    assert result["returned"] == 4
    assert [row["source"] for row in result["results"]] == [
        "openlibrary",
        "gutenberg",
        "openlibrary",
        "gutenberg",
    ]
    assert "Open Library" in result["attribution"]
    assert "Project Gutenberg" in result["attribution"]
    assert len(calls) == 2

    # Gutendex failing under 'all' returns Open Library results with disclosure.
    fetch, _ = _fetcher(
        {
            "openlibrary.org/search.json": _fixture("ol_search_dune.json"),
            "gutendex.com": RuntimeError("timed out"),
        }
    )
    partial = store_mod.BookStore(services, fetcher=fetch).search("dune", limit=4)
    assert partial["partial"] is True
    assert [row["source"] for row in partial["results"]] == ["openlibrary", "openlibrary"]
    assert partial["counts"] == {"openlibrary": 131}
    assert partial["count"] == 131
    assert partial["errors"] == [
        {"source": "gutenberg", "reason": "network", "message": "gutenberg search: request failed (RuntimeError)"}
    ]

    # Both sources failing raises the first error.
    fetch, _ = _fetcher({"openlibrary.org": RuntimeError("boom"), "gutendex.com": RuntimeError("boom")})
    with pytest.raises(store_mod.BookError) as excinfo:
        store_mod.BookStore(services, fetcher=fetch).search("dune")
    assert excinfo.value.reason == "network"


def test_search_validation_and_limits(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, default_search_limit=4)
    fetch, calls = _fetcher({"openlibrary.org/search.json": _fixture("ol_search_dune.json")})
    store = store_mod.BookStore(services, fetcher=fetch)

    empty = store.search("dune", source="openlibrary")
    assert empty["limit"] == 4
    assert urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)["limit"] == ["4"]

    store.search("dune", limit=0, source="openlibrary")
    assert urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)["limit"] == ["1"]
    store.search("dune", limit=99, source="openlibrary")
    assert urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)["limit"] == ["25"]

    for query in ("", "   "):
        with pytest.raises(store_mod.BookError) as excinfo:
            store.search(query)
        assert excinfo.value.reason == "invalid_query"
    with pytest.raises(store_mod.BookError) as excinfo:
        store.search("x" * 257)
    assert excinfo.value.reason == "invalid_query"
    with pytest.raises(store_mod.BookError) as excinfo:
        store.search("dune", source="bogus")
    assert excinfo.value.reason == "invalid_source"


def test_search_bad_upstream_payloads(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    for payload in (["no"], {"no_docs": True}, {"docs": "nope"}):
        fetch, _ = _fetcher({"openlibrary.org": payload})
        with pytest.raises(store_mod.BookError) as excinfo:
            store_mod.BookStore(services, fetcher=fetch).search("dune", source="openlibrary")
        assert excinfo.value.reason == "bad_upstream_response"

    for payload in (["no"], {"no_results": True}, {"results": "nope"}):
        fetch, _ = _fetcher({"gutendex.com": payload})
        with pytest.raises(store_mod.BookError) as excinfo:
            store_mod.BookStore(services, fetcher=fetch).search("dune", source="gutenberg")
        assert excinfo.value.reason == "bad_upstream_response"

    # Missing total counts fall back to the number of returned rows.
    fetch, _ = _fetcher({"gutendex.com": {"results": [{"id": 1342, "title": "X"}]}})
    result = store_mod.BookStore(services, fetcher=fetch).search("x", source="gutenberg")
    assert result["count"] == 1 and result["returned"] == 1


def test_ol_work_description_accepts_typed_text_object():
    store_mod = submodule("store")
    work = {
        "key": "/works/OL1W",
        "title": "Typed prose",
        "description": {"type": "/type/text", "value": "A short description."},
    }
    result = store_mod.normalize_ol_work(work, [], None, [], 0)
    assert result["description"] == "A short description."
    assert result["description_truncated"] is False
    assert result["description_chars"] == 20


def test_openlibrary_detail_normalizes_work_editions_and_authors(tmp_path):
    store_mod = submodule("store")
    routes = {
        "editions.json": _fixture("ol_editions_dune.json"),
        "authors/OL79034A.json": _fixture("ol_author_herbert.json"),
        "authors/OL79035A.json": _fixture("ol_author_second.json"),
        "works/OL893414W.json": _fixture("ol_work_dune.json"),
    }
    fetch, calls = _fetcher(routes)
    services = _services(tmp_path)
    result = store_mod.BookStore(services, fetcher=fetch).detail("/works/OL893414W")

    assert set(result) == OL_DETAIL_KEYS
    assert result["source"] == "openlibrary"
    assert result["id"] == "/works/OL893414W"
    assert result["key"] == "/works/OL893414W"
    assert result["title"] == "Dune"
    assert result["authors"] == ["Frank Herbert", "Brian Herbert"]
    assert result["authors_total"] == 2
    assert result["authors_detail"][0] == {
        "key": "/authors/OL79034A",
        "name": "Frank Herbert",
        "birth_date": "8 October 1920",
        "death_date": "11 February 1986",
    }
    assert result["authors_detail"][1]["key"] == "/authors/OL79035A"
    assert result["authors_detail"][1]["name"] == "Brian Herbert"
    assert result["first_publish_year"] == 1990  # earliest sampled edition year
    assert result["description_truncated"] is True
    assert result["description"].endswith("…")
    assert len(result["description"]) <= store_mod.DESCRIPTION_MAX_CHARS
    assert result["description_chars"] == 2368
    assert result["subjects_total"] == 20
    assert len(result["subjects"]) == 15
    assert result["subjects"][0] == "Work subject 1"
    assert result["publishers_total"] == 48
    assert len(result["publishers"]) == 5
    assert result["publishers"][0] == "Publisher 1A"
    assert result["isbn_total"] == 24
    assert len(result["isbn"]) == 10
    assert result["isbn"][0] == "9780000000001"
    assert result["edition_count"] == 156
    assert len(result["editions"]) == 5
    assert result["editions"][0]["key"] == "/books/OL1001M"
    assert result["editions"][0]["publish_date"] == "1990"
    assert result["editions"][0]["cover_url"].startswith(
        "https://covers.openlibrary.org/b/id/"
    )
    assert result["language"] == "eng"
    assert result["languages"] == ["eng"]
    assert result["cover_url"] == "https://covers.openlibrary.org/b/id/11481354-M.jpg"
    assert result["read_url"] is None
    assert result["links_total"] == 7
    assert len(result["links"]) == 5
    assert result["links"][0] == {"title": "Link 1", "url": "https://example.org/link/1"}
    assert result["source_url"] == "https://openlibrary.org/works/OL893414W"
    assert "Open Library" in result["attribution"]

    urls = [url for url, _ in calls]
    assert urls[0] == "https://openlibrary.org/works/OL893414W.json"
    assert urls[1] == "https://openlibrary.org/works/OL893414W/editions.json?limit=10"
    assert set(urls[2:]) == {
        "https://openlibrary.org/authors/OL79034A.json",
        "https://openlibrary.org/authors/OL79035A.json",
    }
    for _, headers in calls:
        assert headers["User-Agent"] == USER_AGENT
        assert headers["Accept"] == "application/json"


def test_gutendex_detail_normalizes(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"gutendex.com": _fixture("gut_book_1342.json")})
    services = _services(tmp_path)
    result = store_mod.BookStore(services, fetcher=fetch).detail("1342")

    assert set(result) == GUT_DETAIL_KEYS
    assert result["source"] == "gutenberg"
    assert result["id"] == "1342"
    assert result["key"] == "1342"
    assert result["title"] == "Pride and Prejudice"
    assert result["authors"] == ["Austen, Jane"]
    assert result["authors_detail"] == [
        {"name": "Austen, Jane", "birth_year": 1775, "death_year": 1817}
    ]
    assert result["description_truncated"] is True
    assert result["description"].endswith("…")
    assert result["description_chars"] == 1224  # trailing space stripped by normalization
    assert result["summaries_total"] == 2
    assert result["subjects_total"] == 8
    assert len(result["subjects"]) == 5
    assert result["bookshelves_total"] == 12
    assert len(result["bookshelves"]) == 10
    assert result["language"] == "en"
    assert result["languages"] == ["en"]
    assert result["cover_url"] == (
        "https://www.gutenberg.org/cache/epub/1342/pg1342.cover.medium.jpg"
    )
    assert result["read_url"] == "https://www.gutenberg.org/ebooks/1342.html.images"
    assert result["formats"]["text/html"] == (
        "https://www.gutenberg.org/ebooks/1342.html.images"
    )
    assert result["formats"]["application/epub+zip"] == (
        "https://www.gutenberg.org/ebooks/1342.epub3.images"
    )
    assert result["copyright"] is False
    assert result["media_type"] == "Text"
    assert result["download_count"] == 208430
    assert result["translators"] == ["Translator One"]
    assert result["source_url"] == "https://www.gutenberg.org/ebooks/1342"
    assert "Project Gutenberg" in result["attribution"]
    assert calls[0][0] == "https://gutendex.com/books/1342/"


def test_detail_source_detection_and_invalid_ids(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    routes = {
        "editions.json": _fixture("ol_editions_dune.json"),
        "authors/OL79034A.json": _fixture("ol_author_herbert.json"),
        "works/OL893414W.json": _fixture("ol_work_dune.json"),
        "gutendex.com": _fixture("gut_book_1342.json"),
    }
    fetch, _ = _fetcher(routes)
    store = store_mod.BookStore(services, fetcher=fetch)

    # Source is inferred from the id shape.
    assert store.detail("OL893414W")["source"] == "openlibrary"
    assert store.detail("  /works/OL893414W ")["source"] == "openlibrary"
    assert store.detail("https://openlibrary.org/works/OL893414W")["source"] == "openlibrary"
    assert store.detail("1342")["source"] == "gutenberg"
    assert store.detail("1342", source="gutenberg")["source"] == "gutenberg"
    assert store.detail("/works/OL893414W", source="openlibrary")["source"] == "openlibrary"

    for bad in ("", "   ", "1342x", "/works/OL123", "/authors/OL79034A", "OL123X", "0", "-1"):
        with pytest.raises(store_mod.BookError) as excinfo:
            store.detail(bad)
        assert excinfo.value.reason == "invalid_id"

    # Explicit source disagrees with the id shape.
    with pytest.raises(store_mod.BookError) as excinfo:
        store.detail("1342", source="openlibrary")
    assert excinfo.value.reason == "invalid_id"
    with pytest.raises(store_mod.BookError) as excinfo:
        store.detail("/works/OL893414W", source="gutenberg")
    assert excinfo.value.reason == "invalid_id"
    with pytest.raises(store_mod.BookError) as excinfo:
        store.detail("1342", source="bogus")
    assert excinfo.value.reason == "invalid_source"


def test_detail_bad_upstream_payloads(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    for payload in (["no"], {"no_entries": True}, {"entries": "nope"}):
        fetch, _ = _fetcher(
            {
                "openlibrary.org/works": payload,
                "openlibrary.org/authors": payload,
                "gutendex.com": payload,
            }
        )
        store = store_mod.BookStore(services, fetcher=fetch)
        with pytest.raises(store_mod.BookError) as excinfo:
            store.detail("/works/OL893414W")
        assert excinfo.value.reason == "bad_upstream_response"
        with pytest.raises(store_mod.BookError) as excinfo:
            store.detail("1342")
        assert excinfo.value.reason == "bad_upstream_response"


def test_author_profile_and_search(tmp_path):
    store_mod = submodule("store")
    routes = {
        "works.json": _fixture("ol_author_works.json"),
        "authors/OL79034A.json": _fixture("ol_author_herbert.json"),
        "authors/OL79035A.json": _fixture("ol_author_second.json"),
        "search/authors.json": _fixture("ol_author_search.json"),
    }
    fetch, calls = _fetcher(routes)
    services = _services(tmp_path)
    store = store_mod.BookStore(services, fetcher=fetch)

    profile = store.author("/authors/OL79034A")
    assert profile["source"] == "openlibrary"
    assert profile["id"] == "/authors/OL79034A"
    assert profile["name"] == "Frank Herbert"
    assert profile["personal_name"] == "Franklin Patrick Herbert Jr."
    assert profile["role"] == "novelist"
    assert profile["bio_truncated"] is True
    assert profile["bio"].endswith("…")
    assert profile["bio_chars"] == 1766
    assert profile["birth_date"] == "8 October 1920"
    assert profile["death_date"] == "11 February 1986"
    assert profile["alternate_names_total"] == 14
    assert len(profile["alternate_names"]) == 10
    assert profile["photo_url"] == "https://covers.openlibrary.org/a/olid/OL79034A-M.jpg"
    assert profile["links_total"] == 6
    assert len(profile["links"]) == 5
    assert profile["work_count"] == 149
    assert len(profile["works_top"]) == 10
    assert profile["works_top"][0] == {"key": "/works/OL893421W", "id": "/works/OL893421W", "title": "Dune Messiah"}
    assert profile["source_url"] == "https://openlibrary.org/authors/OL79034A"
    assert "Open Library" in profile["attribution"]

    assert calls[0][0] == "https://openlibrary.org/authors/OL79034A.json"
    assert calls[1][0] == "https://openlibrary.org/authors/OL79034A/works.json?limit=10"

    # No works requested.
    no_works = store.author("OL79034A", include_works=False)
    assert no_works["works_top"] == [] and no_works["work_count"] is None

    # Explicit limit controls how many works are kept.
    limited = store.author("/authors/OL79034A", limit=2)
    assert len(limited["works_top"]) == 2
    assert limited["works_top"][0]["key"] == "/works/OL893421W"
    assert calls[-1][0] == "https://openlibrary.org/authors/OL79034A/works.json?limit=2"

    # Author without a photo and short bio.
    second = store.author("/authors/OL79035A")
    assert second["name"] == "Brian Herbert"
    assert second["photo_url"] is None
    assert second["bio_truncated"] is False and second["bio"] is None

    # Name search.
    found = store.author(query="  frank herbert ", limit=2)
    assert found["ok"] is True
    assert found["query"] == "frank herbert"
    assert found["limit"] == 2
    assert found["count"] == 104
    assert found["returned"] == 2
    assert found["results"][0] == {
        "source": "openlibrary",
        "id": "/authors/OL79034A",
        "key": "/authors/OL79034A",
        "name": "Frank Herbert",
        "birth_date": "8 October 1920",
        "death_date": "11 February 1986",
        "top_subjects": ["Subject 1", "Subject 2", "Subject 3", "Subject 4", "Subject 5"],
        "top_work": "Dune",
        "work_count": 149,
        "photo_url": None,
        "source_url": "https://openlibrary.org/authors/OL79034A",
    }
    search_url = calls[-1][0]
    parsed = urllib.parse.urlparse(search_url)
    assert parsed.path == "/search/authors.json"
    query = urllib.parse.parse_qs(parsed.query)
    assert query == {"q": ["frank herbert"], "limit": ["2"]}


def test_author_validation(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    store = store_mod.BookStore(services)

    with pytest.raises(store_mod.BookError) as excinfo:
        store.author()
    assert excinfo.value.reason == "invalid_request"
    with pytest.raises(store_mod.BookError) as excinfo:
        store.author("/authors/OL79034A", query="frank")
    assert excinfo.value.reason == "invalid_request"
    with pytest.raises(store_mod.BookError) as excinfo:
        store.author(author_id="OL123X")
    assert excinfo.value.reason == "invalid_id"
    with pytest.raises(store_mod.BookError) as excinfo:
        store.author(query="x" * 257)
    assert excinfo.value.reason == "invalid_query"


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        if "search/authors.json" in request.full_url:
            return _FakeResponse(_fixture("ol_author_search.json"))
        if "authors/OL79034A/works.json" in request.full_url:
            return _FakeResponse(_fixture("ol_author_works.json"))
        if "authors/OL79034A.json" in request.full_url:
            return _FakeResponse(_fixture("ol_author_herbert.json"))
        if "editions.json" in request.full_url:
            return _FakeResponse(_fixture("ol_editions_dune.json"))
        if "works/OL893414W.json" in request.full_url:
            return _FakeResponse(_fixture("ol_work_dune.json"))
        if "openlibrary.org/search.json" in request.full_url:
            return _FakeResponse(_fixture("ol_search_dune.json"))
        return _FakeResponse(_fixture("gut_book_1342.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=7)
    store = store_mod.BookStore(services)

    search = store.search("dune", source="openlibrary")
    assert search["count"] == 131
    assert captured["url"].startswith("https://openlibrary.org/search.json?")
    assert captured["headers"]["user-agent"] == USER_AGENT
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 7.0
    assert captured["method"] == "GET"

    detail = store.detail("1342")
    assert detail["source"] == "gutenberg"
    assert captured["url"] == "https://gutendex.com/books/1342/"


def test_default_urllib_decodes_gzip_responses(tmp_path, monkeypatch):
    store_mod = submodule("store")
    body = gzip.compress(json.dumps(_fixture("ol_work_dune.json")).encode("utf-8"))

    def fake_urlopen(request, timeout=None):
        if "editions.json" in request.full_url:
            return _FakeResponse(_fixture("ol_editions_dune.json"))
        if "authors/OL79034A.json" in request.full_url:
            return _FakeResponse(_fixture("ol_author_herbert.json"))
        if "authors/OL79035A.json" in request.full_url:
            return _FakeResponse(_fixture("ol_author_second.json"))
        return _FakeResponse(raw=body)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path)
    result = store_mod.BookStore(services).detail("/works/OL893414W")
    assert result["title"] == "Dune"


def test_urllib_error_mapping(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def raise_exc(exc):
        def fake_urlopen(request, timeout=None):
            raise exc

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)

    # 404 on a work -> not_found.
    raise_exc(urllib.error.HTTPError("https://x", 404, "Not Found", {}, None))
    result = tools_mod.detail(services, tools_mod.BookDetailParams(id="/works/OL999999999W"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "not_found"
    assert "OL999999999W" in result.message

    # 404 on a Gutenberg book -> not_found.
    result = tools_mod.detail(services, tools_mod.BookDetailParams(id="9999999", source="gutenberg"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "not_found"

    # 404 on an author -> not_found.
    result = tools_mod.author(services, tools_mod.BookAuthorParams(author_id="OL999999999A"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "not_found"

    # Server error -> http.
    raise_exc(urllib.error.HTTPError("https://x", 500, "Server Error", {}, None))
    result = tools_mod.search(services, tools_mod.BookSearchParams(query="dune", source="openlibrary"))
    assert isinstance(result, ToolError) and result.details["reason"] == "http"
    assert "500" in result.message

    raise_exc(urllib.error.URLError("offline"))
    result = tools_mod.search(services, tools_mod.BookSearchParams(query="dune"))
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    raise_exc(TimeoutError("slow"))
    result = tools_mod.detail(services, tools_mod.BookDetailParams(id="1342"))
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    # Malformed JSON.
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"<html>not json</html>"),
    )
    result = tools_mod.detail(services, tools_mod.BookDetailParams(id="1342"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "bad_upstream_response"

    # Response size cap.
    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"x" * 64),
    )
    result = tools_mod.detail(services, tools_mod.BookDetailParams(id="1342"))
    assert isinstance(result, ToolError) and result.details["reason"] == "too_large"
    assert "too large" in result.message.lower()


def test_fetcher_exception_maps_to_network_error(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"openlibrary.org": RuntimeError("boom")})
    services = _services(tmp_path)
    with pytest.raises(store_mod.BookError) as excinfo:
        store_mod.BookStore(services, fetcher=fetch).search("dune", source="openlibrary")
    assert excinfo.value.reason == "network"
    assert "boom" not in str(excinfo.value)


def test_tool_schema_strictness_and_toolerror_paths(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        if "search/authors.json" in request.full_url:
            return _FakeResponse(_fixture("ol_author_search.json"))
        if "openlibrary.org/search.json" in request.full_url:
            return _FakeResponse(_fixture("ol_search_dune.json"))
        if "gutendex.com/books/?" in request.full_url:
            return _FakeResponse(_fixture("gut_search_pride.json"))
        if "gutendex.com" in request.full_url:
            return _FakeResponse(_fixture("gut_book_1342.json"))
        return _FakeResponse(_fixture("ol_work_dune.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        status = host.call_tool("book_status", {})
        assert status["ok"] is True and status["keyless"] is True

        search = host.call_tool("book_search", {"query": "dune"})
        assert search["source"] == "all"
        assert search["counts"] == {"openlibrary": 131, "gutenberg": 38}

        detail = host.call_tool("book_detail", {"id": "1342"})
        assert detail["source"] == "gutenberg"
        assert detail["download_count"] == 208430

        author = host.call_tool("book_author", {"query": "frank herbert"})
        assert author["count"] == 104
        assert author["results"][0]["id"] == "/authors/OL79034A"

        bad_id = host.call_tool("book_detail", {"id": "nope"})
        assert isinstance(bad_id, ToolError)
        assert bad_id.details["reason"] == "invalid_id"

        bad_author = host.call_tool("book_author", {})
        assert isinstance(bad_author, ToolError)
        assert bad_author.details["reason"] == "invalid_request"

        empty = host.call_tool("book_search", {"query": "   "})
        assert isinstance(empty, ToolError)
        assert empty.details["reason"] == "invalid_query"

        with pytest.raises(ArgumentError):
            host.call_tool("book_detail", {})
        with pytest.raises(ArgumentError):
            host.call_tool("book_search", {"query": "dune", "limit": 26})
        with pytest.raises(ArgumentError):
            host.call_tool("book_search", {"query": "dune", "limit": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("book_search", {"query": "dune", "source": "bogus"})
        with pytest.raises(ArgumentError):
            host.call_tool("book_search", {"query": 42})  # type: ignore[arg-type]


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append(request.full_url)
        url = request.full_url
        if "search/authors.json" in url:
            return _FakeResponse(_fixture("ol_author_search.json"))
        if "authors/OL79034A/works.json" in url:
            return _FakeResponse(_fixture("ol_author_works.json"))
        if "authors/OL79035A.json" in url:
            return _FakeResponse(_fixture("ol_author_second.json"))
        if "authors/OL79034A.json" in url:
            return _FakeResponse(_fixture("ol_author_herbert.json"))
        if "editions.json" in url:
            return _FakeResponse(_fixture("ol_editions_dune.json"))
        if "works/OL893414W.json" in url:
            return _FakeResponse(_fixture("ol_work_dune.json"))
        if "openlibrary.org/search.json" in url:
            return _FakeResponse(_fixture("ol_search_dune.json"))
        if "gutendex.com/books/?" in url:
            return _FakeResponse(_fixture("gut_search_pride.json"))
        return _FakeResponse(_fixture("gut_book_1342.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        root = host.run_command("book")
        assert root.status == 0 and "eva book search" in root.text

        status_text = host.run_command("book status")
        assert status_text.status == 0
        assert "Open Library" in status_text.text
        assert "Gutendex" in status_text.text

        status_json = host.run_command("book status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["keyless"] is True
        assert payload["timeout_seconds"] == 15.0

        search_json = host.run_command(
            "book search", ["dune", "--source", "openlibrary", "--limit", "2", "--json"]
        )
        assert search_json.status == 0
        search = json.loads(search_json.text)
        assert search["source"] == "openlibrary"
        assert search["limit"] == 2
        assert search["results"][0]["id"] == "/works/OL893414W"
        last_query = urllib.parse.parse_qs(urllib.parse.urlparse(captured[-1]).query)
        assert last_query["q"] == ["dune"]
        assert last_query["limit"] == ["2"]

        search_text = host.run_command("book search", ["dune", "--source", "gutenberg"])
        assert search_text.status == 0
        assert "Pride and Prejudice" in search_text.text
        assert "Project Gutenberg" in search_text.text

        # CLI --limit above the cap is clamped to 25.
        clamped = host.run_command(
            "book search", ["dune", "--source", "openlibrary", "--limit", "99", "--json"]
        )
        assert clamped.status == 0
        assert json.loads(clamped.text)["limit"] == 25

        detail_json = host.run_command("book detail", ["/works/OL893414W", "--json"])
        assert detail_json.status == 0
        detail = json.loads(detail_json.text)
        assert detail["title"] == "Dune"
        assert detail["authors"] == ["Frank Herbert", "Brian Herbert"]
        assert detail["first_publish_year"] == 1990

        detail_text = host.run_command("book detail", ["1342"])
        assert detail_text.status == 0
        assert "Pride and Prejudice" in detail_text.text
        assert "https://www.gutenberg.org/ebooks/1342" in detail_text.text

        author_json = host.run_command("book author", ["/authors/OL79034A", "--json"])
        assert author_json.status == 0
        author = json.loads(author_json.text)
        assert author["name"] == "Frank Herbert"
        assert author["work_count"] == 149
        assert author["works_top"][0]["key"] == "/works/OL893421W"

        author_text = host.run_command("book author", ["--query", "frank herbert"])
        assert author_text.status == 0
        assert "Frank Herbert" in author_text.text
        assert "/authors/OL79034A" in author_text.text

        bad_detail = host.run_command("book detail", ["nope"])
        assert bad_detail.status == 1
        assert bad_detail.text.startswith("✗")

        empty_query = host.run_command("book search", ["   "])
        assert empty_query.status == 1
        assert empty_query.text.startswith("✗")

        # CLI network error path.
        def offline(request, timeout=None):
            raise urllib.error.URLError("no route")

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
        failed = host.run_command("book search", ["dune"])
        assert failed.status == 1
        assert failed.text.startswith("✗")
        assert "network" in failed.text.lower()


def test_readme_and_licence_files_present():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Open Library" in readme and "Project Gutenberg" in readme
    assert "gutendex.com" in readme
    assert "openlibrary.org" in readme
    assert "public domain" in readme.lower()
    assert "book_status" in readme and "book_search" in readme
    assert "book_detail" in readme and "book_author" in readme
    assert "LICENSE" in {p.name for p in ROOT.iterdir()}
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in licence and "Akita Labs" in licence
