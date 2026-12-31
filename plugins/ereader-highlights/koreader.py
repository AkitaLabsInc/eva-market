"""KOReader's book sidecars: ``<book>.sdr/metadata.<ext>.lua``, the same in its ``docsettings`` and
``hashdocsettings`` folders, and the ``custom_metadata.lua`` beside them.

The rules follow KOReader's own code (``frontend/docsettings.lua``,
``frontend/apps/reader/modules/readerannotation.lua`` and ``readerbookmark.lua``):

* A sidecar folder may hold ``metadata.<ext>.lua`` and its ``.old`` backup. KOReader reads the most
  recently modified one that loads and is not empty, and a backup never wins over its own primary.
  The same book can have sidecars in several places (beside the book, in ``docsettings``, in
  ``hashdocsettings``); they are told apart by the ``doc_path`` they record, and the same rule
  picks one.
* Since KOReader 2024.04 a book's notes are one ``annotations`` list, in reading order. An entry
  with a start position (``pos0``) is a highlight (its ``drawer`` is the style); one without is a
  page bookmark, whose ``text`` KOReader makes up ("in <chapter>") and is not reported.
* Older sidecars keep ``bookmarks`` and ``highlight``; KOReader converts them when the book is next
  opened, and so does this module, the same way: every bookmark becomes an entry, its ``notes`` is
  the highlighted text and its ``text`` the user's note, unless that is the text KOReader wrote
  itself ("Page 12 <text> @ <date>", in the reader's language). A highlight's style comes from the
  ``highlight`` entry with the same positions (and the same date, if both have one). Highlights from
  before 2014, which have no bookmark, are added first, unless ``highlights_imported`` is set.
* The title and authors are the user's own edits in ``custom_metadata.lua`` first, then the book's
  ``doc_props``, then the older ``stats``, then the file name. ``summary`` holds the reading status
  (``reading`` when missing), the rating (1-5) and the review.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from . import luadata

MAX_SIDECAR_BYTES = 32_000_000

_STYLES = {"lighten": "highlight", "underscore": "underline", "strikeout": "strikethrough",
           "invert": "inverted"}
_SIDECAR = re.compile(r"metadata\.(.+)\.lua(\.old)?\Z")


@dataclass
class Annotation:
    kind: str  # "highlight" or "bookmark"
    text: str | None = None
    note: str | None = None
    chapter: str | None = None
    page: str | None = None  # the page label, or the page number as text
    created: str | None = None  # "YYYY-MM-DD HH:MM:SS", local time
    updated: str | None = None
    style: str | None = None
    color: str | None = None


@dataclass
class KoBook:
    sidecar: str  # the file that was read
    doc_path: str | None
    title: str
    authors: list
    language: str | None = None
    series: str | None = None
    series_index: object = None
    pages: int | None = None
    percent_finished: float | None = None
    status: str = "reading"
    rating: int | None = None
    review: str | None = None
    status_date: str | None = None
    annotations: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def is_sidecar_name(name: str) -> bool:
    return bool(_SIDECAR.fullmatch(name))


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return str(value)
    return None


def _nonempty(value):
    value = _text(value)
    return value if value not in (None, "") else None


def _date(value):
    value = _text(value)
    return value or None


def load_file(path: str, problems: list | None = None):
    """The table a sidecar holds, or None when KOReader would skip it (empty, unreadable, not a
    non-empty table). Why a file that has content was skipped is added to problems."""
    try:
        size = os.path.getsize(path)
        if size == 0:
            return None
        if size > MAX_SIDECAR_BYTES:
            raise luadata.LuaDataError(f"larger than {MAX_SIDECAR_BYTES // 1_000_000} MB")
        with open(path, "rb") as f:
            data = f.read(MAX_SIDECAR_BYTES + 1)
        value = luadata.loads(data)
    except (OSError, ValueError, OverflowError, RecursionError) as exc:  # LuaDataError is a ValueError
        if problems is not None:
            problems.append(f"{path}: not readable ({exc}); skipped")
        return None
    if not isinstance(value, dict) or not value:
        return None
    return value


def pick(candidates, problems: list | None = None):
    """KOReader's choice among sidecar files for one book: most recently modified first, ties by
    the order given; a backup that is newer than its primary is treated as just as old, so the
    primary still wins. Returns (path, table) or (None, None)."""
    mtimes = {}
    for path in candidates:
        try:
            mtimes.setdefault(path, os.stat(path).st_mtime)
        except OSError:
            continue
    timed = []
    for order, path in enumerate(mtimes):
        mtime = mtimes[path]
        backup = path.endswith(".old") and path[:-4] in mtimes
        if backup:
            mtime = min(mtime, mtimes[path[:-4]])
        timed.append((-mtime, backup, order, path))
    timed.sort()
    found = []
    for *_, path in timed:
        data = load_file(path, found)
        if data is not None:
            return path, data
    if problems is not None:
        problems.extend(found)
    return None, None


def doc_key(data) -> str | None:
    """What tells one book's sidecars from another's: the document path KOReader recorded."""
    return _nonempty(data.get("doc_path"))


# --- annotations ---------------------------------------------------------------------------------

def _style(drawer):
    drawer = _text(drawer)
    return _STYLES.get(drawer, drawer) if drawer else None


def _page_label(pageref, pageno):
    ref = _nonempty(pageref)
    if ref is not None:
        return ref
    if isinstance(pageno, (int, float)) and not isinstance(pageno, bool):
        return str(int(pageno)) if float(pageno).is_integer() else str(pageno)
    return None


def _from_annotation(item) -> Annotation | None:
    if not isinstance(item, dict):
        return None
    highlight = item.get("pos0") is not None
    note = _nonempty(item.get("note"))
    return Annotation(
        kind="highlight" if highlight else "bookmark",
        text=_text(item.get("text")) if highlight else None,
        note=note,
        chapter=_nonempty(item.get("chapter")),
        # pageref is the page label (with stable page numbers), pageno the page as laid out; a PDF's
        # page is its page number.
        page=_page_label(item.get("pageref"), item.get("pageno") if item.get("pageno") is not None
                         else (None if isinstance(item.get("page"), str) else item.get("page"))),
        created=_date(item.get("datetime")),
        updated=_date(item.get("datetime_updated")),
        style=_style(item.get("drawer")) if highlight else None,
        color=_nonempty(item.get("color")) if highlight else None,
    )


_AUTO_TAIL = re.compile(r"\A[^\n]{0,60}?\Z")


def _is_auto_text(bookmark) -> bool:
    """ReaderBookmark:isBookmarkAutoText: the text KOReader wrote for an old bookmark, "Page %1 %2
    @ %3" (page, highlighted text, date) in the reader's language, or empty or the same as the text."""
    text = bookmark.get("text")
    notes = bookmark.get("notes")
    if not isinstance(text, str) or text == "" or text == notes:
        return True
    date = bookmark.get("datetime")
    if not isinstance(notes, str) or not isinstance(date, str):
        return False
    tail = " " + notes + " @ " + date
    if text.endswith(tail):
        return bool(_AUTO_TAIL.match(text[:-len(tail)]))
    # A translation can put the page last ("%2 @ %3 ... %1") or the date first; accept any order
    # of the three parts around short page wording.
    rest = text
    for part in (notes, date):
        k = rest.find(part)
        if k < 0:
            return False
        rest = rest[:k] + rest[k + len(part):]
    return len(rest) <= 40 and "\n" not in rest and any(ch.isdigit() for ch in rest)


def _positions_match(a, b, paging):
    if a.get("datetime") is not None and b.get("datetime") is not None and a.get("datetime") != b.get("datetime"):
        return False
    if paging:
        if a.get("page") != b.get("page"):
            return False
        p0, p1 = a.get("pos0"), a.get("pos1")
        if p0 is not None:
            q0, q1 = b.get("pos0"), b.get("pos1")
            if not all(isinstance(x, dict) for x in (p0, p1, q0, q1)):
                return False
            return p0.get("x") == q0.get("x") and p1.get("x") == q1.get("x") \
                and p0.get("y") == q0.get("y") and p1.get("y") == q1.get("y")
        return True
    return a.get("pos0") == b.get("pos0") and a.get("pos1") == b.get("pos1")


def _from_legacy(data, paging: bool) -> list:
    # What KOReader uses for a highlight with no stored style: the book's own default.
    default_drawer = _text(data.get("highlight_drawer")) or "lighten"
    default_color = _nonempty(data.get("highlight_color"))
    bookmarks = [b for b in luadata.array(data.get("bookmarks")) if isinstance(b, dict)]
    highlights = data.get("highlight") if isinstance(data.get("highlight"), dict) else {}
    pages = []  # (page key, highlight) in a stable order
    for page in sorted(highlights, key=lambda k: (not isinstance(k, (int, float)), str(k) if not
                                                  isinstance(k, (int, float)) else k)):
        for hl in luadata.array(highlights[page]):
            if isinstance(hl, dict):
                pages.append((page, hl))
    if not data.get("highlights_imported"):
        # Before 2014 highlights were not added to the bookmarks.
        for page, hl in pages:
            hl_page = page if paging else hl.get("pos0")
            # KOReader's addBookmark skips one that is already there.
            if hl_page is not None and not any(
                    b.get("notes") == hl.get("text") and (b.get("page") == hl_page or (
                        b.get("datetime") is not None and b.get("datetime") == hl.get("datetime")))
                    for b in bookmarks):
                bookmarks.append({"datetime": hl.get("datetime"), "highlighted": True, "notes": hl.get("text"),
                                  "page": hl_page, "pos0": hl.get("pos0"), "pos1": hl.get("pos1")})
    out = []
    # KOReader keeps old bookmarks newest position first and reads them from the end.
    for bm in reversed(bookmarks):
        note = _text(bm.get("text"))
        if note == "":
            note = None
        if note is not None and _is_auto_text(bm):
            note = None
        match, pageno = None, None
        highlighted = bool(bm.get("highlighted"))
        if highlighted:
            # ReaderAnnotation:getHighlightForBookmark. With PDFs the stored highlights have no
            # "page", so, as in KOReader, they never match and the book's default style is used.
            for page, hl in pages:
                if _positions_match(hl, bm, paging):
                    match, pageno = hl, page
                    break
        if paging:
            pageno = bm.get("page")
        chapter = _nonempty(bm.get("chapter"))
        if chapter is None and match is not None:
            # KOReader looks the chapter up in the book's table of contents; the highlight's own
            # chapter is the same lookup, made when it was saved.
            chapter = _nonempty(match.get("chapter"))
        out.append(Annotation(
            kind="highlight" if highlighted else "bookmark",
            text=_text(bm.get("notes")) if highlighted else None,
            note=note,
            chapter=chapter,
            page=_page_label(None, pageno),
            created=_date(bm.get("datetime")),
            style=_style(match.get("drawer") if match else default_drawer) if highlighted else None,
            color=(_nonempty(match.get("color")) if match else default_color) if highlighted else None,
        ))
    return out


def annotations(data, doc_path: str | None) -> list:
    if "annotations" in data and isinstance(data.get("annotations"), dict):
        return [a for a in map(_from_annotation, luadata.array(data["annotations"])) if a is not None]
    bookmarks = luadata.array(data.get("bookmarks"))
    first = next((b.get("page") for b in bookmarks if isinstance(b, dict)), None)
    if first is not None:
        paging = not isinstance(first, str)
    else:
        ext = PurePosixPath(doc_path or "").suffix.lower()
        paging = ext in {".pdf", ".djvu", ".djv", ".cbz", ".cbt", ".cb7", ".xps", ".oxps"}
    return _from_legacy(data, paging)


# --- books ---------------------------------------------------------------------------------------

def _authors(value) -> list:
    value = _text(value)
    if not value:
        return []
    return [a.strip() for a in value.split("\n") if a.strip()]


def _props(data, custom):
    """(title, authors, language, series, series_index) as KOReader shows them."""
    base = data.get("doc_props") if isinstance(data.get("doc_props"), dict) else None
    if not base:
        stats = data.get("stats") if isinstance(data.get("stats"), dict) else None
        if stats and stats.get("pages") not in (0, None):
            base = stats
    if not base and isinstance(custom, dict) and isinstance(custom.get("doc_props"), dict):
        base = custom["doc_props"]
    base = base or {}
    custom_props = custom.get("custom_props") if isinstance(custom, dict) and \
        isinstance(custom.get("custom_props"), dict) else {}

    def prop(key):
        if custom_props.get(key) not in (None, ""):
            return custom_props.get(key)
        return base.get(key)

    return prop("title"), prop("authors"), prop("language"), prop("series"), prop("series_index")


def book(path: str, data: dict, custom) -> KoBook:
    doc_path = _nonempty(data.get("doc_path"))
    title, authors, language, series, series_index = _props(data, custom)
    title = _nonempty(title)
    if title is None:
        name = PurePosixPath(doc_path).name if doc_path else os.path.basename(os.path.dirname(path))
        if name.endswith(".sdr"):
            name = name[:-4]
        title = name.rsplit(".", 1)[0] if "." in name and doc_path else name
    summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    status = _nonempty(summary.get("status"))
    if status not in ("reading", "complete", "abandoned"):
        status = "reading"
    rating = summary.get("rating")
    pages = data.get("doc_pages")
    if not isinstance(pages, int) or isinstance(pages, bool):
        stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
        pages = stats.get("pages") if isinstance(stats.get("pages"), int) and stats.get("pages") else None
    percent = data.get("percent_finished")
    return KoBook(
        sidecar=path,
        doc_path=doc_path,
        title=title,
        authors=_authors(authors),
        language=_nonempty(language),
        series=_nonempty(series),
        series_index=series_index if isinstance(series_index, (int, float, str)) and
        not isinstance(series_index, bool) and series_index != "" else None,
        pages=pages,
        percent_finished=float(percent) if isinstance(percent, (int, float)) and not isinstance(percent, bool) else None,
        status=status,
        rating=int(rating) if isinstance(rating, (int, float)) and not isinstance(rating, bool) and 1 <= rating <= 5
        else None,
        review=_nonempty(summary.get("note")),
        status_date=_nonempty(summary.get("modified")),
        annotations=annotations(data, doc_path),
    )
