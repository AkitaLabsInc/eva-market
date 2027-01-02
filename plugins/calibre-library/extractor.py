"""Plain-text extraction for book files and for calibre's HTML comments.

EPUB handling follows the format itself: the container file names the package
document, the package lists a manifest and a spine, and only spine members are
read, in spine order, straight from the zip archive.  Plain text books are
decoded as UTF-8 when they are valid UTF-8, otherwise as Windows-1252.
"""

from __future__ import annotations

import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

# Size ceilings.  They bound memory use on hostile or damaged archives while
# leaving ordinary books far below the limits.
ONE_MEMBER_LIMIT = 32 * 1024 * 1024
WHOLE_BOOK_LIMIT = 128 * 1024 * 1024
TEXT_FILE_LIMIT = 64 * 1024 * 1024
CHAPTER_INDEX_LIMIT = 300

HTML_MEDIA_TYPES = frozenset({"application/xhtml+xml", "text/html"})
_WHITESPACE_RUN = re.compile(r"[ \t\r\f\v\n]+")


class UnreadableBook(ValueError):
    """The file on disk is not readable in the format its extension claims."""


class _HtmlToText(HTMLParser):
    """Reduce markup to text lines.

    Headings keep a ``#`` prefix scaled by level, list items get a dash, and
    script/style/template/svg/noscript/head subtrees contribute nothing.
    Text inside ``<pre>`` keeps its original spacing; other text has runs of
    whitespace collapsed to single spaces.
    """

    _DROP = frozenset({"script", "style", "noscript", "head", "template", "svg"})
    _BLOCK = frozenset({
        "p", "div", "section", "article", "br", "tr", "table", "blockquote",
        "dd", "dt", "figcaption", "caption", "ul", "ol", "dl", "hr", "pre",
        "details", "summary", "header", "footer", "aside", "main", "nav",
    })
    _CELL = frozenset({"td", "th"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._dropped = 0
        self._in_pre = 0
        self._heading_parts: list[str] | None = None
        self.first_heading: str | None = None

    @staticmethod
    def _heading_level(tag: str) -> int:
        if len(tag) == 2 and tag[0] == "h" and tag[1] in "123456":
            return int(tag[1])
        return 0

    def handle_starttag(self, tag, attrs):
        if tag in self._DROP:
            self._dropped += 1
            return
        if self._dropped:
            return
        if tag == "pre":
            self._in_pre += 1
        level = self._heading_level(tag)
        if level:
            self._chunks.append("\n\n" + "#" * level + " ")
            if self.first_heading is None and self._heading_parts is None:
                self._heading_parts = []
        elif tag in self._BLOCK:
            self._chunks.append("\n")
        elif tag == "li":
            self._chunks.append("\n- ")
        elif tag in self._CELL:
            self._chunks.append(" | ")

    def handle_endtag(self, tag):
        if tag in self._DROP:
            self._dropped = max(0, self._dropped - 1)
            return
        if self._dropped:
            return
        if tag == "pre":
            self._in_pre = max(0, self._in_pre - 1)
        if self._heading_level(tag) and self._heading_parts is not None:
            joined = _WHITESPACE_RUN.sub(" ", "".join(self._heading_parts)).strip()
            self.first_heading = joined or None
            self._heading_parts = None
        if tag in self._BLOCK or self._heading_level(tag):
            self._chunks.append("\n")

    def handle_data(self, data):
        if self._dropped:
            return
        if self._heading_parts is not None:
            self._heading_parts.append(data)
        if self._in_pre:
            self._chunks.append(data)
        else:
            self._chunks.append(_WHITESPACE_RUN.sub(" ", data))

    def rendered(self) -> str:
        lines: list[str] = []
        saw_blank = False
        for raw_line in "".join(self._chunks).split("\n"):
            line = raw_line.strip()
            if line:
                if saw_blank and lines:
                    lines.append("")
                lines.append(line)
                saw_blank = False
            else:
                saw_blank = True
        return "\n".join(lines)


def html_as_text(markup: str) -> tuple[str, str | None]:
    """Return ``(plain text, text of the first heading or None)``."""
    parser = _HtmlToText()
    parser.feed(markup)
    parser.close()
    return parser.rendered(), parser.first_heading


def txt_as_text(path: Path) -> tuple[str, str]:
    """Decode a plain-text book, returning its text and the encoding label used."""
    if path.stat().st_size > TEXT_FILE_LIMIT:
        raise UnreadableBook(
            f"the TXT file is larger than {TEXT_FILE_LIMIT // (1024 * 1024)} MB"
        )
    payload = path.read_bytes()
    try:
        text = payload.decode("utf-8-sig")
        encoding = "utf-8"
    except UnicodeDecodeError:
        text = payload.decode("cp1252", errors="replace")
        encoding = "cp1252"
    normalised = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    return normalised, encoding


def _parse_xml(payload: bytes, label: str) -> ET.Element:
    # EPUB's own XML files never need a document type declaration.  Refusing
    # one also closes off entity-expansion attacks through crafted archives.
    if b"<!DOCTYPE" in payload or b"<!ENTITY" in payload:
        raise UnreadableBook(
            f"{label} declares a DTD or entities, which EPUB does not need; not reading it"
        )
    try:
        return ET.fromstring(payload)
    except ET.ParseError as exc:
        raise UnreadableBook(f"{label} is not well-formed XML: {exc}") from None


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


class _ZipBudget:
    """Counts uncompressed bytes handed out so combined sizes stay bounded."""

    def __init__(self, archive: zipfile.ZipFile) -> None:
        self._archive = archive
        self._spent = 0

    def take(self, member: str) -> bytes:
        try:
            info = self._archive.getinfo(member)
        except KeyError:
            raise UnreadableBook(f"the EPUB has no {member}") from None
        if info.file_size > ONE_MEMBER_LIMIT:
            raise UnreadableBook(
                f"{member} unpacks to more than {ONE_MEMBER_LIMIT // (1024 * 1024)} MB"
            )
        self._spent += info.file_size
        if self._spent > WHOLE_BOOK_LIMIT:
            raise UnreadableBook(
                f"the EPUB's text unpacks to more than {WHOLE_BOOK_LIMIT // (1024 * 1024)} MB"
            )
        return self._archive.read(info)


def epub_as_text(path: Path) -> tuple[str, list[dict], int]:
    """Extract an EPUB's spine text, chapter start offsets, and skipped count.

    Spine entries whose media type is not HTML are skipped and counted.
    Empty documents produce no text and are not counted as skipped.
    """
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise UnreadableBook(f"not a readable EPUB (zip) file: {exc}") from None

    with archive:
        budget = _ZipBudget(archive)
        container_name = "META-INF/container.xml"
        container = _parse_xml(budget.take(container_name), container_name)
        package_name = None
        for element in container.iter():
            if _local_name(element.tag) == "rootfile" and element.get("full-path"):
                package_name = element.get("full-path")
                break
        if not package_name:
            raise UnreadableBook("META-INF/container.xml names no package document")

        package = _parse_xml(budget.take(package_name), package_name)
        package_dir = posixpath.dirname(package_name)

        manifest: dict[str, tuple[str, str]] = {}
        spine_refs: list[str | None] = []
        for element in package.iter():
            kind = _local_name(element.tag)
            if kind == "item" and element.get("id"):
                manifest[element.get("id")] = (
                    element.get("href") or "",
                    (element.get("media-type") or "").lower(),
                )
            elif kind == "itemref":
                spine_refs.append(element.get("idref"))

        documents: list[str] = []
        chapters: list[dict] = []
        skipped = 0
        text_length = 0  # length of the documents joined so far
        for ref in spine_refs:
            href, media_type = manifest.get(ref or "", ("", ""))
            if media_type not in HTML_MEDIA_TYPES or not href:
                skipped += 1
                continue
            member = posixpath.normpath(
                posixpath.join(package_dir, unquote(urlsplit(href).path))
            )
            body = budget.take(member).decode("utf-8", errors="replace")
            text, heading = html_as_text(body)
            if not text:
                continue
            if len(chapters) < CHAPTER_INDEX_LIMIT:
                start = text_length + (2 if documents else 0)
                chapters.append({
                    "offset": start,
                    "title": heading or text.split("\n", 1)[0][:80],
                })
            if documents:
                text_length += 2  # the blank line joining two documents
            documents.append(text)
            text_length += len(text)
        return "\n\n".join(documents), chapters, skipped
