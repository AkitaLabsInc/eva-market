"""Kindle's ``My Clippings.txt``: every highlight, note and bookmark made on the device, appended in
the order they were made.

Each clipping is a title line ("Title (Author)"), a line describing it, a blank line, the text,
and a line of ten ``=``. The describing line is in the Kindle's language and its wording changed
between firmware versions, for example::

    - Your Highlight on page 12 | Location 170-172 | Added on Saturday, 3 June 2017 10:20:49
    - Your Note at location 172 | Added on Tuesday, March 4, 2014 9:12:45 PM
    - Ihre Markierung bei Position 123-125 | Hinzugefügt am Montag, 1. Januar 2024 10:00:00
    - 您在第 12 页（位置 #170-172）的标注 | 添加于 2019年3月14日星期四 下午11:22:33

So the kind, page, location and date are found by their words in English, German, French,
Spanish, Portuguese, Italian, Dutch, Russian, Chinese and Japanese; a part that is not recognised
is kept as written (``added``) rather than guessed.

The file is only ever appended to, so it keeps what the Kindle itself no longer shows:

* **A changed highlight.** Kindle merges a highlight that overlaps another into one and writes the
  result as a new clipping. A highlight is replaced by a later one in the same book when their
  locations (or, without locations, their pages) overlap and one text contains the other.
* **A changed note.** An edited note is written again at the same location; the latest one counts.
* A note is attached to the highlight it was made on: the one in the same book whose location
  range ends at the note's location (else contains it), nearest in the file. Without locations
  (PDFs), a note is attached to a highlight on the same page next to it in the file. A note with
  no such highlight is listed on its own.
* Deleted highlights stay in the file; nothing in it says they were deleted.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

SEPARATOR = re.compile(r"^={10}\s*$", re.M)
MAX_META = 1000  # characters; Kindle's own are under 200

_KIND_WORDS = [
    ("bookmark", ("bookmark", "lesezeichen", "signet", "marcador", "segnalibro", "bladwijzer", "закладк",
                  "书签", "書籤", "ブックマーク", "북마크")),
    ("note", ("note", "notiz", "nota", "notitie", "заметк", "笔记", "筆記", "メモ", "메모")),
    ("highlight", ("highlight", "markierung", "surlignement", "subrayado", "destaque", "evidenziazione",
                   "markering", "выделен", "标注", "標註", "畫線", "划线", "ハイライト", "하이라이트")),
    ("clip", ("clip", "ausschnitt", "recorte", "extrait", "ritaglio", "fragment", "剪贴", "クリップ")),
]
_RANGE = r"(\d{1,12}(?!\d)(?:\s*[-–]\s*\d{1,12}(?!\d))?)"
_LOCATION = re.compile(r"(?:location|loc\.|position|posición|posicion|posição|posicao|emplacement|posizione"
                       r"|locatie|positie|позиция|месте|место|位置(?:\s*no\.)?)\s*[#:]?\s*" + _RANGE, re.I)
_PAGE = [
    re.compile(r"(?:page|seite|página|pagina|pág\.?|страниц[аеыу]|стр\.)\s+([^\s|()（）]+)", re.I),
    re.compile(r"第\s*([^\s页頁]+?)\s*[页頁]"),
    re.compile(r"([^\s|]+?)\s*ページ"),
    re.compile(r"([^\s|]+?)\s*페이지"),
]
_MONTHS = {}
for _names in (
        "january february march april may june july august september october november december",
        "januar februar marz april mai juni juli august september oktober november dezember",
        "janvier fevrier mars avril mai juin juillet aout septembre octobre novembre decembre",
        "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre",
        "janeiro fevereiro marco abril maio junho julho agosto setembro outubro novembro dezembro",
        "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre",
        "januari februari maart april mei juni juli augustus september oktober november december",
        "января февраля марта апреля мая июня июля августа сентября октября ноября декабря",
        "январь февраль март апрель май июнь июль август сентябрь октябрь ноябрь декабрь",
        "jan feb mar apr may jun jul aug sep oct nov dec"):
    for _n, _name in enumerate(_names.split(), 1):
        _MONTHS.setdefault(_name, _n)
_MONTHS.update({"maerz": 3, "setiembre": 9, "sept": 9})
_PM = {"下午", "午後", "오후", "晚上", "中午"}
_AM = {"上午", "午前", "오전", "凌晨", "早上"}
_CJK_DATE = re.compile(r"(\d{4})\s*[年년]\s*(\d{1,2})\s*[月월]\s*(\d{1,2})\s*[日일]?")
_TIME = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.casefold())
    return "".join(c for c in s if not unicodedata.combining(c))


def parse_date(text: str) -> str | None:
    """'YYYY-MM-DD HH:MM:SS' from a Kindle date in any of the languages above, or None."""
    folded = _fold(text)
    hour = minute = second = 0
    rest = folded
    time = _TIME.search(folded)
    if time:
        hour, minute, second = int(time.group(1)), int(time.group(2)), int(time.group(3) or 0)
        before = folded[:time.start()].rstrip()
        after = folded[time.end():].lstrip()
        rest = before + " " + folded[time.end():]
        # The AM/PM mark sits right after the time (English) or right before it (Chinese,
        # Japanese, Korean); "am" elsewhere is the German "on".
        mark = re.match(r"(a\.?m\.?|p\.?m\.?)(?![a-z])", after)
        side = mark.group(1).replace(".", "") if mark else next(
            (m for m in _PM | _AM if before.endswith(m)), None)
        if side in _PM or side == "pm":
            hour = hour + 12 if hour < 12 else hour
        elif side in _AM or side == "am":
            hour = 0 if hour == 12 else hour
    cjk = _CJK_DATE.search(rest)
    if cjk:
        year, month, day = int(cjk.group(1)), int(cjk.group(2)), int(cjk.group(3))
    else:
        month = next((_MONTHS[w] for w in re.findall(r"[^\W\d_]+", rest) if w in _MONTHS), None)
        numbers = [int(n) for n in re.findall(r"(?<!\d)\d{1,9}(?!\d)", rest)]
        years = [n for n in numbers if 1900 <= n <= 2200]
        days = [n for n in numbers if 1 <= n <= 31]
        if month is None or len(years) != 1 or not days:
            return None
        year, day = years[0], days[0]
    if not (1 <= month <= 12 and 1 <= day <= 31 and hour < 24 and minute < 60 and second < 61):
        return None
    return f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{second:02d}"


@dataclass
class Clipping:
    index: int  # position in the file
    title_line: str
    kind: str  # highlight, note, bookmark, clip
    page: str | None
    location: tuple | None  # (start, end)
    added: str | None  # the date as written
    created: str | None  # parsed, "YYYY-MM-DD HH:MM:SS"
    text: str | None
    notice: str | None = None  # Kindle's own message in place of the text (clipping limit)
    note: str | None = None  # for a highlight: the note attached to it
    replaced: int = 0


def _kind(segment: str) -> str:
    folded = _fold(segment)
    for kind, words in _KIND_WORDS:
        if any(w in folded for w in words):
            return kind
    return "clip"


def _range(text: str):
    a, _, b = re.sub(r"\s", "", text).replace("–", "-").partition("-")
    start = int(a)
    end = int(b) if b else start
    return (start, end) if end >= start else (start, start)


def split_title(line: str):
    """(title, authors) from 'Title (Author; Other Author)'."""
    m = re.match(r"\A(.*?)\s*\(([^()]*)\)\s*\Z", line)
    if not m or not m.group(1).strip():
        return line.strip(), []
    authors = [a.strip() for a in m.group(2).split(";") if a.strip()]
    return m.group(1).strip(), authors


def parse(data: bytes) -> tuple[list, list]:
    """(clippings, warnings) from the bytes of a My Clippings.txt."""
    text = data.decode("utf-8", errors="replace").replace("\ufeff", "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    clippings, warnings = [], []
    for n, chunk in enumerate(SEPARATOR.split(text)):
        lines = chunk.split("\n")
        while lines and not lines[0].strip():
            lines.pop(0)
        if not lines:
            continue
        # The describing line starts with a dash (an en dash in Russian). Some tools that edit the
        # file leave a stray line above the title; the title is the line right above the dash.
        at = next((i for i in (1, 2) if i < len(lines) and lines[i].lstrip()[:1] in ("-", "\u2013", "\u2014")), None)
        if at is None:
            warnings.append(f"clipping {n + 1}: not in the Kindle layout; skipped")
            continue
        title_line = lines[at - 1].strip()
        meta = lines[at].strip().lstrip("-\u2013\u2014").strip()
        if len(meta) > MAX_META:
            warnings.append(f"clipping {n + 1}: its describing line is longer than {MAX_META} characters; skipped")
            continue
        segments = [s.strip() for s in meta.split("|")]
        body = "\n".join(lines[at + 1:]).strip()
        date_segment = segments[-1] if len(segments) > 1 else None
        place = segments[:-1] if date_segment else segments
        locations = [m for s in place for m in [_LOCATION.search(s)] if m]
        page = None
        for segment in place:
            for pattern in _PAGE:
                pm = pattern.search(segment)
                if pm:
                    page = pm.group(1).strip("#")
                    break
            if page is not None:
                break
        location = _range(locations[-1].group(1)) if locations else None
        if len(locations) > 1 and page is None:
            # "Your Highlight at location 174 | location 2665-2666": some firmware labels the page
            # as a location; the last one is the location.
            page = re.sub(r"\s", "", locations[0].group(1))
        notice = None
        if re.fullmatch(r"<[^<>\n]{3,200}>", body):
            notice, body = body[1:-1].strip(), ""
        clippings.append(Clipping(index=len(clippings), title_line=title_line, kind=_kind(" ".join(place)),
                                  page=page, location=location, added=date_segment,
                                  created=parse_date(date_segment) if date_segment else None,
                                  text=body or None, notice=notice))
    return clippings, warnings


def _norm(text: str | None) -> str:
    return " ".join((text or "").split())


def _overlap(a: Clipping, b: Clipping) -> bool:
    if a.location and b.location:
        return a.location[0] <= b.location[1] and b.location[0] <= a.location[1]
    if a.location or b.location or a.page is None or b.page is None:
        return False
    try:
        pa, pb = _range(a.page), _range(b.page)
    except ValueError:
        return a.page == b.page
    return pa[0] <= pb[1] and pb[0] <= pa[1]


@dataclass
class KindleBook:
    title_line: str
    title: str
    authors: list
    annotations: list = field(default_factory=list)  # Clipping, in reading order
    replaced: int = 0
    unresolved: bool = False  # too many overlapping highlights to compare them all


_BUCKET = 64  # locations (or pages) per index cell
_WIDE = 64  # cells; a wider range is compared with every highlight
MAX_COMPARISONS = 2_000_000  # per file: what it takes to tell changed highlights apart


def _place(c: Clipping):
    """What _overlap compares: the location, else the page as numbers, else the page label."""
    if c.location:
        return "loc", c.location
    if c.page is None:
        return None
    try:
        return "page", _range(c.page)
    except ValueError:
        return "label", c.page


class _Places:
    """The highlights of one book by where they are, so that each new one is compared only with
    those it may overlap."""

    def __init__(self):
        self.cells: dict = {}
        self.wide: dict = {}
        self.every: dict = {}

    @staticmethod
    def _cells(place):
        kind, value = place
        if kind == "label":
            return [(kind, value)]
        start, end = value
        if end // _BUCKET - start // _BUCKET > _WIDE:
            return None
        return [(kind, n) for n in range(start // _BUCKET, end // _BUCKET + 1)]

    def add(self, k: int, c: Clipping, remove: bool = False):
        place = _place(c)
        if place is None:
            return
        cells = self._cells(place)
        targets = [self.wide.setdefault(place[0], set())] if cells is None else \
            [self.cells.setdefault(cell, set()) for cell in cells]
        for target in targets + [self.every.setdefault(place[0], set())]:
            (target.discard if remove else target.add)(k)

    def candidates(self, c: Clipping, budget: int):
        """The highlights c may overlap, in list order, or None when there are more than budget."""
        place = _place(c)
        if place is None:
            return []
        cells = self._cells(place)
        groups = [self.every.get(place[0], set())] if cells is None else \
            [self.wide.get(place[0], set())] + [self.cells.get(cell, set()) for cell in cells]
        if sum(len(g) for g in groups) > budget:
            return None
        return sorted(set().union(*groups))


def books(clippings: list) -> list:
    """The clippings grouped by book, with changed highlights and notes resolved."""
    by_title: dict = {}
    for c in clippings:
        by_title.setdefault(c.title_line, []).append(c)
    budget = MAX_COMPARISONS
    out = []
    for title_line, items in by_title.items():
        title, authors = split_title(title_line)
        book = KindleBook(title_line, title, authors)
        highlights: list = []
        places = _Places()
        for c in items:
            if c.kind != "highlight":
                continue
            a = _norm(c.text)
            candidates = places.candidates(c, budget) if a else []
            if candidates is None:
                book.unresolved = True
                candidates = []
            budget -= len(candidates)
            for k in candidates:
                old = highlights[k]
                b = _norm(old.text)
                if _overlap(old, c) and b and (a in b or b in a):
                    c.replaced = old.replaced + 1
                    places.add(k, old, remove=True)
                    highlights[k] = c
                    places.add(k, c)
                    book.replaced += 1
                    break
            else:
                places.add(len(highlights), c)
                highlights.append(c)
        notes_by_place: dict = {}
        for c in items:
            if c.kind == "note":
                key = (c.location, c.page)
                if key in notes_by_place and c.location is not None:
                    book.replaced += 1
                notes_by_place[key if c.location is not None else (None, c.page, c.index)] = c
        current = {id(h) for h in highlights}
        by_index = {c.index: c for c in items}
        standalone = []
        for note in sorted(notes_by_place.values(), key=lambda c: c.index):
            near = None
            if note.location is not None:
                near = places.candidates(Clipping(0, "", "note", None, (note.location[0],) * 2, None, None, None),
                                         budget)
                if near is None:
                    book.unresolved = True
                    near = []
                budget -= len(near)
            target = _note_target(note, [highlights[k] for k in near or ()], current, by_index)
            if target is None:
                standalone.append(note)
            elif target.note and note.text and note.text != target.note:
                target.note = target.note + "\n\n" + note.text
            else:
                target.note = note.text
        marks = {}
        for c in items:
            if c.kind in ("bookmark", "clip"):
                marks[(c.kind, c.location, c.page, _norm(c.text))] = c
        everything = highlights + standalone + list(marks.values())
        everything.sort(key=_order)
        book.annotations = everything
        out.append(book)
    return out


def _note_target(note: Clipping, near: list, current: set, by_index: dict):
    if note.location is not None:
        spot = note.location[0]
        for test in (lambda h: h.location[1] == spot, lambda h: h.location[0] <= spot <= h.location[1]):
            fits = [h for h in near if h.location and test(h)]
            if fits:
                return min(fits, key=lambda h: (abs(h.index - note.index), h.index))
        return None
    # No locations: the highlight on the same page right before or after the note in the file.
    for k in (note.index - 1, note.index + 1):
        h = by_index.get(k)
        if h is not None and id(h) in current and h.page is not None and note.page is not None \
                and _overlap(h, note):
            return h
    return None


def _order(c: Clipping):
    if c.location:
        return (0, c.location[0], c.location[1], c.index)
    if c.page:
        try:
            return (1, _range(c.page)[0], 0, c.index)
        except ValueError:
            pass
    return (2, 0, 0, c.index)
