"""Locate checkable references in plain text and pull out their salient fields.

A *citation* in this module is a single bibliography entry reduced to a dict:
the raw text plus whichever of DOI, PMID, arXiv id, title, year and first
author could be recovered from it.  Entries are either explicit (they carry an
identifier) or implicit (they look like a finished bibliographic record:
author block, year, title and a journal-ish tail).  Bare inline mentions such
as "Smith et al. (2020) showed ..." have no title to verify, so they do not
qualify on their own — an identifier on the same line still makes the line
checkable, because the registry record can be compared with what little
context (author, year) the line does give.

Everything here is pure string work: no I/O, no network.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Optional

# --------------------------------------------------------------- identifiers
# A DOI registrant prefix is "10." plus 4-9 digits; the suffix may contain
# brackets (SICI-style DOIs embed "(2004)018<0101:...>2.0.CO;2"), which is why
# the suffix class only excludes whitespace, quotes and the pipe used by some
# journal HTML templates.
_DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"|]+)", re.I)
_PMID_LABEL = re.compile(r"\bPMID\s*:?\s*(\d{4,9})\b", re.I)
_PMID_URL = re.compile(
    r"(?:pubmed\.ncbi\.nlm\.nih\.gov/|ncbi\.nlm\.nih\.gov/pubmed/)(\d{4,9})\b", re.I)
_ARXIV_CTX = r"(?:\barXiv\s*:\s*|arxiv\.org/(?:abs|pdf)/)"
_ARXIV_NEW = re.compile(_ARXIV_CTX + r"(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
_ARXIV_OLD = re.compile(_ARXIV_CTX + r"([a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?", re.I)
_URL = re.compile(r"https?://\S+")
_YEAR = re.compile(r"\b(19\d{2}|20[0-2]\d)\b")

_TRAILING_PUNCT = ".,;:'\"*_`>»”’"


def _trim_doi(raw: str) -> str:
    """Cut a DOI match back to the identifier itself.

    Stops at markdown-link and HTML boundaries, drops sentence punctuation,
    and removes closing brackets that have no matching opener inside the DOI
    (the ")" of "(doi:10.1/x(20)y)" belongs to the prose, the "(20)" pair is
    part of the identifier and stays).
    """
    text = re.split(r"</|<(?:br|a|span|sup|sub|em|i|b|strong)\b|\]\(", raw.strip(), maxsplit=1, flags=re.I)[0]
    pairs = (("(", ")"), ("[", "]"), ("{", "}"), ("<", ">"))
    changed = True
    while changed:
        changed = False
        while text and text[-1] in _TRAILING_PUNCT:
            text = text[:-1]
            changed = True
        for opener, closer in pairs:
            while text.endswith(closer) and text.count(closer) > text.count(opener):
                text = text[:-1]
                changed = True
                while text and text[-1] in _TRAILING_PUNCT:
                    text = text[:-1]
    return text


# --------------------------------------------------------------- text folding
_FOLD = str.maketrans({
    "đ": "d", "Đ": "D", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ß": "ss",
    "ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "ı": "i", "þ": "th", "ð": "d",
})


def ascii_fold(text: str) -> str:
    """Strip accents and expand letters NFKD cannot decompose (Æ, Œ, ß...)."""
    folded = text.translate(_FOLD)
    return "".join(ch for ch in unicodedata.normalize("NFKD", folded) if not unicodedata.combining(ch))


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", ascii_fold(text or "").lower())


_STOPWORDS = {
    "a", "an", "the", "of", "in", "on", "for", "and", "to", "with", "by", "at",
    "from", "as", "is", "are", "its", "vs", "versus", "among", "between",
    "into", "via", "or", "do", "does",
}


def content_tokens(text: str) -> list[str]:
    """Tokens minus stopwords — the words that carry a title's identity."""
    return [tok for tok in tokens(text) if tok not in _STOPWORDS]


def find_ids(text: str) -> dict:
    """The first DOI, PMID and arXiv id mentioned in ``text``, if any."""
    found: dict = {}
    m = _DOI.search(text or "")
    if m:
        found["doi"] = _trim_doi(m.group(1))
    hits = []
    for prio, pattern in enumerate((_PMID_LABEL, _PMID_URL)):
        m = pattern.search(text or "")
        if m:
            hits.append((m.start(), prio, m.group(1)))
    if hits:
        found["pmid"] = min(hits)[2]
    hits = []
    for prio, pattern in enumerate((_ARXIV_NEW, _ARXIV_OLD)):
        m = pattern.search(text or "")
        if m:
            hits.append((m.start(), prio, m.group(1)))
    if hits:
        found["arxiv"] = min(hits)[2]
    return found


# --------------------------------------------------------------- line shaping
_HEADING = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*|__)?\s*"
    r"(references|reference list|bibliography|works cited|literature cited|sources|citations|"
    r"further reading|tài liệu tham khảo)\s*:?\s*(?:\*\*|__)?\s*:?\s*$", re.I)
_ITEM_MARKER = re.compile(r"^\s*(?:\[\d{1,3}\]|\d{1,3}[.)]|[-*•‣◦])\s+")
_JOURNAL_TAIL = re.compile(
    r"\d+\s*\(\s*\d+[A-Za-z]?\s*\)|;\s*\d+|:\s*[eE]?\d+\s*[-–]\s*\d+|"
    r"\bpp?\.?\s+\d|\bvol\.?\s*\d|\bdoi\b|\bjournal\b|\bproceedings\b|"
    r"\bconference\b|\bpress\b|\bpublisher\b|\b\d+\s*,\s*\d+\s*[-–]\s*\d+", re.I)
_AUTHOR_OPENER = re.compile(
    r"^[^\W\d_][\w'’\-]+(?:\s+[^\W\d_][\w'’\-]+){0,2}"
    r"(?:,?\s+(?:[A-Z]\.\s*){1,3}|\s+[A-Z]{1,3}\b|,\s+[A-Z]|\s+et al|,\s+[^\W\d_]+\s+[^\W\d_])", re.U)


def _drop_marker(line: str) -> str:
    return _ITEM_MARKER.sub("", line, count=1).strip()


def _plain_markdown(text: str) -> str:
    """Resolve links to "label URL" and remove emphasis asterisks.

    Underscores are left alone: payloads such as DOIs legitimately contain
    them, while single-asterisk italics are safe to unwrap.
    """
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+(?:\([^)\s]*\))?[^)\s]*)\)", r"\1 \2", text)
    text = text.replace("**", "").replace("__", "")
    return re.sub(r"(?<![\w*])\*([^\*\n]+)\*(?![\w*])", r"\1", text)


_EMPHASISED = re.compile(
    r"\*\*([^\*\n]{12,300}?)\*\*|__([^_\n]{12,300}?)__|[“\"]([^”\"\n]{12,400})[”\"]")
_AUTHOR_YEAR_MENTION = re.compile(
    r"\bet al\b|[A-Z][\w'’\-]+,?\s*\(?(?:19|20)\d{2}\b|[A-Z][\w'’\-]+ (?:and|&) [A-Z][\w'’\-]+")


def _emphasised_phrase(line: str) -> Optional[str]:
    m = _EMPHASISED.search(line or "")
    if not m:
        return None
    phrase = next(g for g in m.groups() if g).strip(" .:,")
    return phrase if len(phrase.split()) >= 3 else None


# One Vancouver-style author unit: a surname (possibly several words, or a
# particle-led name such as "van der Berg") followed by 1-4 capital initials.
_NAME_WORD = r"(?:[^\W\d_a-z][\w'’\-]*|(?:van|der|den|de|von|da|di|le|la|du|del|dos|das|ten|ter|bin|al|el)\b)"
_VANCOUVER_BLOCK = re.compile(
    rf"^\s*(?:{_NAME_WORD}(?:[ -]{_NAME_WORD}){{0,2}}\s+[A-Z]{{1,4}}"
    r"(?:,\s*|\s*\.\s+|\s+(?=(?:and\s+|&\s*)?et\s+al)))+"
    r"(?:(?:and\s+|&\s*)?et\s+al\.?\s*)?", re.U)

_NAME_STOP = {
    "and", "of", "the", "in", "for", "with", "on", "a", "an", "to", "by", "from",
    "at", "vs", "versus", "after", "among", "during", "between", "via", "under", "over",
}
_ABBREV_END = re.compile(r"(?:\bvs|\be\.g|\bi\.e|\bno|\bvol|\bpp|\bSt|\bDr|\bMr|\bMs)\.$", re.I)


def _sentences(text: str) -> list[str]:
    """Split into sentence-like pieces, re-joining continuations.

    A piece starting lower-case continues the previous sentence ("E. coli"),
    as does a piece following a known abbreviation ("vs.", "No.").
    """
    pieces: list[str] = []
    for raw in re.split(r"(?<=[.?!])\s+", text or ""):
        if pieces and (raw[:1].islower() or _ABBREV_END.search(pieces[-1])):
            pieces[-1] += " " + raw
        else:
            pieces.append(raw)
    return [p.strip() for p in pieces if p.strip()]


def _reads_like_authors(segment: str) -> bool:
    """True when a segment is a plausible author list rather than a title."""
    if " et al" in segment:
        return True
    parts = [p.strip() for p in re.split(r",|;|&|\band\b", segment) if p.strip()]
    if not parts:
        return False
    short = [p for p in parts if len(p.split()) <= 4]
    with_initials = [p for p in parts if re.search(r"(?:^|\s)[A-Z](?:\.|\b)|\b[A-Z]{2,3}$", p)]
    if len(short) >= 0.8 * len(parts) and len(with_initials) >= 0.5 * len(parts):
        return True
    # Full names, no initials: "Ken Hayashi, Koichi Yoshimura, Hiroyuki Kondo"
    return len(parts) >= 2 and all(
        2 <= len(p.split()) <= 4 and all(w[:1].isupper() and w.lower() not in _NAME_STOP for w in p.split())
        for p in parts)


def looks_like_reference(line: str) -> bool:
    """Heuristic gate: does this line look like a finished reference entry?"""
    body = _drop_marker(_plain_markdown(line or ""))
    words = body.split()
    if not 6 <= len(words) <= 120 or not _YEAR.search(body):
        return False
    author_first = bool(_AUTHOR_OPENER.match(body)) or " et al" in body
    if author_first and (
        _JOURNAL_TAIL.search(body) or re.search(r"[“\"][^”\"]{15,}[”\"]", body)
    ):
        return True
    # Journal tail missing (online-first / preprint styles): a closed
    # Vancouver author block followed by a title sentence and more follows it.
    block = _VANCOUVER_BLOCK.match(body)
    if block and block.end() < len(body) and body[:block.end()].rstrip().endswith("."):
        rest = _sentences(body[block.end():])
        if len(rest) >= 2 and len(rest[0].split()) >= 4:
            return True
    # APA-style opening: "Surname, I. I. (2020)."
    if re.match(r"^[^\W\d_][\w'’\-]+,\s+(?:[A-Z]\.\s*){1,3}.{0,200}?\(\s*(?:19|20)\d{2}[a-z]?\)\s*\.", body, re.U):
        return True
    # Agents often present papers title-first: "- **Title** (Author et al., 2017), ..."
    phrase = _emphasised_phrase(line or "")
    return bool(
        _ITEM_MARKER.match(line or "")
        and phrase
        and not _reads_like_authors(phrase)
        and _AUTHOR_YEAR_MENTION.search((line or "").replace(phrase, " "))
    )


def _group_entries(lines: list[str]) -> list[str]:
    """Join wrapped lines; marker-started entries begin new records."""
    has_markers = any(_ITEM_MARKER.match(ln) for ln in lines if ln.strip())
    entries: list[str] = []
    pending: list[str] = []
    for ln in lines:
        if not ln.strip():
            if pending and not has_markers:
                entries.append(" ".join(pending))
                pending = []
            continue
        if has_markers and _ITEM_MARKER.match(ln) and pending:
            entries.append(" ".join(pending))
            pending = []
        pending.append(ln.strip())
        if not has_markers and len(pending) == 1 and (find_ids(ln) or looks_like_reference(ln)):
            entries.append(" ".join(pending))
            pending = []
    if pending:
        entries.append(" ".join(pending))
    return [e for e in entries if len(e.split()) >= 3]


def guess_title(entry: str) -> Optional[str]:
    """Best-effort title extraction, trying the entry styles in turn."""
    emphasised = _emphasised_phrase(entry or "")
    if emphasised and not _reads_like_authors(emphasised):
        return emphasised
    text = _URL.sub(" ", _plain_markdown(entry or ""))
    text = _DOI.sub(" ", text)
    text = _PMID_LABEL.sub(" ", text)
    text = _PMID_URL.sub(" ", text)
    text = re.sub(r"\b(?:doi|PMID|PMCID|arXiv)\s*:?\s*", " ", text, flags=re.I)
    text = _drop_marker(text)

    quoted = re.search(r"[“\"]([^”\"]{12,400})[”\"]", text)
    if quoted and len(quoted.group(1).split()) >= 3:
        return quoted.group(1).strip(" .,")

    after_year = re.search(r"\(\s*(?:19|20)\d{2}[a-z]?(?:,[^)]*)?\)\s*[.,]?\s+(.+?[.?!])(?:\s|$)", text)
    if after_year and len(after_year.group(1).split()) >= 3:
        return after_year.group(1).strip(" .")

    block = _VANCOUVER_BLOCK.match(text)
    if block and block.end() < len(text):
        segs = _sentences(text[block.end():])
        # An initial inside the title ("William B. Coley and the treatment...")
        # is not a sentence end; rejoin when the next piece reads as prose
        # continuing the title (long lower-case word, no digits, not a bare
        # journal name).
        while (
            len(segs) >= 2
            and re.search(r"\b[A-Z]\.?$", segs[0])
            and len(segs[0].split()) >= 3
            and segs[1][:1].isupper()
            and not re.search(r"\d", segs[1])
            and re.search(r"\b(?!with\b|from\b)[a-z]{4,}\b", segs[1])
        ):
            segs[:2] = [segs[0].rstrip(".") + ". " + segs[1]]
        if segs and len(segs[0].split()) >= 2:
            return segs[0].strip(" .")

    for seg in _sentences(text):
        etal = re.search(r"\bet\s+al\.?\s*,\s*(.+)$", seg)
        if etal and len(etal.group(1).split()) >= 3:
            return etal.group(1).strip(" .")
        if len(seg.split()) < 3 or _reads_like_authors(seg):
            continue
        if sum(ch.isdigit() for ch in seg) > 0.2 * len(seg):
            continue
        return seg.strip(" .")
    return None


def guess_year(entry: str, title: Optional[str] = None) -> Optional[int]:
    """Publication year: parenthesised first, then Vancouver-style, then any."""
    text = _DOI.sub(" ", entry or "")
    text = _URL.sub(" ", text)
    if title:
        text = text.replace(title, " ")
    for pattern in (
        r"\(\s*((?:19|20)\d{2})[a-z]?\s*[),]",                    # (2014) / (2014,
        r"\b((?:19|20)\d{2})[a-z]?\s*[;:]",                       # 2014;160: / 2014:
        r"\b((?:19|20)\d{2})[a-z]?\b(?=\s*(?:[;:(.,]|\s+[A-Z][a-z]{2}\b|$))",
    ):
        m = re.search(pattern, text)
        if m:
            return int(m.group(1))
    m = _YEAR.search(text)
    return int(m.group(1)) if m else None


_ARTICLE_OPENERS = {
    "the", "a", "an", "in", "on", "world", "national", "american", "european",
    "international", "who", "anonymous",
}
_PROSE_OPENERS = {
    "if", "you", "we", "i", "see", "also", "for", "this", "these", "here", "note",
    "and", "or", "it", "they", "as", "to", "from", "by", "with", "consider",
    "alternatively", "another", "plus", "optionally", "additionally", "finally",
    "then", "but", "however",
}
_ID_LABEL = re.compile(r"^(?:doi|pmid|pmcid|arxiv)\s*:?\s*\d", re.I)
_SURNAME_BEFORE_MENTION = re.compile(
    r"([A-Z][\w'’\-]+)(?=(?:,\s*[A-Z][\w'’\-]+)*,?\s+et\s+al\b|,?\s*\(\d{4}\))")


def guess_first_author(entry: str) -> Optional[str]:
    """Surname of the first author, where the entry makes it recoverable."""
    emphasised = _emphasised_phrase(entry or "")
    stripped = _drop_marker(entry or "")
    if (
        emphasised
        and not _reads_like_authors(emphasised)
        and stripped.lstrip("*_“\"").startswith(emphasised[:10])
    ):
        # Title-first entry ("**Title** (Vaswu et al., 2017)"): author follows.
        rest = (entry or "").replace(emphasised, " ")
        m = re.search(
            r"([A-Z][\w'’\-]+)(?=\s+et al|,?\s*\(?(?:19|20)\d{2}\b|,?\s+(?:and|&)\s|,\s+[A-Z])", rest)
        return m.group(1) if m else None

    body = _drop_marker(_plain_markdown(entry or ""))
    if _ID_LABEL.match(body):
        return None                    # a bare "PMID: 1234" line names no author
    # Initials first ("B. I. Alzghoul, ...", "J. Smith"): surname comes after.
    initials = re.match(r"(?:[A-Z]\.\s*|[A-Z]\s+){1,3}([^\W\d_][\w'’\-]+)", body, re.U)
    if initials and initials.group(1)[:1].isupper():
        return initials.group(1)
    first = re.match(r"([^\W\d_][\w'’\-]*)", body, re.U)
    if not first:
        return None
    word = first.group(1)
    if word.lower() in _ARTICLE_OPENERS:
        return None
    if word.lower() in _PROSE_OPENERS:
        # The sentence carries a reference mid-stream; take the author there.
        m = _SURNAME_BEFORE_MENTION.search(body)
        return m.group(1) if m else None
    return word


# --------------------------------------------------------------- BibTeX input
def _bibtex_fields(body: str) -> dict:
    """Parse the ``name = value, ...`` tail of one BibTeX entry."""
    fields: dict = {}
    pos, end = 0, len(body)
    while pos < end:
        m = re.compile(r"\s*,?\s*([A-Za-z][\w\-]*)\s*=\s*").match(body, pos)
        if not m:
            break
        name, pos = m.group(1).lower(), m.end()
        if pos < end and body[pos] == "{":
            depth, scan = 0, pos
            while scan < end:
                depth += body[scan] == "{"
                depth -= body[scan] == "}"
                scan += 1
                if depth == 0:
                    break
            value, pos = body[pos + 1:scan - 1], scan
        elif pos < end and body[pos] == '"':
            close = body.find('"', pos + 1)
            close = end if close < 0 else close
            value, pos = body[pos + 1:close], close + 1
        else:
            m2 = re.compile(r"[^,}\s]+").match(body, pos)
            value, pos = (m2.group(0), m2.end()) if m2 else ("", pos + 1)
        fields[name] = re.sub(r"\s+", " ", value.replace("{", "").replace("}", "")).strip()
    return fields


def parse_bibtex(text: str, max_items: int = 200) -> list[dict]:
    """Parse BibTeX entries into the same citation dicts as free text."""
    out: list[dict] = []
    for m in re.finditer(r"@(\w+)\s*\{\s*([^,\s]*)\s*,", text or ""):
        if m.group(1).lower() in ("comment", "string", "preamble"):
            continue
        depth, scan = 1, m.end()
        while scan < len(text) and depth:
            depth += text[scan] == "{"
            depth -= text[scan] == "}"
            scan += 1
        fields = _bibtex_fields(text[m.end():scan - 1])

        authors = [a.strip() for a in re.split(r"\s+and\s+", fields.get("author", "")) if a.strip()]
        first_author = None
        if authors:
            head = authors[0]
            first_author = head.split(",")[0].strip() if "," in head else head.split()[-1]

        cit = {
            "label": f"[{m.group(2)}]" if m.group(2) else f"#{len(out) + 1}",
            "raw": (
                f"{fields.get('author', '')} ({fields.get('year', '')}). {fields.get('title', '')}. "
                f"{fields.get('journal') or fields.get('booktitle') or fields.get('publisher') or ''}"
            ).strip()[:600],
        }
        if fields.get("doi"):
            cit["doi"] = _trim_doi(re.sub(r"^https?://(dx\.)?doi\.org/", "", fields["doi"], flags=re.I))
        if fields.get("pmid"):
            digits = re.sub(r"\D", "", fields["pmid"])
            if digits:
                cit["pmid"] = digits
        eprint = fields.get("eprint") or ""
        if eprint and (
            "arxiv" in (fields.get("archiveprefix", "") + fields.get("eprinttype", "")).lower()
            or re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", eprint)
        ):
            cit["arxiv"] = re.sub(r"v\d+$", "", eprint)
        if fields.get("title"):
            cit["title"] = fields["title"]
        if re.fullmatch(r"(?:19|20)\d{2}", fields.get("year", "")):
            cit["year"] = int(fields["year"])
        if first_author:
            cit["first_author"] = first_author
        if cit.get("title") or any(k in cit for k in ("doi", "pmid", "arxiv")):
            out.append(cit)
        if len(out) >= max_items:
            break
    return out


# --------------------------------------------------------------- entry points
def extract_citations(text: str, max_items: int = 40) -> list[dict]:
    """Find citations in ``text``: References sections first, then loose lines.

    Each result is ``{label, raw, doi?, pmid?, arxiv?, title?, year?,
    first_author?}``; identical repeats (same id/title/year/author) collapse
    to one check, and at most ``max_items`` entries are returned.
    """
    lines = (text or "").splitlines()
    raw_entries: list[str] = []
    in_reference_span: set[int] = set()

    idx = 0
    while idx < len(lines):
        if _HEADING.match(lines[idx]):
            j = idx + 1
            block: list[str] = []
            while j < len(lines) and not re.match(r"^\s*#{1,6}\s|^\s*(?:---|\*\*\*|___)\s*$", lines[j]):
                block.append(lines[j])
                j += 1
            raw_entries.extend(_group_entries(block))
            in_reference_span.update(range(idx, j))
            idx = j
        else:
            idx += 1

    for pos, line in enumerate(lines):
        if pos in in_reference_span or not line.strip():
            continue
        if find_ids(line) or looks_like_reference(line):
            raw_entries.append(line.strip())

    out: list[dict] = []
    seen: set[str] = set()
    for raw in raw_entries:
        cit: dict = {"raw": raw[:600]}
        cit.update(find_ids(raw))
        numbered = re.match(r"^\s*\[(\d{1,3})\]|^\s*(\d{1,3})[.)]\s", raw)
        if numbered:
            cit["label"] = f"[{numbered.group(1) or numbered.group(2)}]"
        title = guess_title(raw)
        if title:
            cit["title"] = title
        year = guess_year(raw, title)
        if year:
            cit["year"] = year
        author = guess_first_author(raw)
        if author:
            cit["first_author"] = author
        if not (cit.get("doi") or cit.get("pmid") or cit.get("arxiv") or title):
            continue
        primary = cit.get("doi") or cit.get("pmid") or cit.get("arxiv") or ""
        fingerprint = "|".join([
            primary,
            " ".join(tokens(title or "")[:12]),
            str(year or ""),
            author or "",
        ]).lower()
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        out.append(cit)
        if len(out) >= max_items:
            break
    for number, cit in enumerate(out, 1):
        cit.setdefault("label", f"#{number}")
    return out
