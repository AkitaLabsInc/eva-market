"""End-to-end tests on Kindle and KOReader files written here.

The expected answers are worked out by hand:

* Kindle's My Clippings.txt: one clipping per "==========" block (title line, describing line,
  blank line, text). Kindle writes a changed or merged highlight again as a new clipping, so of the
  highlights in a book whose locations overlap and whose texts contain one another only the latest
  counts; an edited note is written again at the same location. A note belongs to the highlight
  whose location range ends at (else contains) the note's location; without locations (PDFs), to
  the highlight on the same page next to it in the file.
* KOReader: the most recently modified sidecar wins (a newer .old backup never beats its primary);
  sidecars of the same doc_path are one book. New sidecars have an "annotations" list (pos0 means
  highlight; a page bookmark's text "in <chapter>" is KOReader's own). Old sidecars have
  "bookmarks" (newest position first) and "highlight"; a bookmark's text is the user's note unless
  it is KOReader's "Page <n> <text> @ <date>"; a highlight's style comes from the matching
  "highlight" entry, and with PDFs (no "page" in the highlight) from the book's highlight_drawer.

The tools are driven through the Eva SDK's ``TestHost``/``FakeServices``: settings come from the
profile's ``services.settings`` and the read policy from ``FakePolicy``. Set
``EREADER_HIGHLIGHTS_REAL`` to files or folders (separated by the OS path separator) to also run
every tool on real ones.
"""
import hashlib
import importlib
import os
import random
import socket
import sys
from pathlib import Path

import pytest

from hermes_sdk import ToolError
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "ereader-highlights"
TOOL_NAMES = ("highlights_book", "highlights_books", "highlights_search")


@pytest.fixture(scope="module")
def kindle(plugin):
    return sys.modules[f"{plugin.__name__}.kindle"]


@pytest.fixture(scope="module")
def koreader(plugin):
    return sys.modules[f"{plugin.__name__}.koreader"]


@pytest.fixture(scope="module")
def luadata(plugin):
    return sys.modules[f"{plugin.__name__}.luadata"]


def _make_host(plugin, settings, *, policy=None):
    services = FakeServices(settings=settings, profile="default", policy=policy)
    return TestHost(plugin.plugin, services=services, plugin_id=PLUGIN_ID)


def _run_tool(plugin, settings, name, args, *, policy=None):
    host = _make_host(plugin, settings, policy=policy)
    with host:
        result = host.call_tool(name, args)
    if isinstance(result, ToolError):
        return {"error": result.message}
    return result


def make_tools(plugin, settings):
    """Map the old ``call(name, **args)`` helper onto SDK TestHost tool calls."""

    def call(name, **args):
        return _run_tool(plugin, settings, name, args)

    return call


SEP = "=========="


def clippings(*entries, newline="\n", bom=False) -> bytes:
    """entries: (title line, describing line, text)."""
    blocks = [f"{title}\n{meta}\n\n{text}\n{SEP}\n" for title, meta, text in entries]
    text = "".join(blocks).replace("\n", newline)
    return (("\ufeff" if bom else "") + text).encode("utf-8")


SALT = "The Salt Road (Harriet Vell)"
SALT_FILE = clippings(
    (SALT, "- Your Highlight on page 12 | Location 170-172 | Added on Saturday, March 4, 2023 9:05:01 PM",
     "Salt was money once."),
    (SALT, "- Your Note on page 12 | Location 172 | Added on Saturday, March 4, 2023 9:06:00 PM", "Check the date."),
    (SALT, "- Your Highlight on page 12 | Location 170-174 | Added on Saturday, March 4, 2023 9:07:00 PM",
     "Salt was money once. Roads were built for it."),
    (SALT, "- Your Bookmark on page 30 | Location 400 | Added on Sunday, March 5, 2023 12:15:00 AM", ""),
    (SALT, "- Your Note on page 12 | Location 172 | Added on Sunday, March 5, 2023 12:30:00 PM",
     "Check the date again."),
    (SALT, "- Your Highlight on page 40 | Location 600-601 | Added on Monday, March 6, 2023 8:00:00 AM",
     "<You have reached the clipping limit for this item>"),
    (SALT, "- Your Note on page 50 | Location 700 | Added on Monday, March 6, 2023 8:10:00 AM", "A note on its own."),
    ("Quiet Machines (Osric Pembury; Ada Vell)",
     "- Your Highlight on Location 10-12 | Added on Tuesday, March 7, 2023 10:00:00 AM", "Machines hum quietly."),
    newline="\r\n", bom=True,
)

WORLD_FILE = (
    clippings(
        ("Der Weg (Anna Berg)",
         "- Ihre Markierung auf Seite 5 | Position 60-62 | Hinzugefügt am Montag, 1. Januar 2024 12:30:00",
         "Der Weg ist das Ziel, schön."),
        ("道德经 (老子)", "- 您在第 3 页（位置 #40-41）的标注 | 添加于 2019年3月14日星期四 下午11:22:33", "道可道，非常道。"),
        ("Kokoro (Natsume Soseki)", "- 12ページ|位置No. 170-172のハイライト |作成日: 2020年3月4日水曜日 22:33:44",
         "Sensei walked alone."),
        ("Kokoro (Natsume Soseki)", "- 12ページ|位置No. 172のメモ |作成日: 2020年3月4日水曜日 22:34:00", "my memo"),
        ("Мастер (Михаил Булгаков)",
         "– Ваш выделенный отрывок на странице 2 | Место 92–97 | Добавлено: суббота, 26 декабря 2015 г. в 0:16:37",
         "Рукописи не горят."),
        ("Atomic (James Clear)",
         "- Your Highlight at location 174 | location 2665-2666 | Added on Monday, 23 May 2022 00:05:59",
         "Habits compound."),
        ("Paper (Ann Lee)", "- Your Highlight on page 7 | Added on Friday, 3 June 2022 10:00:00", "PDF passage."),
        ("Paper (Ann Lee)", "- Your Note on page 7 | Added on Friday, 3 June 2022 10:00:10", "PDF note."),
        ("Paper (Ann Lee)", "- Your Note on page 9 | Added on Friday, 3 June 2022 10:05:00", "Lonely note."),
    )
    + f"######Knotes######\nStray (Some One)\n- Your Highlight on Location 5-6 | Added on Friday, 3 June 2022 11:00:00\n\nAfter a stray line.\n{SEP}\n".encode()
    + f"just some text\nwith no describing line\n{SEP}\n".encode()
)


def lua_string(s: str) -> str:
    """A string the way KOReader's dump.lua writes it (Lua's %q)."""
    out = ['"']
    for ch in s:
        if ch == "\n":
            out.append("\\\n")
        elif ch in '"\\':
            out.append("\\" + ch)
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\0":
            out.append("\\0")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def lua(value, indent=0) -> str:
    """dump.lua's layout: keys sorted, one per line, [key] = value,"""
    if isinstance(value, dict):
        if not value:
            return "{}"
        pad = "    " * (indent + 1)
        keys = sorted(value, key=lambda k: (isinstance(k, str), k))
        body = "".join(f"\n{pad}[{lua(k)}] = {lua(value[k], indent + 1)}," for k in keys)
        return "{" + body + "\n" + "    " * indent + "}"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return lua_string(value)
    return repr(value)


def sidecar(path: Path, table: dict, mtime: float | None = None, comment="-- we can read Lua syntax here!"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{comment}\nreturn {lua(table)}\n", encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))


T0 = 1_700_000_000

BOOK_ONE = {
    "annotations": {
        1: {"chapter": "Salt", "color": "yellow", "datetime": "2024-02-01 09:00:00", "drawer": "lighten",
            "page": "/body/DocFragment[2]/body/p[1]/text().0", "pageno": 3,
            "pos0": "/body/DocFragment[2]/body/p[1]/text().0", "pos1": "/body/DocFragment[2]/body/p[1]/text().20",
            "text": "Salt crossed deserts"},
        2: {"chapter": "Salt", "datetime": "2024-02-01 09:05:00", "page": "/body/DocFragment[2]/body/p[4]/text().0",
            "pageno": 4, "text": "in Salt"},
        3: {"chapter": 'Roads "old" and new', "color": "blue", "datetime": "2024-02-02 10:00:00",
            "datetime_updated": "2024-03-01 08:00:00", "drawer": "underscore",
            "note": "Compare with chapter 1.\nSecond line.", "page": "/body/DocFragment[5]/body/p[2]/text().4",
            "pageno": 9, "pageref": "ix", "pos0": "/body/DocFragment[5]/body/p[2]/text().4",
            "pos1": "/body/DocFragment[5]/body/p[2]/text().30", "text": "Roads were built for salt"},
    },
    "doc_pages": 220,
    "doc_path": "/mnt/onboard/Books/Book One.epub",
    "doc_props": {"authors": "Harriet Vell\nOsric Pembury", "language": "en", "series": "Trade", "series_index": 2,
                  "title": "The Salt Road (epub)"},
    "percent_finished": 0.425,
    "summary": {"modified": "2024-03-02", "note": "Dense but good.", "rating": 4, "status": "complete"},
}

OLD_PDF = {
    "bookmarks": {
        1: {"datetime": "2019-05-02 10:00:00", "highlighted": True, "notes": "Second passage", "page": 12,
            "pos0": {"page": 12, "x": 10, "y": 20}, "pos1": {"page": 12, "x": 90, "y": 40}, "text": "My own thought"},
        2: {"datetime": "2019-05-01 10:00:00", "highlighted": True, "notes": "First passage", "page": 5,
            "pos0": {"page": 5, "x": 1, "y": 2}, "pos1": {"page": 5, "x": 3, "y": 4},
            "text": "Page 5 First passage @ 2019-05-01 10:00:00"},
        3: {"datetime": "2019-04-30 08:00:00", "notes": "Page 2", "page": 2,
            "text": "Page 2 Page 2 @ 2019-04-30 08:00:00"},
    },
    "highlight": {
        5: {1: {"datetime": "2019-05-01 10:00:00", "drawer": "strikeout", "pos0": {"page": 5, "x": 1, "y": 2},
                "pos1": {"page": 5, "x": 3, "y": 4}, "text": "First passage"}},
        12: {1: {"datetime": "2019-05-02 10:00:00", "drawer": "underscore", "pos0": {"page": 12, "x": 10, "y": 20},
                 "pos1": {"page": 12, "x": 90, "y": 40}, "text": "Second passage"}},
    },
    "highlight_drawer": "invert",
    "highlights_imported": True,
    "doc_path": "/sdcard/Old.pdf",
    "stats": {"authors": "Ann Lee", "pages": 40, "title": "Old Paper"},
}

EARLY_EPUB = {
    "bookmarks": {
        1: {"chapter": "One", "datetime": "2013-01-02 10:00:00", "highlighted": True, "notes": "matched passage",
            "page": "/body/p[2].0", "pos0": "/body/p[2].0", "pos1": "/body/p[2].10", "text": "real note"},
    },
    "highlight": {
        3: {1: {"chapter": "One", "datetime": "2013-01-02 10:00:00", "drawer": "underscore", "pos0": "/body/p[2].0",
                "pos1": "/body/p[2].10", "text": "matched passage"},
            2: {"chapter": "Two", "datetime": "2013-01-01 09:00:00", "drawer": "lighten", "pos0": "/body/p[1].0",
                "pos1": "/body/p[1].5", "text": "early"}},
    },
    "doc_path": "/sdcard/Early.epub",
}


@pytest.fixture
def library_dir(tmp_path):
    root = tmp_path / "reader"
    (root / "documents").mkdir(parents=True)
    (root / "documents" / "My Clippings.txt").write_bytes(SALT_FILE)
    (root / "other" / "deep").mkdir(parents=True)
    (root / "other" / "deep" / "My Clippings.txt").write_bytes(WORLD_FILE)
    books = root / "Books"
    sidecar(books / "Book One.sdr" / "metadata.epub.lua", BOOK_ONE, T0 + 100)
    # A newer backup never wins over its primary.
    sidecar(books / "Book One.sdr" / "metadata.epub.lua.old", {**BOOK_ONE, "doc_props": {"title": "BACKUP"}}, T0 + 500)
    sidecar(books / "Book One.sdr" / "custom_metadata.lua",
            {"custom_props": {"title": "The Salt Road"}, "doc_props": {"title": "The Salt Road (epub)"}})
    # The same book in KOReader's docsettings folder, older: not a second book.
    sidecar(root / "koreader" / "docsettings" / "mnt" / "onboard" / "Books" / "Book One.sdr" / "metadata.epub.lua",
            {**BOOK_ONE, "annotations": {}}, T0)
    sidecar(books / "Old.sdr" / "metadata.pdf.lua", OLD_PDF)
    sidecar(books / "Early.sdr" / "metadata.epub.lua", EARLY_EPUB)
    (books / ".hidden").mkdir()
    sidecar(books / ".hidden" / "Hidden.sdr" / "metadata.epub.lua", {**BOOK_ONE, "doc_path": "/hidden.epub"})
    (books / "Broken.sdr").mkdir()
    (books / "Broken.sdr" / "metadata.epub.lua").write_text('return {\n ["doc_props"] = {["title"] = "x\n"}}\n')
    (books / "Empty.sdr").mkdir()
    (books / "Empty.sdr" / "metadata.epub.lua").write_text("")
    return root


@pytest.fixture
def tools(plugin, library_dir):
    return make_tools(plugin, {"sources": [str(library_dir)]})


def by_title(payload, title):
    return next(b for b in payload["books"] if b["title"] == title)


# --- Registration -------------------------------------------------------------------------------

def test_registers_exactly_the_declared_tools(plugin):
    manifest = (ROOT / "plugin.yaml").read_text()
    declared = [line.strip()[2:] for line in
                manifest.split("provides_tools:")[1].split("provides_hooks:")[0].splitlines()
                if line.strip().startswith("- ")]
    tools = {tool.name: tool for tool in plugin.plugin.tools}
    assert sorted(tools) == sorted(declared) == ["highlights_book", "highlights_books", "highlights_search"]
    assert plugin.plugin.declarations()["provides_tools"] == sorted(tools)
    for tool in tools.values():
        assert tool.toolset == "ereader_highlights"
        assert " ".join(tool.schema["description"].split()) == " ".join(tool.description.split())
    host = _make_host(plugin, {})
    with host:
        assert all(host.is_tool_available(name) is False for name in TOOL_NAMES)
    assert "no sources are configured" in make_tools(plugin, {})("highlights_books")["error"]


def test_tool_schemas_expose_the_old_arguments(plugin):
    tools = {tool.name: tool for tool in plugin.plugin.tools}
    books = tools["highlights_books"].schema["parameters"]
    assert set(books["properties"]) == {"query", "source", "status", "limit", "offset"}
    assert books.get("required", []) == []
    search = tools["highlights_search"].schema["parameters"]
    assert set(search["properties"]) == {
        "query", "book", "author", "kind", "color", "since", "until", "limit", "offset",
    }
    assert search.get("required", []) == []
    book = tools["highlights_book"].schema["parameters"]
    assert set(book["properties"]) == {"book", "kind", "limit", "offset"}
    assert book["required"] == ["book"]
    assert "List the books the user has highlighted" in tools["highlights_books"].description
    assert "Search the user's e-reader highlights" in tools["highlights_search"].description
    assert "One book's highlights, notes and bookmarks in reading order" in tools["highlights_book"].description


def test_missing_and_mistyped_arguments_are_refused_by_schema(plugin, library_dir):
    host = _make_host(plugin, {"sources": [str(library_dir)]})
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("highlights_book", {})
        with pytest.raises(ArgumentError):
            host.call_tool("highlights_books", {"limit": "many"})
        with pytest.raises(ArgumentError):
            host.call_tool("highlights_search", {"query": 5})


def test_unknown_extra_keys_are_ignored(plugin, library_dir):
    host = _make_host(plugin, {"sources": [str(library_dir)]})
    with host:
        out = host.call_tool("highlights_books", {"limit": 2, "bogus": "ignored"})
    assert isinstance(out, dict) and len(out["books"]) == 2


def test_offered_once_a_source_is_configured(plugin, tmp_path):
    def availability(settings):
        host = _make_host(plugin, settings)
        with host:
            return {name: host.is_tool_available(name) for name in TOOL_NAMES}

    assert all(availability({"sources": [str(tmp_path)]}).values())
    assert not any(availability({"sources": 5}).values())
    assert "sources must be a list" in make_tools(plugin, {"sources": 5})("highlights_books")["error"]


# --- Kindle -------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("Added on Saturday, March 4, 2023 9:05:01 PM", "2023-03-04 21:05:01"),
    ("Added on Saturday, March 4, 2023 12:05:01 AM", "2023-03-04 00:05:01"),
    ("Added on Saturday, March 4, 2023 12:05:01 PM", "2023-03-04 12:05:01"),
    ("Added on Saturday, 3 June 2017 10:20:49", "2017-06-03 10:20:49"),
    ("Added on Saturday, Sept 02, 2020 4:27:48 PM", "2020-09-02 16:27:48"),
    # "am" is German for "on", not a time of day.
    ("Hinzugefügt am Montag, 1. Januar 2024 12:30:00", "2024-01-01 12:30:00"),
    ("Hinzugefügt am Freitag, 3. März 2023 07:00:00", "2023-03-03 07:00:00"),
    ("添加于 2019年3月14日星期四 下午11:22:33", "2019-03-14 23:22:33"),
    ("添加于 2022年9月4日星期日 上午12:32:42", "2022-09-04 00:32:42"),
    ("添加于 2005年5月5日星期四 下午17:55:55", "2005-05-05 17:55:55"),
    ("作成日: 2024年1月9日火曜日 23:25:35", "2024-01-09 23:25:35"),
    ("Добавлено: суббота, 26 декабря 2015 г. в 0:16:37", "2015-12-26 00:16:37"),
    ("Adicionado: quarta-feira, 27 de abril de 2016 21:21:27", "2016-04-27 21:21:27"),
    ("Añadido el sábado, 26 de diciembre de 2015 11:05:59", "2015-12-26 11:05:59"),
    ("Aggiunto in data sabato 26 dicembre 2015 11:27:29", "2015-12-26 11:27:29"),
    ("Ajouté le mardi 4 mars 2014 09:12:45", "2014-03-04 09:12:45"),
    ("Toegevoegd op zaterdag 4 maart 2023 21:05:01", "2023-03-04 21:05:01"),
    ("Added on nonsense", None),
    ("Added on Saturday, March 41, 2023 9:05:01 PM", None),
    ("Added on 2023", None),
    ("Added on Monday, 1 May 2023 10:00:00 " + "9" * 5000, "2023-05-01 10:00:00"),
])
def test_kindle_dates(kindle, text, expected):
    assert kindle.parse_date(text) == expected


def test_kindle_changed_highlights_and_notes(kindle):
    clips, warnings = kindle.parse(SALT_FILE)
    assert warnings == [] and len(clips) == 8
    [salt, machines] = kindle.books(clips)
    assert (salt.title, salt.authors, salt.replaced) == ("The Salt Road", ["Harriet Vell"], 2)
    assert (machines.title, machines.authors) == ("Quiet Machines", ["Osric Pembury", "Ada Vell"])
    got = [(c.kind, c.location, c.page, c.text, c.note, c.notice, c.created) for c in salt.annotations]
    assert got == [
        # The first highlight grew; the note at 172 was edited: the latest of each.
        ("highlight", (170, 174), "12", "Salt was money once. Roads were built for it.", "Check the date again.",
         None, "2023-03-04 21:07:00"),
        ("bookmark", (400, 400), "30", None, None, None, "2023-03-05 00:15:00"),
        ("highlight", (600, 601), "40", None, None, "You have reached the clipping limit for this item",
         "2023-03-06 08:00:00"),
        ("note", (700, 700), "50", "A note on its own.", None, None, "2023-03-06 08:10:00"),
    ]


def test_kindle_languages_and_layouts(kindle):
    clips, warnings = kindle.parse(WORLD_FILE)
    assert warnings == ["clipping 11: not in the Kindle layout; skipped"]
    books = {b.title: b for b in kindle.books(clips)}
    assert sorted(books) == sorted(["Der Weg", "道德经", "Kokoro", "Мастер", "Atomic", "Paper", "Stray"])

    def one(title):
        [a] = books[title].annotations
        return a.kind, a.page, a.location, a.created

    assert one("Der Weg") == ("highlight", "5", (60, 62), "2024-01-01 12:30:00")
    assert one("道德经") == ("highlight", "3", (40, 41), "2019-03-14 23:22:33")
    assert one("Мастер") == ("highlight", "2", (92, 97), "2015-12-26 00:16:37")
    # Some firmware calls the page a location: the last location is the location.
    assert one("Atomic") == ("highlight", "174", (2665, 2666), "2022-05-23 00:05:59")
    assert one("Stray") == ("highlight", None, (5, 6), "2022-06-03 11:00:00")
    [kokoro] = books["Kokoro"].annotations
    assert (kokoro.kind, kokoro.page, kokoro.location, kokoro.text, kokoro.note) == \
        ("highlight", "12", (170, 172), "Sensei walked alone.", "my memo")
    paper = [(a.kind, a.page, a.text, a.note) for a in books["Paper"].annotations]
    assert paper == [("highlight", "7", "PDF passage.", "PDF note."), ("note", "9", "Lonely note.", None)]


def test_kindle_overlap_needs_contained_text(kindle):
    a = ("Book (A)", "- Your Highlight on Location 10-20 | Added on Monday, 1 May 2023 10:00:00", "one two three")
    b = ("Book (A)", "- Your Highlight on Location 15-25 | Added on Monday, 1 May 2023 10:01:00", "four five")
    c = ("Book (A)", "- Your Highlight on Location 30-31 | Added on Monday, 1 May 2023 10:02:00", "one two three")
    d = ("Book (A)", "- Your Highlight on Location 30-30 | Added on Monday, 1 May 2023 10:03:00", "one  two")
    [book] = kindle.books(kindle.parse(clippings(a, b, c, d))[0])
    # b overlaps a but neither text holds the other; c has a's text but elsewhere; d shrank c.
    assert [(x.location, x.text) for x in book.annotations] == [
        ((10, 20), "one two three"), ((15, 25), "four five"), ((30, 30), "one  two")]
    assert book.replaced == 1


def test_kindle_titles(kindle):
    assert kindle.split_title("Title (Author)") == ("Title", ["Author"])
    assert kindle.split_title("A (Note) on B (Smith, Jo; Lee, Ann)") == ("A (Note) on B", ["Smith, Jo", "Lee, Ann"])
    assert kindle.split_title("No author here") == ("No author here", [])
    assert kindle.split_title("(Only Parens)") == ("(Only Parens)", [])


# --- Lua data and KOReader ----------------------------------------------------------------------

def test_lua_data(luadata):
    assert luadata.loads(b'-- c\nreturn { [1] = "a", [2] = "b\\\nc", ["k"] = { x = -1.5, y = true }, }') == \
        {1: "a", 2: "b\nc", "k": {"x": -1.5, "y": True}}
    assert luadata.loads(b"return {'p', nil, 'q', z = nil}") == {1: "p", 3: "q"}
    assert luadata.loads(b'return "\\65\\0667\\x41\\u{20AC}\\z   x"') == "AB7A€x"
    assert luadata.loads(b"return [==[\nline]]x]==]") == "line]]x"
    # A backslash before a line break is one line break, whatever the line ends.
    assert luadata.loads(b'return "a\\\r\nb\\\n\rc\\\rd"') == "a\nb\nc\nd"
    assert luadata.loads(b"#!shebang\nreturn 0x10;") == 16
    assert luadata.loads("return 'é'".encode()) == "é"
    assert luadata.loads(b"return '\xff'") == "�"
    for bad in (b"return f()", b"return a.b", b"return 'x", b"return {", b"return 1 2", b"x = 1",
                b"return '\\q'", b"return '\\256'", b"return {[nil] = 1}", b"return 'a\nb'", b"return " + b"{" * 200,
                b"return 0x1p" + b"9" * 5000, b'return "\\\xb2"', b"return \xb2", b"return 3\xe9"):
        with pytest.raises(luadata.LuaDataError):
            luadata.loads(bad)
    assert luadata.loads(b"return 0x1." + b"f" * 5000) == 2.0
    assert luadata.array({1: "a", 2: "b", 4: "d", "x": 1}) == ["a", "b"]


def test_lua_round_trip_through_lua():
    """Lua itself writes random tables the way dump.lua does and reads them back; ours must agree.
    Everything is generated here (lupa runs only this test's own code)."""
    lupa = pytest.importorskip("lupa")
    sys.path.insert(0, str(ROOT))
    try:
        import luadata as standalone
    finally:
        sys.path.remove(str(ROOT))
    L = lupa.lua51.LuaRuntime(encoding=None, register_eval=False)
    L.execute(b"""
    local function less(a, b)
      local ta, tb = type(a), type(b)
      if ta ~= tb then return ta < tb end
      if ta == "boolean" then return (not a) and b end
      return a < b
    end
    local function ser(v, out, indent)
      if type(v) == "table" then
        local keys = {}
        for k in pairs(v) do keys[#keys + 1] = k end
        table.sort(keys, less)
        out[#out + 1] = "{"
        for _, k in ipairs(keys) do
          out[#out + 1] = "\\n" .. string.rep("    ", indent + 1) .. "["
          ser(k, out, indent + 1); out[#out + 1] = "] = "; ser(v[k], out, indent + 1); out[#out + 1] = ","
        end
        if #keys > 0 then out[#out + 1] = "\\n" .. string.rep("    ", indent) end
        out[#out + 1] = "}"
      elseif type(v) == "string" then out[#out + 1] = string.format("%q", v)
      else out[#out + 1] = tostring(v) end
    end
    function dump(v) local out = {"-- x\\nreturn "}; ser(v, out, 0); return table.concat(out) end
    function reread(src) local f = assert(loadstring(src)); setfenv(f, {}); return f() end
    """)
    g = L.globals()
    rng = random.Random(11)
    alphabet = [chr(c) for c in range(256)]

    def rstring():
        return "".join(rng.choice(alphabet) for _ in range(rng.choice([0, 1, 5, 20])))

    def rvalue(depth):
        k = rng.random()
        if depth < 4 and k < 0.25:
            t = L.table()
            for _ in range(rng.randint(0, 6)):
                key = rng.choice([float(rng.randint(1, 9)), rstring().encode("latin-1") or b"k", rng.uniform(-9, 9)])
                t[key] = rvalue(depth + 1)
            return t
        if k < 0.6:
            return rstring().encode("latin-1")
        if k < 0.9:
            return rng.choice([0.0, -1.0, 2.0 ** 40, 0.5, 1e300, rng.uniform(-1e6, 1e6), 1 / 3])
        return rng.choice([True, False])

    def py(v):
        if lupa.lua51.lua_type(v) == "table":
            return {py(k): py(x) for k, x in v.items()}
        if isinstance(v, bytes):
            return v.decode("latin-1")
        if isinstance(v, float) and v.is_integer() and abs(v) < 2 ** 53:
            return int(v)
        return v

    for _ in range(500):
        src = g.dump(rvalue(0))
        assert standalone.loads(src, raw=True) == py(g.reread(src))


def test_damaged_files_never_crash(kindle, luadata):
    """Random damage to a sidecar gives a value or LuaDataError; to a clippings file, clippings."""
    rng = random.Random(5)
    lua_text = f"return {lua(BOOK_ONE)}\n".encode()
    for _ in range(3000):
        data = bytearray(lua_text)
        for _ in range(rng.randint(1, 4)):
            k = rng.randrange(len(data))
            action = rng.random()
            if action < 0.4:
                data[k] = rng.randrange(256)
            elif action < 0.7:
                del data[k:k + rng.randint(1, 30)]
            else:
                data[k:k] = bytes(rng.choice(b'{}[]"\\=,.-0x9e\n') for _ in range(rng.randint(1, 5)))
        try:
            luadata.loads(bytes(data))
        except luadata.LuaDataError:
            pass
    for _ in range(500):
        data = bytearray(WORLD_FILE + SALT_FILE)
        for _ in range(rng.randint(1, 6)):
            k = rng.randrange(len(data))
            data[k:k + rng.randint(0, 40)] = bytes(rng.randrange(256) for _ in range(rng.randint(0, 8)))
        clips, _ = kindle.parse(bytes(data))
        kindle.books(clips)


def test_koreader_auto_text(koreader):
    auto = koreader._is_auto_text
    assert auto({"notes": "abc", "datetime": "2024-01-01 10:00:00", "text": "Page 12 abc @ 2024-01-01 10:00:00"})
    assert auto({"notes": "abc", "datetime": "2024-01-01 10:00:00", "text": "Seite 12 abc @ 2024-01-01 10:00:00"})
    assert auto({"notes": "abc", "datetime": "d", "text": ""}) and auto({"notes": "abc", "text": "abc"})
    assert not auto({"notes": "abc", "datetime": "2024-01-01 10:00:00", "text": "I disagree"})
    assert not auto({"notes": "abc", "datetime": "2024-01-01 10:00:00",
                     "text": "Page 12 abc @ 2024-01-01 10:00:00\nand my thought"})


def test_koreader_backup_rules(koreader, tmp_path):
    primary, backup = tmp_path / "metadata.epub.lua", tmp_path / "metadata.epub.lua.old"
    sidecar(primary, {"doc_props": {"title": "primary"}}, T0)
    sidecar(backup, {"doc_props": {"title": "backup"}}, T0 + 10)
    for order in ([str(primary), str(backup)], [str(backup), str(primary)]):
        assert koreader.pick(order)[1]["doc_props"]["title"] == "primary"
    # A broken or empty primary: KOReader reads the backup.
    primary.write_text("return {")
    os.utime(primary, (T0 + 20, T0 + 20))
    problems = []
    assert koreader.pick([str(primary), str(backup)], problems)[1]["doc_props"]["title"] == "backup"
    assert problems == []
    primary.write_text("return {}")
    assert koreader.pick([str(primary), str(backup)])[1]["doc_props"]["title"] == "backup"
    backup.write_text("")
    problems = []
    assert koreader.pick([str(primary), str(backup)], problems) == (None, None)
    assert problems == []  # empty files are not errors


# --- The tools ----------------------------------------------------------------------------------

def test_books(tools, library_dir):
    out = tools("highlights_books", limit=200)
    # 9 Kindle books (2 + 7 in two clippings files) and 3 KOReader books: Book One once (its
    # docsettings copy is older), no hidden folder, and the broken and empty sidecars skipped.
    assert out["total"] == 12 and "next_offset" not in out
    titles = [b["title"] for b in out["books"]]
    # Newest first by the latest added or updated entry.
    assert titles == ["The Salt Road", "Der Weg", "Quiet Machines", "The Salt Road", "Stray", "Paper", "Atomic",
                      "Kokoro", "Old Paper", "道德经", "Мастер", "Early"]
    assert [b["source"] for b in out["books"]][:4] == ["koreader", "kindle", "kindle", "kindle"]
    kobo = next(b for b in out["books"] if b["source"] == "koreader" and b["title"] == "The Salt Road")
    assert kobo == {"id": kobo["id"], "title": "The Salt Road", "authors": ["Harriet Vell", "Osric Pembury"],
                    "source": "koreader", "highlights": 2, "notes": 1, "bookmarks": 1,
                    "last_added": "2024-03-01 08:00:00", "status": "complete", "rating": 4, "progress": 42.5,
                    "series": "Trade", "series_index": 2}
    kin = next(b for b in out["books"] if b["source"] == "kindle" and b["title"] == "The Salt Road")
    assert (kin["highlights"], kin["notes"], kin["bookmarks"], kin["last_added"]) == (2, 2, 1, "2023-03-06 08:10:00")
    assert [w.split(": ", 1)[1] for w in out["warnings"]] == [
        "clipping 11: not in the Kindle layout; skipped",
        "not readable (line 2: unfinished string); skipped"]
    assert out["warnings"][1].startswith(str(library_dir / "Books" / "Broken.sdr"))

    assert [b["title"] for b in tools("highlights_books", source="koreader", status="complete")["books"]] == \
        ["The Salt Road"]
    assert [b["title"] for b in tools("highlights_books", query="ann")["books"]] == ["Der Weg", "Paper", "Old Paper"]
    page = tools("highlights_books", limit=5, offset=5)
    assert (page["offset"], page["next_offset"], [b["title"] for b in page["books"]]) == (5, 10, titles[5:10])


def test_koreader_books_through_the_tools(tools):
    salt = tools("highlights_book", book=tools("highlights_books", source="koreader", query="salt")["books"][0]["id"])
    assert salt["file"].endswith("Book One.sdr/metadata.epub.lua".replace("/", os.sep))
    assert (salt["doc_path"], salt["pages"], salt["review"], salt["status_date"], salt["language"]) == \
        ("/mnt/onboard/Books/Book One.epub", 220, "Dense but good.", "2024-03-02", "en")
    assert salt["items"] == [
        {"kind": "highlight", "text": "Salt crossed deserts", "chapter": "Salt", "page": "3",
         "created": "2024-02-01 09:00:00", "style": "highlight", "color": "yellow"},
        {"kind": "bookmark", "chapter": "Salt", "page": "4", "created": "2024-02-01 09:05:00"},
        {"kind": "highlight", "text": "Roads were built for salt", "note": "Compare with chapter 1.\nSecond line.",
         "chapter": 'Roads "old" and new', "page": "ix", "created": "2024-02-02 10:00:00",
         "updated": "2024-03-01 08:00:00", "style": "underline", "color": "blue"},
    ]
    old = tools("highlights_book", book="old paper")
    assert (old["title"], old["authors"], old["status"]) == ("Old Paper", ["Ann Lee"], "reading")
    # A PDF's stored highlights have no page, so (as in KOReader) the book's default style applies.
    assert old["items"] == [
        {"kind": "bookmark", "page": "2", "created": "2019-04-30 08:00:00"},
        {"kind": "highlight", "text": "First passage", "page": "5", "created": "2019-05-01 10:00:00",
         "style": "inverted"},
        {"kind": "highlight", "text": "Second passage", "note": "My own thought", "page": "12",
         "created": "2019-05-02 10:00:00", "style": "inverted"},
    ]
    early = tools("highlights_book", book="Early")
    # The highlight that has no bookmark is added (no highlights_imported); the matched one is not doubled.
    assert early["items"] == [
        {"kind": "highlight", "text": "early", "chapter": "Two", "page": "3", "created": "2013-01-01 09:00:00",
         "style": "highlight"},
        {"kind": "highlight", "text": "matched passage", "note": "real note", "chapter": "One", "page": "3",
         "created": "2013-01-02 10:00:00", "style": "underline"},
    ]


def test_kindle_book_through_the_tools(tools):
    out = tools("highlights_book", book="the salt road")
    assert "2 books match 'the salt road'" in out["error"]
    kid = next(b["id"] for b in tools("highlights_books", source="kindle", query="salt")["books"])
    salt = tools("highlights_book", book=kid)
    assert (salt["replaced"], salt["total"]) == (2, 4)
    assert salt["items"][0] == {"kind": "highlight", "text": "Salt was money once. Roads were built for it.",
                                "note": "Check the date again.", "page": "12", "location": "170-174",
                                "created": "2023-03-04 21:07:00"}
    assert salt["items"][2] == {"kind": "highlight", "notice": "You have reached the clipping limit for this item",
                                "page": "40", "location": "600-601", "created": "2023-03-06 08:00:00"}
    assert [i["kind"] for i in tools("highlights_book", book=kid, kind="note")["items"]] == ["highlight", "note"]
    assert tools("highlights_book", book="Мастер")["items"][0]["text"] == "Рукописи не горят."
    assert "no book with the id or title" in tools("highlights_book", book="Nope")["error"]
    # A whole title wins over titles that only contain it ("Old Paper").
    assert tools("highlights_book", book="paper")["authors"] == ["Ann Lee"]
    assert tools("highlights_book", book="paper")["source"] == "kindle"
    assert tools("highlights_book", book="  ")["error"] == "book must be a non-empty string"


def test_search(tools):
    def hits(**args):
        return [(r["book"], r.get("text") or r.get("note")) for r in tools("highlights_search", **args)["results"]]

    assert hits(query="SALT") == [
        ("The Salt Road", "Roads were built for salt"),
        ("The Salt Road", None),  # a bookmark in the chapter "Salt"
        ("The Salt Road", "Salt crossed deserts"),
        ("The Salt Road", "Salt was money once. Roads were built for it."),
    ]
    assert hits(query="chapter 1") == [("The Salt Road", "Roads were built for salt")]
    assert hits(query="rukopisi") == []
    assert hits(query="горят") == [("Мастер", "Рукописи не горят.")]
    assert hits(query="道") == [("道德经", "道可道，非常道。")]
    assert hits(query="ziel weg") == [("Der Weg", "Der Weg ist das Ziel, schön.")]
    assert hits(query="SCHON") == hits(query="schön") == [("Der Weg", "Der Weg ist das Ziel, schön.")]
    assert hits(color="Blue") == [("The Salt Road", "Roads were built for salt")]
    assert hits(kind="bookmark", author="vell") == [("The Salt Road", None), ("The Salt Road", None)]
    assert hits(since="2022-06-03", until="2022-06-03", kind="note") == [
        ("Paper", "Lonely note."), ("Paper", "PDF passage.")]
    assert hits(since="2024-01-01 12:30", until="2024-01-01 12:30") == [("Der Weg", "Der Weg ist das Ziel, schön.")]
    assert hits(book="Kokoro") == [("Kokoro", "Sensei walked alone.")]
    out = tools("highlights_search", limit=2)
    assert (out["total"], out["next_offset"], len(out["results"])) == (21, 2, 2)
    assert tools("highlights_search", since="March 2024")["error"].startswith("since must be a date")
    assert tools("highlights_search", kind="quote")["error"] == "kind must be one of highlight, note, bookmark"
    assert tools("highlights_search", limit=0)["error"] == "limit must be an integer from 1 to 200"
    assert tools("highlights_search", query="  ")["error"] == "query must be a non-empty string"


def test_long_text_is_cut(plugin, tmp_path):
    long = "word " * 2000
    (tmp_path / "My Clippings.txt").write_bytes(clippings(
        ("Long (A)", "- Your Highlight on Location 1-90 | Added on Monday, 1 May 2023 10:00:00", long.strip())))
    [item] = make_tools(plugin, {"sources": [str(tmp_path)]})("highlights_search")["results"]
    assert len(item["text"]) == 4000 and item["text_truncated"] == len(long.strip())


def test_single_files_and_missing_paths(plugin, library_dir, tmp_path):
    call = make_tools(plugin, {"sources": [
        str(library_dir / "documents" / "My Clippings.txt"),
        str(library_dir / "Books" / "Book One.sdr" / "metadata.epub.lua.old"),
        str(tmp_path / "nowhere")]})
    out = call("highlights_books")
    assert sorted((b["title"], b["source"]) for b in out["books"]) == [
        ("Quiet Machines", "kindle"), ("The Salt Road", "kindle"), ("The Salt Road", "koreader")]
    assert out["warnings"] == [f"{tmp_path / 'nowhere'}: not found"]
    empty = tmp_path / "empty"
    empty.mkdir()
    assert "no My Clippings.txt and no KOReader sidecars" in \
        make_tools(plugin, {"sources": [str(empty)]})("highlights_books")["warnings"][0]


def _snapshot(root: Path) -> dict:
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            st = p.stat()
            out[str(p)] = (st.st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None)
    return out


def test_no_writes_no_network(tools, library_dir, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network used")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    before = _snapshot(library_dir)
    for _ in range(2):
        assert "books" in tools("highlights_books")
        assert tools("highlights_search", query="salt")["total"] == 4
        assert "items" in tools("highlights_book", book="Kokoro")
    assert _snapshot(library_dir) == before


def test_hostile_files_stay_bounded(plugin, tmp_path):
    import time

    (tmp_path / "My Clippings.txt").write_bytes(
        b"T (A)\n- Your Highlight on Location 1-2 | Added on " + b"9" * 400_000 + b"\n\n" + b"x" * 1_000_000 + b"\n")
    sdr = tmp_path / "Deep.sdr"
    sdr.mkdir()
    (sdr / "metadata.epub.lua").write_bytes(b"return " + b"{" * 100_000)
    (tmp_path / "Wide.sdr").mkdir()
    (tmp_path / "Wide.sdr" / "metadata.epub.lua").write_bytes(
        b"return {" + b'"' + b"a" * 2_000_000 + b'",' * 1 + b"[[" + b"]" * 500_000 + b"}")
    started = time.monotonic()
    out = make_tools(plugin, {"sources": [str(tmp_path)]})("highlights_books")
    assert time.monotonic() - started < 5
    assert out["books"] == []
    assert sum("not readable" in w for w in out["warnings"]) == 2
    assert sum("longer than 1000 characters" in w for w in out["warnings"]) == 1


@pytest.mark.skipif(not os.environ.get("EREADER_HIGHLIGHTS_REAL"), reason="EREADER_HIGHLIGHTS_REAL not set")
def test_real_sources(plugin):
    sources = os.environ["EREADER_HIGHLIGHTS_REAL"].split(os.pathsep)
    call = make_tools(plugin, {"sources": sources})
    books = call("highlights_books", limit=200)
    assert "error" not in books and books["total"] > 0
    first = books["books"][0]
    detail = call("highlights_book", book=first["id"])
    assert detail["title"] == first["title"]
    assert "results" in call("highlights_search", query="the")


def test_comparisons_are_bounded(plugin, kindle, tmp_path, monkeypatch):
    """Each highlight is compared only with those near it; past the budget the rest are listed as they are."""
    rows = [("Big (A)", f"- Your Highlight on Location {i * 10 + 1}-{i * 10 + 5} | Added on Monday, 1 May 2023 10:00:00",
             f"sentence {i}") for i in range(3000)]
    rows.append(("Big (A)", "- Your Highlight on Location 11-15 | Added on Monday, 1 May 2023 11:00:00", "sentence 1 grown"))
    rows.append(("Big (A)", "- Your Note on Location 15 | Added on Monday, 1 May 2023 11:01:00", "on the grown one"))
    [big] = kindle.books(kindle.parse(clippings(*rows))[0])
    assert (len(big.annotations), big.replaced, big.unresolved) == (3000, 1, False)
    assert (big.annotations[1].text, big.annotations[1].note) == ("sentence 1 grown", "on the grown one")
    wide = [("Wide (A)", "- Your Highlight on Location 1-90000 | Added on Monday, 1 May 2023 10:00:00", f"part {i}")
            for i in range(10)] + [("Wide (A)", "- Your Highlight on Location 1-90000 | Added on Monday, 1 May 2023 10:00:00", "part 3")]
    monkeypatch.setattr(kindle, "MAX_COMPARISONS", 20)
    [book] = kindle.books(kindle.parse(clippings(*wide))[0])
    assert book.unresolved and len(book.annotations) == 11
    (tmp_path / "My Clippings.txt").write_bytes(clippings(*wide))
    out = make_tools(plugin, {"sources": [str(tmp_path)]})("highlights_books")
    assert out["books"][0]["highlights"] == 11
    assert out["warnings"] == [f"{tmp_path / 'My Clippings.txt'}: Wide: too many overlapping highlights to tell "
                               "which ones Kindle replaced; the rest are all listed"]


# --- SDK contracts ------------------------------------------------------------------------------

def test_expected_failures_are_tool_errors(plugin, library_dir):
    host = _make_host(plugin, {"sources": [str(library_dir)]})
    with host:
        no_source = _make_host(plugin, {})
        assert isinstance(host.call_tool("highlights_book", {"book": "Nope"}), ToolError)
        assert isinstance(host.call_tool("highlights_search", {"kind": "quote"}), ToolError)
        assert isinstance(host.call_tool("highlights_books", {"limit": 0}), ToolError)
        assert isinstance(host.call_tool("highlights_book", {"book": "Kokoro"}), dict)
    with no_source:
        assert isinstance(no_source.call_tool("highlights_books", {}), ToolError)


def test_read_policy_refuses_a_configured_source(plugin, tmp_path):
    (tmp_path / "My Clippings.txt").write_bytes(clippings(
        ("Denied (A)", "- Your Highlight on Location 1-2 | Added on Monday, 1 May 2023 10:00:00", "hidden passage")))
    root = str(tmp_path.resolve())
    policy = FakePolicy(denied_reads={root})
    for name, args in (("highlights_books", {}),
                       ("highlights_search", {"query": "passage"}),
                       ("highlights_book", {"book": "Denied"})):
        out = _run_tool(plugin, {"sources": [root]}, name, args, policy=policy)
        assert "refuses to read" in out["error"]
        assert "Read denied" in out["error"]


def test_read_policy_checks_every_configured_source(plugin, library_dir, tmp_path):
    allowed = str(library_dir.resolve())
    denied = str(tmp_path.resolve())
    policy = FakePolicy(denied_reads={denied})
    out = _run_tool(plugin, {"sources": [allowed, denied]}, "highlights_books", {}, policy=policy)
    assert "refuses to read" in out["error"] and denied in out["error"]


def test_read_policy_failure_fails_closed(plugin, library_dir, monkeypatch):
    policy = FakePolicy()

    def broken(path):
        raise RuntimeError("policy unavailable")

    monkeypatch.setattr(policy, "check_read", broken)
    out = _run_tool(plugin, {"sources": [str(library_dir)]}, "highlights_books", {}, policy=policy)
    assert "policy could not check" in out["error"]
