"""Behavioural tests driven through the Eva SDK test host.

The fixture libraries are built from scratch in a temporary directory using
calibre's table and column names.  Titles, people, publishers and values are
invented placeholders shaped like a real catalogue's: a year-0101 "no date",
an empty series position, half-star ratings, accented names, a Windows-1252
TXT file, and EPUBs with several spine documents.  The same fixtures also
carry the material that must be refused — a book path escaping its library,
an EPUB declaring entities, an oversized zip member, a corrupt zip, and a
WAL database with a pending write-ahead log.

Optional real-material tests (``CALIBRE_LIBRARY_REAL`` and
``CALIBRE_REAL_EPUBS``) are skipped unless their variables are set.
"""

import hashlib
import importlib
import json
import os
import socket
import sqlite3
import zipfile
from pathlib import Path

import pytest

from hermes_sdk import ToolError
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "calibre-library"

# The calibre tables and columns this plugin reads.
SCHEMA = [
    """
    CREATE TABLE books (
        id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL DEFAULT 'Unknown',
        sort TEXT, timestamp TIMESTAMP, pubdate TIMESTAMP,
        series_index REAL NOT NULL DEFAULT 1.0, author_sort TEXT,
        isbn TEXT DEFAULT '', lccn TEXT DEFAULT '', path TEXT NOT NULL DEFAULT '',
        flags INTEGER NOT NULL DEFAULT 1, uuid TEXT, has_cover BOOL DEFAULT 0,
        last_modified TIMESTAMP)
    """,
    "CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT NOT NULL, sort TEXT, link TEXT NOT NULL DEFAULT '')",
    "CREATE TABLE books_authors_link (id INTEGER PRIMARY KEY, book INTEGER NOT NULL, author INTEGER NOT NULL)",
    "CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT NOT NULL)",
    "CREATE TABLE books_tags_link (id INTEGER PRIMARY KEY, book INTEGER NOT NULL, tag INTEGER NOT NULL)",
    "CREATE TABLE series (id INTEGER PRIMARY KEY, name TEXT NOT NULL, sort TEXT)",
    "CREATE TABLE books_series_link (id INTEGER PRIMARY KEY, book INTEGER NOT NULL, series INTEGER NOT NULL)",
    "CREATE TABLE publishers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, sort TEXT)",
    "CREATE TABLE books_publishers_link (id INTEGER PRIMARY KEY, book INTEGER NOT NULL, publisher INTEGER NOT NULL)",
    "CREATE TABLE languages (id INTEGER PRIMARY KEY, lang_code TEXT NOT NULL)",
    """
    CREATE TABLE books_languages_link (
        id INTEGER PRIMARY KEY, book INTEGER NOT NULL, lang_code INTEGER NOT NULL,
        item_order INTEGER NOT NULL DEFAULT 0)
    """,
    "CREATE TABLE ratings (id INTEGER PRIMARY KEY, rating INTEGER)",
    "CREATE TABLE books_ratings_link (id INTEGER PRIMARY KEY, book INTEGER NOT NULL, rating INTEGER NOT NULL)",
    "CREATE TABLE comments (id INTEGER PRIMARY KEY, book INTEGER NOT NULL, text TEXT NOT NULL)",
    """
    CREATE TABLE data (
        id INTEGER PRIMARY KEY, book INTEGER NOT NULL, format TEXT NOT NULL,
        uncompressed_size INTEGER NOT NULL, name TEXT NOT NULL)
    """,
    """
    CREATE TABLE identifiers (
        id INTEGER PRIMARY KEY, book INTEGER NOT NULL,
        type TEXT NOT NULL DEFAULT 'isbn', val TEXT NOT NULL)
    """,
]

CHAPTERS = [
    ("Chapter One: The Lamp Room", "Mira trimmed the wick and watched the fog roll in."),
    ("Chapter Two: Oil and Cloth", "She cleaned the glass twice before lighting the flame."),
    ("Chapter Three: The Night Watch", "By midnight the harbour lay dark under a thin moon."),
]
LONG_PARAGRAPHS = [
    f"Passage {i}: " + " ".join(f"token{i}-{j}" for j in range(40)) for i in range(60)
]
HARBOUR_PDF = b"%PDF-1.4 sample"


def _write_epub(path, documents, *, extra_manifest="", container=None,
                opf_doctype=False, extra_spine=""):
    """Write a minimal EPUB 3 archive with its package document in ``OPS/``."""
    manifest_items, spine_refs = [], []
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
        archive.writestr("META-INF/container.xml", container or (
            '<?xml version="1.0"?>'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OPS/package.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>'
        ))
        for position, (href, media_type, body, linear) in enumerate(documents):
            manifest_items.append(
                f'<item id="doc{position}" href="{href}" media-type="{media_type}"/>'
            )
            linear_attr = ' linear="no"' if linear is False else ""
            spine_refs.append(f'<itemref idref="doc{position}"{linear_attr}/>')
            archive.writestr(f"OPS/{href.replace('%20', ' ')}", body)
        declaration = '<!DOCTYPE package [<!ENTITY x "xxxxxxxxxx">]>' if opf_doctype else ""
        archive.writestr("OPS/package.opf", (
            f'<?xml version="1.0"?>{declaration}'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            f"<metadata/><manifest>{''.join(manifest_items)}{extra_manifest}</manifest>"
            f"<spine>{''.join(spine_refs)}{extra_spine}</spine></package>"
        ))
    return path


def _xhtml(heading, body_html):
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head>'
        f"<title>{heading}</title><style>p{{color:red}}</style></head>"
        f"<body>{body_html}</body></html>"
    )


def _sample_epub(path):
    documents = [(
        "cover.svg", "image/svg+xml",
        "<svg xmlns='http://www.w3.org/2000/svg'><text>Cover</text></svg>", None,
    )]
    documents += [
        (f"text/ch{i}.xhtml", "application/xhtml+xml",
         _xhtml(title, f"<h1>{title}</h1><p>{text}</p><script>steal()</script>"), None)
        for i, (title, text) in enumerate(CHAPTERS, start=1)
    ]
    documents.append((
        "text/notes%20page.xhtml", "application/xhtml+xml",
        _xhtml("Notes", "<h2>Notes</h2><ul><li>A footnote.</li></ul>"), False,
    ))
    documents.append((
        "text/empty.xhtml", "application/xhtml+xml", _xhtml("Blank", "<div></div>"), None,
    ))
    _write_epub(path, documents, extra_manifest='<item id="img" href="i.png" media-type="image/png"/>')


def _oversized_epub(path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "META-INF/container.xml",
            '<container><rootfiles><rootfile full-path="p.opf"/></rootfiles></container>',
        )
        archive.writestr("p.opf", (
            '<package><manifest><item id="a" href="big.xhtml" '
            'media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="a"/></spine></package>'
        ))
        archive.writestr("big.xhtml", b"\0" * (40 * 1024 * 1024))


class FixtureLibrary:
    """Create one fake calibre library: database plus per-book files."""

    def __init__(self, root: Path, journal="delete"):
        self.root = root
        root.mkdir(parents=True)
        self.connection = sqlite3.connect(root / "metadata.db")
        self.connection.execute(f"PRAGMA journal_mode={journal}")
        for statement in SCHEMA:
            self.connection.execute(statement)
        self._known: dict[tuple[str, str], int] = {}

    def _linked_id(self, table, column, value):
        key = (table, value)
        if key not in self._known:
            cursor = self.connection.execute(
                f"INSERT INTO {table}({column}) VALUES (?)", (value,)
            )
            self._known[key] = cursor.lastrowid
        return self._known[key]

    def add_book(self, book_id, title, authors, *, sort_title=None, folder=None,
                 files=(), series=None, series_index=1.0, tags=(), publisher=None,
                 languages=(), rating=None, comment=None, identifiers=(),
                 pubdate="0101-01-01 00:00:00+00:00", added="2026-01-02 10:00:00+00:00"):
        folder = folder or f"{authors[0]}/{title} ({book_id})"
        self.connection.execute(
            "INSERT INTO books(id, title, sort, timestamp, pubdate, series_index, "
            "path, uuid, has_cover) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)",
            (book_id, title, sort_title or title, added, pubdate, series_index,
             folder, f"uuid-{book_id}"),
        )
        for author in authors:
            self.connection.execute(
                "INSERT INTO books_authors_link(book, author) VALUES (?, ?)",
                (book_id, self._linked_id("authors", "name", author)),
            )
        if series:
            self.connection.execute(
                "INSERT INTO books_series_link(book, series) VALUES (?, ?)",
                (book_id, self._linked_id("series", "name", series)),
            )
        for tag in tags:
            self.connection.execute(
                "INSERT INTO books_tags_link(book, tag) VALUES (?, ?)",
                (book_id, self._linked_id("tags", "name", tag)),
            )
        if publisher:
            self.connection.execute(
                "INSERT INTO books_publishers_link(book, publisher) VALUES (?, ?)",
                (book_id, self._linked_id("publishers", "name", publisher)),
            )
        for order, code in enumerate(languages):
            self.connection.execute(
                "INSERT INTO books_languages_link(book, lang_code, item_order) VALUES (?, ?, ?)",
                (book_id, self._linked_id("languages", "lang_code", code), order),
            )
        if rating is not None:
            self.connection.execute(
                "INSERT INTO books_ratings_link(book, rating) VALUES (?, ?)",
                (book_id, self._linked_id("ratings", "rating", rating)),
            )
        if comment:
            self.connection.execute(
                "INSERT INTO comments(book, text) VALUES (?, ?)", (book_id, comment)
            )
        for kind, value in identifiers:
            self.connection.execute(
                "INSERT INTO identifiers(book, type, val) VALUES (?, ?, ?)",
                (book_id, kind, value),
            )
        stem = f"{title} - {authors[0]}"
        for fmt, content in files:
            recorded_size = len(content) if isinstance(content, bytes) else 0
            self.connection.execute(
                "INSERT INTO data(book, format, uncompressed_size, name) VALUES (?, ?, ?, ?)",
                (book_id, fmt, recorded_size, stem),
            )
            if content is None:
                continue
            target = self.root / folder / f"{stem}.{fmt.lower()}"
            target.parent.mkdir(parents=True, exist_ok=True)
            if callable(content):
                content(target)
            else:
                target.write_bytes(content)

    def close(self):
        self.connection.commit()
        self.connection.close()


@pytest.fixture(scope="session")
def libraries(tmp_path_factory):
    """Three usable libraries, one with a pending WAL, and a non-library."""
    base = tmp_path_factory.mktemp("calibre-fixture")

    sample = FixtureLibrary(base / "Sample Library")
    sample.add_book(
        1, "Harbour Lights over Cedar Bay", ["Mira Solen"],
        files=[("EPUB", _sample_epub), ("PDF", HARBOUR_PDF)],
        series="Coastal Tales", series_index=1.0, tags=["Seaside", "Retold"],
        publisher="Northgate Press", languages=["eng"], rating=10,
        comment="<div><p>A <b>beacon</b> marks the shallows.</p>"
                "<ul><li>Annotated</li></ul></div>",
        identifiers=[("isbn", "9780000001111"), ("archiveid", "A-4721")],
        pubdate="1922-04-18 00:00:00+00:00", added="2026-03-01 09:00:00+00:00",
    )
    sample.add_book(
        2, "Beyond the Shingle Shore", ["Mira Solen"],
        files=[("EPUB", lambda p: _write_epub(p, [(
            "a.xhtml", "application/xhtml+xml",
            _xhtml("Shore", "<p>" + "</p><p>".join(LONG_PARAGRAPHS) + "</p>"), None,
        )]))],
        series="Coastal Tales", series_index=2.0, tags=["retold"],
        added="2026-03-02 09:00:00+00:00",
    )
    sample.add_book(
        3, "Das Fensterbuch", ["Jonas Keller", "Renata Gonçalves"],
        sort_title="Fensterbuch, Das",
        files=[("TXT", "Sie hörte ferne Schritte.\r\nEin gutes Zeichen, dachte sie.\r\n"
                        .encode("cp1252"))],
        tags=["Côtière"], languages=["deu", "eng"], series="Jüngel Tales",
        series_index="", added="2026-03-03 09:00:00+00:00",
    )
    sample.add_book(
        4, "Short Notes in UTF-8", ["Ünal Öz"],
        files=[("TXT", "\ufeffRésumé — café über\n".encode("utf-8"))],
        added="2026-03-04 09:00:00+00:00",
    )
    sample.add_book(
        5, "Panel Story Only", ["Pip Larkspur"],
        files=[("CBR", b"Rar!"), ("MOBI", b"BOOKMOBI")], rating=4,
    )
    sample.add_book(
        6, "Outside Sample", ["Rowan Pike"], folder="../outside (6)",
        files=[("TXT", None)],
    )
    (base / "outside (6)").mkdir()
    (base / "outside (6)" / "Outside Sample - Rowan Pike.txt").write_text(
        "should never be read"
    )
    sample.add_book(7, "Missing File Story", ["June Park"], files=[("EPUB", None)])
    sample.add_book(
        8, "Entity Sample", ["Nora Vale"],
        files=[("EPUB", lambda p: _write_epub(p, [(
            "a.xhtml", "application/xhtml+xml", _xhtml("x", "<p>x</p>"), None,
        )], opf_doctype=True))],
    )
    sample.add_book(9, "Bulky Archive", ["Nora Vale"], files=[("EPUB", _oversized_epub)])
    sample.add_book(
        10, "Broken Archive", ["Nora Vale"], files=[("EPUB", b"PK\x03\x04 not a real zip")]
    )
    sample.add_book(11, "100%_done", ["Sam Ivers"], files=[("TXT", b"wildcards")])
    sample.add_book(12, "Lights in the Fog", ["Mira Solen"], files=[("TXT", b"fog")])
    sample.close()

    project = FixtureLibrary(base / "Project Books")
    project.add_book(
        1, "Harbour Rosters", ["Ada Finch"], files=[("TXT", b"rows and columns")],
        tags=["Office"],
    )
    project.close()

    logged = FixtureLibrary(base / "Logged Library", journal="wal")
    logged.add_book(1, "Harbour Log", ["Logan Reed"], files=[("TXT", b"logged")])
    logged.close()
    (base / "Logged Library" / "metadata.db-wal").write_bytes(b"")

    busy = FixtureLibrary(base / "Busy Library", journal="wal")
    busy.add_book(1, "Routine Ledger", ["Casey Drew"], files=[("TXT", b"busy")])
    busy.close()
    _leave_pending_wal(base / "Busy Library" / "metadata.db",
                       tmp_path_factory.mktemp("busy-fixture"))

    (base / "Not a library").mkdir()
    return base


def _leave_pending_wal(database: Path, scratch: Path):
    """Copy a database, write to the copy without checkpointing, copy back."""
    working = scratch / "metadata.db"
    working.write_bytes(database.read_bytes())
    writer = sqlite3.connect(working)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("UPDATE books SET title = 'Changed Title'")
    writer.commit()
    for suffix in ("", "-wal", "-shm"):
        source = scratch / f"metadata.db{suffix}"
        (database.parent / f"metadata.db{suffix}").write_bytes(source.read_bytes())
    writer.close()
    assert (database.parent / "metadata.db-wal").stat().st_size > 0


def _snapshot(folder: Path):
    return {
        path.relative_to(folder).as_posix(): (
            path.stat().st_size,
            path.stat().st_mtime_ns,
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in sorted(folder.rglob("*")) if path.is_file()
    }


def _make_host(plugin, tmp_path, settings, *, policy=None):
    services = FakeServices(
        settings=settings, profile_home=tmp_path, profile="default", policy=policy
    )
    return TestHost(plugin.plugin, services=services, plugin_id=PLUGIN_ID)


def _tool_callers(host):
    return {
        name: (lambda args, _name=name: host.call_tool(_name, args))
        for name in ("calibre_search", "calibre_book", "calibre_read")
    }


def _invoke(tool, args):
    result = tool(args)
    if isinstance(result, ToolError):
        return {"error": result.message}
    return result


@pytest.fixture
def sample(plugin, libraries, tmp_path):
    host = _make_host(plugin, tmp_path, {"paths": [str(libraries / "Sample Library")]})
    with host:
        yield _tool_callers(host)


@pytest.fixture
def every(plugin, libraries, tmp_path):
    host = _make_host(plugin, tmp_path, {"paths": [
        str(libraries / name) for name in (
            "Sample Library", "Project Books", "Logged Library",
            "Busy Library", "Not a library",
        )
    ]})
    with host:
        yield _tool_callers(host)


MAIN_LIBRARY = "Sample_Library"
MAIN_EPUB_RELATIVE = (
    "Mira Solen/Harbour Lights over Cedar Bay (1)/"
    "Harbour Lights over Cedar Bay - Mira Solen.epub"
)


def test_registers_exactly_the_declared_tools(plugin):
    manifest = (ROOT / "plugin.yaml").read_text()
    tools = {tool.name: tool for tool in plugin.plugin.tools}
    assert sorted(tools) == ["calibre_book", "calibre_read", "calibre_search"]
    assert {tool.toolset for tool in tools.values()} == {"calibre_library"}
    for name in tools:
        assert f"- {name}" in manifest
    assert plugin.plugin.declarations()["provides_tools"] == sorted(tools)


def test_tool_schemas_expose_the_expected_arguments(plugin):
    tools = {tool.name: tool for tool in plugin.plugin.tools}
    search = tools["calibre_search"].schema["parameters"]
    assert set(search["properties"]) == {
        "query", "author", "series", "tag", "format", "language",
        "library", "sort", "limit",
    }
    assert search.get("required", []) == []
    book = tools["calibre_book"].schema["parameters"]
    assert set(book["properties"]) == {"book_id", "library"}
    assert book["required"] == ["book_id"]
    read = tools["calibre_read"].schema["parameters"]
    assert set(read["properties"]) == {"book_id", "library", "format", "offset"}
    assert read["required"] == ["book_id"]
    assert "Search the user's calibre e-book libraries" in tools["calibre_search"].description
    assert "Show everything calibre records about one book" in tools["calibre_book"].description
    assert "Read a book's text from its EPUB or TXT file" in tools["calibre_read"].description


def test_tools_are_offered_only_while_paths_are_configured(plugin, libraries, tmp_path):
    def availability(settings):
        host = _make_host(plugin, tmp_path, settings)
        with host:
            return {name: host.is_tool_available(name) for name in
                    ("calibre_search", "calibre_book", "calibre_read")}

    assert availability({})["calibre_search"] is False
    assert availability({"paths": []})["calibre_search"] is False
    configured = availability({"paths": [str(libraries / "Sample Library")]})
    assert configured == {
        "calibre_search": True, "calibre_book": True, "calibre_read": True,
    }
    # Invalid settings hide the tools rather than raising.
    assert availability({"paths": [1]})["calibre_search"] is False
    assert availability({
        "paths": [str(libraries / "Sample Library")], "max_chars": 10,
    })["calibre_search"] is False


def test_missing_and_mistyped_arguments_are_refused_by_schema(plugin, tmp_path):
    host = _make_host(plugin, tmp_path, {})
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("calibre_book", {})
        with pytest.raises(ArgumentError):
            host.call_tool("calibre_read", {})
        with pytest.raises(ArgumentError):
            host.call_tool("calibre_read", {"book_id": "one"})
        with pytest.raises(ArgumentError):
            host.call_tool("calibre_search", {"query": 3})
        with pytest.raises(ArgumentError):
            host.call_tool("calibre_search", {"limit": "ten"})
        with pytest.raises(ArgumentError):
            host.call_tool("calibre_search", {"limit": None})


def test_unknown_extra_arguments_are_ignored(plugin, libraries, tmp_path):
    host = _make_host(plugin, tmp_path, {"paths": [str(libraries / "Sample Library")]})
    with host:
        found = host.call_tool(
            "calibre_search", {"query": "coastal northgate", "bogus": "ignored"}
        )
    assert found["results"][0]["book_id"] == 1


def test_search_summarises_each_book(sample):
    # The beacon is only in the description, which search does not cover.
    assert _invoke(sample["calibre_search"], {"query": "beacon coastal northgate"})["results"] == []
    found = _invoke(sample["calibre_search"], {"query": "coastal northgate"})
    assert found["results"] == [{
        "library": MAIN_LIBRARY, "book_id": 1,
        "title": "Harbour Lights over Cedar Bay", "authors": ["Mira Solen"],
        "series": "Coastal Tales", "series_index": 1,
        "tags": ["Retold", "Seaside"], "formats": ["EPUB", "PDF"],
        "languages": ["eng"], "published": "1922-04-18", "rating": 5,
    }]
    assert found["matches"] == {MAIN_LIBRARY: 1}


def test_calibre_no_date_empty_series_index_and_half_star_ratings(sample):
    fenster = _invoke(sample["calibre_search"], {"query": "fensterbuch"})["results"][0]
    assert "published" not in fenster
    assert fenster["series"] == "Jüngel Tales" and "series_index" not in fenster
    assert fenster["languages"] == ["deu", "eng"]
    assert fenster["authors"] == ["Jonas Keller", "Renata Gonçalves"]
    panel = _invoke(sample["calibre_search"], {"query": "panel"})["results"][0]
    assert panel["rating"] == 2 and panel["formats"] == ["CBR", "MOBI"]


def test_matching_ignores_case_and_accents(sample):
    search = sample["calibre_search"]
    assert [b["book_id"] for b in _invoke(search, {"query": "GONCALVES"})["results"]] == [3]
    assert [b["book_id"] for b in _invoke(search, {"query": "jungel"})["results"]] == [3]
    assert [b["book_id"] for b in _invoke(search, {"tag": "cotiere"})["results"]] == [3]
    assert [b["book_id"] for b in _invoke(search, {"author": "unal oz"})["results"]] == [4]


def test_query_words_can_match_different_fields_and_identifiers(sample):
    search = sample["calibre_search"]
    assert [b["book_id"] for b in _invoke(search, {"query": "solen shingle"})["results"]] == [2]
    assert [b["book_id"] for b in _invoke(search, {"query": "9780000001111"})["results"]] == [1]
    assert [b["book_id"] for b in _invoke(search, {"query": "A-4721"})["results"]] == [1]
    assert [b["book_id"] for b in _invoke(search, {"query": "%_"})["results"]] == [11]


def test_filters_narrow_the_results(sample):
    search = sample["calibre_search"]
    assert [b["book_id"] for b in _invoke(
        search, {"tag": "Retold", "sort": "title"})["results"]] == [2, 1]
    assert _invoke(search, {"tag": "Reto"})["results"] == []
    assert [b["book_id"] for b in _invoke(
        search, {"series": "coast", "sort": "title"})["results"]] == [2, 1]
    assert [b["book_id"] for b in _invoke(search, {"format": "mobi"})["results"]] == [5]
    assert [b["book_id"] for b in _invoke(search, {"language": "DEU"})["results"]] == [3]
    assert [b["book_id"] for b in _invoke(
        search, {"query": "harbour", "format": "pdf"})["results"]] == [1]


def test_sort_orders(sample):
    def ids(args):
        return [b["book_id"] for b in _invoke(
            sample["calibre_search"], {**args, "limit": 4})["results"]]

    assert ids({"sort": "added"}) == [4, 3, 2, 1]
    assert ids({"sort": "title"}) == [11, 2, 10, 9]
    assert ids({"sort": "published"})[0] == 1  # only dated book; no-date sorts last


def test_relevance_puts_titles_starting_with_the_query_first(sample):
    lights = _invoke(sample["calibre_search"], {"query": "lights"})["results"]
    assert [b["book_id"] for b in lights] == [12, 1]
    harbour = _invoke(sample["calibre_search"], {"query": "harbour", "sort": "relevance"})["results"]
    assert harbour[0]["book_id"] == 1


def test_searching_every_library_interleaves_and_reports_unusable_ones(every, libraries):
    found = _invoke(every["calibre_search"], {"query": "harbour", "limit": 4})
    assert [(b["library"], b["book_id"]) for b in found["results"]] == [
        (MAIN_LIBRARY, 1), ("Project_Books", 1), ("Logged_Library", 1),
    ]
    assert found["matches"] == {
        MAIN_LIBRARY: 1, "Project_Books": 1, "Logged_Library": 1,
    }
    problems = "\n".join(found["unavailable"])
    assert "unsaved changes in metadata.db-wal" in problems
    assert f"{libraries / 'Not a library'}: not a calibre library" in problems
    assert len(found["unavailable"]) == 2


def test_book_shows_everything_calibre_records(sample):
    book = _invoke(sample["calibre_book"], {"book_id": 1})
    assert book["publisher"] == "Northgate Press" and book["added"] == "2026-03-01"
    assert book["identifiers"] == {"archiveid": "A-4721", "isbn": "9780000001111"}
    assert book["description"] == "A beacon marks the shallows.\n\n- Annotated"
    assert book["files"] == [
        {"format": "EPUB", "size": 0, "readable": True,
         "file": MAIN_EPUB_RELATIVE, "present": True},
        {"format": "PDF", "size": len(HARBOUR_PDF), "readable": False,
         "file": "Mira Solen/Harbour Lights over Cedar Bay (1)/"
                 "Harbour Lights over Cedar Bay - Mira Solen.pdf",
         "present": True},
    ]
    assert book["has_cover"] is False


def test_book_reports_missing_and_escaping_files(sample):
    assert _invoke(sample["calibre_book"], {"book_id": 7})["files"][0]["present"] is False
    escape = _invoke(sample["calibre_book"], {"book_id": 6})["files"][0]
    assert "points outside the library" in escape["problem"] and "file" not in escape


def test_read_an_epub_in_reading_order_with_chapters(sample):
    page = _invoke(sample["calibre_read"], {"book_id": 1})
    text = page["text"]
    assert page["format"] == "EPUB"
    assert page["skipped_documents"] == 1 and page["next_offset"] is None
    assert text.startswith("# Chapter One: The Lamp Room\n\nMira trimmed the wick")
    assert "steal()" not in text and "color:red" not in text
    titles = [chapter["title"] for chapter in page["chapters"]]
    assert titles == [title for title, _body in CHAPTERS] + ["Notes"]
    for chapter in page["chapters"]:
        assert text[chapter["offset"]:].startswith("#"), chapter
        assert chapter["offset"] == 0 or \
            text[chapter["offset"] - 2:chapter["offset"]] == "\n\n"
    assert text.endswith("## Notes\n\n- A footnote.")


def test_long_books_are_read_in_parts_that_join_up(plugin, libraries, tmp_path):
    host = _make_host(plugin, tmp_path, {
        "paths": [str(libraries / "Sample Library")], "max_chars": 1000,
    })
    with host:
        read = _tool_callers(host)["calibre_read"]
        parts, offset = [], 0
        while offset is not None:
            part = _invoke(read, {"book_id": 2, "offset": offset})
            assert len(part["text"]) <= 1000
            assert ("chapters" in part) == (offset == 0)
            parts.append(part["text"])
            offset = part["next_offset"]
        whole = "".join(parts)
        assert len(parts) > 2 and len(whole) == part["total_chars"]
        assert all(paragraph in whole for paragraph in LONG_PARAGRAPHS)


def test_txt_books_are_decoded_as_utf8_or_cp1252(sample):
    windows = _invoke(sample["calibre_read"], {"book_id": 3})
    assert (windows["format"], windows["encoding"]) == ("TXT", "cp1252")
    assert windows["text"] == "Sie hörte ferne Schritte.\nEin gutes Zeichen, dachte sie."
    utf8 = _invoke(sample["calibre_read"], {"book_id": 4})
    assert (utf8["encoding"], utf8["text"]) == ("utf-8", "Résumé — café über")


@pytest.mark.parametrize("args, message", [
    ({"book_id": 5}, "has no EPUB or TXT file to read (it has CBR, MOBI)"),
    ({"book_id": 1, "format": "PDF"}, "PDF cannot be read as text"),
    ({"book_id": 1, "format": "TXT"}, "has no TXT file; it has EPUB, PDF"),
    ({"book_id": 6}, "points outside the library"),
    ({"book_id": 7}, "missing from the library folder"),
    ({"book_id": 8}, "declares a DTD or entities"),
    ({"book_id": 9}, "unpacks to more than 32 MB"),
    ({"book_id": 10}, "not a readable EPUB (zip) file"),
    ({"book_id": 99}, "no book 99"),
    ({"book_id": 0}, "book_id must be an integer"),
    ({"book_id": 1, "offset": -1}, "offset must be"),
    ({"book_id": 1, "library": "nope"}, "no library 'nope'"),
])
def test_read_errors_are_reported_not_raised(sample, args, message):
    assert message in _invoke(sample["calibre_read"], args)["error"]


def test_nothing_outside_the_library_is_read(sample, libraries, monkeypatch):
    opened = []
    real_open = open

    def tracking_open(file, *args, **kwargs):
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", tracking_open)
    _invoke(sample["calibre_read"], {"book_id": 6})
    _invoke(sample["calibre_book"], {"book_id": 6})
    assert not any("outside" in path for path in opened), opened


def test_library_is_required_only_when_several_are_configured(every):
    assert "library is required" in _invoke(every["calibre_book"], {"book_id": 1})["error"]
    project = _invoke(every["calibre_book"], {"book_id": 1, "library": "Project_Books"})
    assert project["title"] == "Harbour Rosters"
    assert _invoke(every["calibre_read"],
                   {"book_id": 1, "library": "Logged_Library"})["text"] == "logged"
    assert "unsaved changes" in _invoke(
        every["calibre_read"], {"book_id": 1, "library": "Busy_Library"})["error"]


def test_search_and_book_argument_errors(sample):
    search = sample["calibre_search"]
    assert "limit must be" in _invoke(search, {"limit": 51})["error"]
    assert "sort must be one of" in _invoke(search, {"sort": "random"})["error"]
    assert "tag must be" in _invoke(search, {"tag": " "})["error"]
    assert "library must be" in _invoke(search, {"library": " "})["error"]
    assert "no library" in _invoke(search, {"library": "nope"})["error"]
    assert "limit must be" in _invoke(search, {"limit": 0})["error"]
    with pytest.raises(ArgumentError):
        search({"query": 3})
    with pytest.raises(ArgumentError):
        sample["calibre_book"]({})


@pytest.mark.parametrize("settings, message", [
    ({}, "no calibre libraries are configured"),
    ({"paths": [1]}, "must be a list"),
    ({"paths": ["/tmp"], "max_chars": 10}, "max_chars"),
])
def test_invalid_settings_are_reported(plugin, tmp_path, settings, message):
    host = _make_host(plugin, tmp_path, settings)
    with host:
        result = _invoke(_tool_callers(host)["calibre_search"], {})
    assert message in result["error"]


def test_duplicate_library_ids_are_reported(plugin, libraries, tmp_path):
    twin = tmp_path / "Sample Library"
    twin.mkdir()
    (twin / "metadata.db").write_bytes((libraries / "Sample Library" / "metadata.db").read_bytes())
    host = _make_host(plugin, tmp_path, {
        "paths": [str(libraries / "Sample Library"), str(twin)],
    })
    with host:
        found = _invoke(_tool_callers(host)["calibre_search"], {"query": "harbour"})
    assert [b["library"] for b in found["results"]] == [MAIN_LIBRARY]
    assert "already" in found["unavailable"][0] and str(twin) in found["unavailable"][0]


def test_every_connection_is_read_only_and_closed_and_nothing_changes(
        plugin, every, libraries, monkeypatch):
    catalog = importlib.import_module(f"{plugin.__name__}.catalog")
    opened, real_connect = [], sqlite3.connect

    class Tracked(sqlite3.Connection):
        closed = False

        def close(self):
            self.closed = True
            super().close()

    def connect(database, *args, **kwargs):
        connection = real_connect(database, *args, factory=Tracked, **kwargs)
        opened.append((database, kwargs.get("uri"), connection))
        return connection

    monkeypatch.setattr(catalog.sqlite3, "connect", connect)
    before = _snapshot(libraries)
    _invoke(every["calibre_search"], {"query": "harbour"})
    _invoke(every["calibre_book"], {"book_id": 1, "library": MAIN_LIBRARY})
    _invoke(every["calibre_read"], {"book_id": 1, "library": MAIN_LIBRARY})
    _invoke(every["calibre_read"], {"book_id": 1, "library": "Logged_Library"})
    _invoke(every["calibre_read"], {"book_id": 1, "library": "Busy_Library"})
    assert len(opened) >= 6
    for database, uri, connection in opened:
        assert uri is True and database.startswith("file://"), database
        if "Logged%20Library" in database:
            assert database.endswith("?mode=ro&immutable=1"), database
        else:
            assert database.endswith("?mode=ro"), database
        assert connection.closed, database
    assert any("Logged%20Library" in d for d, _uri, _conn in opened)
    assert _snapshot(libraries) == before


def test_nothing_goes_over_the_network(sample, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the plugin opened a network socket")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    assert _invoke(sample["calibre_search"], {"query": "harbour"})["results"]
    assert _invoke(sample["calibre_book"], {"book_id": 1})["title"]
    assert _invoke(sample["calibre_read"], {"book_id": 1})["text"]


def test_read_policy_denies_a_configured_library(plugin, libraries, tmp_path):
    library = (libraries / "Sample Library").resolve()
    policy = FakePolicy(denied_reads={str(library)})
    host = _make_host(plugin, tmp_path, {"paths": [str(library)]}, policy=policy)
    with host:
        callers = _tool_callers(host)
        search = _invoke(callers["calibre_search"], {"query": "harbour"})
        read = _invoke(callers["calibre_read"], {"book_id": 1})
        detail = _invoke(callers["calibre_book"], {"book_id": 1})
    assert search["results"] == [] and search["matches"] == {}
    problem = "\n".join(search["unavailable"])
    assert "refuses to read" in problem and "Read denied" in problem
    assert "refuses to read" in read["error"] and "Read denied" in read["error"]
    assert "refuses to read" in detail["error"]


def test_read_policy_denies_a_book_file(plugin, libraries, tmp_path):
    library = libraries / "Sample Library"
    book_file = (library / MAIN_EPUB_RELATIVE).resolve()
    policy = FakePolicy(denied_reads={str(book_file)})
    host = _make_host(plugin, tmp_path, {"paths": [str(library)]}, policy=policy)
    with host:
        callers = _tool_callers(host)
        read = _invoke(callers["calibre_read"], {"book_id": 1})
        detail = _invoke(callers["calibre_book"], {"book_id": 1})
    assert "refuses to read" in read["error"] and "Read denied" in read["error"]
    epub = detail["files"][0]
    assert epub["format"] == "EPUB" and "Read denied" in epub["problem"] and "file" not in epub
    assert detail["files"][1]["format"] == "PDF" and detail["files"][1]["present"] is True


def test_read_policy_failure_fails_closed(plugin, libraries, tmp_path, monkeypatch):
    policy = FakePolicy()

    def broken(path):
        raise RuntimeError("policy unavailable")

    monkeypatch.setattr(policy, "check_read", broken)
    host = _make_host(
        plugin, tmp_path, {"paths": [str(libraries / "Sample Library")]}, policy=policy
    )
    with host:
        found = _invoke(_tool_callers(host)["calibre_search"], {"query": "harbour"})
    assert found["results"] == []
    assert "policy could not check" in "\n".join(found["unavailable"])


@pytest.mark.skipif(
    not os.environ.get("CALIBRE_LIBRARY_REAL"),
    reason="set CALIBRE_LIBRARY_REAL to calibre library folders",
)
def test_real_calibre_libraries(plugin, tmp_path):
    """Every book shows, every listed file exists, every text reads to the end."""
    paths = [Path(p) for p in os.environ["CALIBRE_LIBRARY_REAL"].split(os.pathsep) if p]
    before = {p: _snapshot(p) for p in paths}
    report = []
    for path in paths:
        host = _make_host(plugin, tmp_path, {"paths": [str(path)]})
        with host:
            tools = _tool_callers(host)
            listed = _invoke(tools["calibre_search"], {"sort": "title", "limit": 50})
            assert "unavailable" not in listed, listed
            stats = {
                "library": path.name, "books": listed["matches"],
                "files": 0, "read": 0, "chars": 0,
            }
            for summary in listed["results"]:
                detail = _invoke(tools["calibre_book"], {"book_id": summary["book_id"]})
                assert "error" not in detail, detail
                for item in detail["files"]:
                    stats["files"] += 1
                    assert item.get("present") is True, (summary, item)
                    if item["readable"]:
                        offset, chars = 0, 0
                        while offset is not None:
                            part = _invoke(tools["calibre_read"], {
                                "book_id": summary["book_id"],
                                "format": item["format"], "offset": offset,
                            })
                            assert "error" not in part, part
                            chars += len(part["text"])
                            offset = part["next_offset"]
                        assert chars == part["total_chars"] > 0
                        stats["read"] += 1
                        stats["chars"] += chars
            report.append(stats)
    print(json.dumps(report, indent=1))
    assert {p: _snapshot(p) for p in paths} == before


@pytest.mark.skipif(
    not os.environ.get("CALIBRE_REAL_EPUBS"),
    reason="set CALIBRE_REAL_EPUBS to a folder of .epub files",
)
def test_real_epub_files(plugin):
    extractor = importlib.import_module(f"{plugin.__name__}.extractor")
    report = []
    epub_dir = Path(os.environ["CALIBRE_REAL_EPUBS"])
    for epub in sorted(epub_dir.glob("*.epub")):
        text, chapters, skipped = extractor.epub_as_text(epub)
        for chapter in chapters:
            assert chapter["offset"] == 0 or \
                text[chapter["offset"] - 2:chapter["offset"]] == "\n\n", (epub.name, chapter)
            assert text[chapter["offset"]:chapter["offset"] + 1].strip(), (epub.name, chapter)
        assert text or skipped, epub.name
        report.append({
            "epub": epub.name, "chars": len(text),
            "chapters": len(chapters), "skipped": skipped,
        })
    print(json.dumps(report, indent=1, ensure_ascii=False))
    assert report
