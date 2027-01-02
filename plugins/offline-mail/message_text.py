"""Turning stored mail bytes into readable headers, body text and listings.

Headers are first read with the undecoded ``compat32`` policy so that odd
encodings (encoded words naming an unknown charset, raw 8-bit bytes with no
charset label at all) can be repaired here instead of aborting the read.
Bodies are read with the full default policy, which understands MIME parts
and transfer encodings.  Nothing in this module touches the filesystem.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from email.header import Header, decode_header
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any

from .archive_store import ArchiveLookupError, folded_text

SNIPPET_WIDTH = 240
_BRACKETED_OR_WORD = re.compile(r'"([^"]+)"|(\S+)')
_WHITESPACE_RUN = re.compile(r"[ \t\r\f\v]+")
_EXCESS_BLANK_LINES = re.compile(r"\n{3,}")
_DAY_SHAPE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Maildir flag letters and the words a mail client would use for them.
FLAG_WORDS = {
    "D": "draft",
    "F": "flagged",
    "P": "passed",
    "R": "replied",
    "S": "seen",
    "T": "trashed",
}


# --- header decoding ----------------------------------------------------------


def collapse_whitespace(text: str) -> str:
    single_line = text.replace("\r", " ").replace("\n", " ")
    return _WHITESPACE_RUN.sub(" ", single_line).strip()


def _decode_bytes(chunk: bytes, charset) -> str:
    attempts: list[str] = []
    if charset:
        label = str(charset).strip()
        if label and label.lower() != "unknown-8bit":
            attempts.append(label)
    attempts.extend(["utf-8", "cp1252"])
    for codec in attempts:
        try:
            return chunk.decode(codec)
        except (LookupError, UnicodeDecodeError, ValueError):
            continue
    return chunk.decode("latin-1")


def _repair_surrogates(text: str) -> str:
    """Recover text the parser stored as lone-surrogate bytes, if present."""
    if not any(0xDC80 <= ord(char) <= 0xDCFF for char in text):
        return text
    try:
        raw = text.encode("ascii", "surrogateescape")
    except UnicodeEncodeError:
        return text
    for codec in ("utf-8", "cp1252"):
        try:
            return raw.decode(codec)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def _join_decoded_pieces(pairs) -> str:
    pieces = []
    for chunk, charset in pairs:
        if isinstance(chunk, str):
            pieces.append(_repair_surrogates(chunk))
        elif isinstance(chunk, (bytes, bytearray)):
            pieces.append(_decode_bytes(bytes(chunk), charset))
        else:
            pieces.append(_repair_surrogates(str(chunk)))
    return "".join(pieces)


def decode_header_value(value: Any) -> str:
    """Best-effort text for a header value in whatever form the parser gave."""
    if value is None:
        return ""
    if isinstance(value, Header):
        try:
            return _join_decoded_pieces(decode_header(value))
        except Exception:
            return _repair_surrogates(str(value))
    if isinstance(value, (bytes, bytearray)):
        return _decode_bytes(bytes(value), None)
    text = value if isinstance(value, str) else str(value)
    if "=?" in text:
        try:
            return _join_decoded_pieces(decode_header(text))
        except Exception:
            return _repair_surrogates(text)
    return _repair_surrogates(text)


def header_text(message, name: str) -> str:
    try:
        value = message.get(name)
    except Exception:
        return ""
    if value is None:
        return ""
    return collapse_whitespace(decode_header_value(value))


def address_header(message, name: str) -> str:
    """An address header shown as ``Display Name <addr>`` entries."""
    try:
        value = message.get(name)
    except Exception:
        return ""
    if value is None:
        return ""
    if isinstance(value, str):
        # Split on the still-encoded text first: decoding a display name
        # first could introduce a comma that looks like an entry separator.
        raw = collapse_whitespace(value)
        already_decoded = False
    else:
        raw = collapse_whitespace(decode_header_value(value))
        already_decoded = True
    if not raw:
        return ""
    try:
        pairs = getaddresses([raw])
    except Exception:
        return _repair_surrogates(raw)
    shown = []
    for display, address in pairs:
        clean_display = (
            _repair_surrogates(display) if already_decoded else decode_header_value(display)
        ).strip()
        clean_address = _repair_surrogates(address).strip()
        if clean_display and clean_address:
            shown.append(f"{clean_display} <{clean_address}>")
        elif clean_address:
            shown.append(clean_address)
        elif clean_display:
            shown.append(clean_display)
    return ", ".join(shown) or _repair_surrogates(raw)


def message_date(message) -> datetime | None:
    raw = header_text(message, "Date")
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def gmail_labels(message) -> list[str]:
    raw = header_text(message, "X-Gmail-Labels")
    if not raw:
        return []
    return [piece.strip() for piece in raw.split(",") if piece.strip()]


def flag_words(flags: str | None) -> list[str] | None:
    if flags is None:
        return None
    return [FLAG_WORDS[letter] for letter in flags if letter in FLAG_WORDS]


# --- body rendering -----------------------------------------------------------


def tidy_text(text: str) -> str:
    normalised = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [_WHITESPACE_RUN.sub(" ", line).strip() for line in normalised.split("\n")]
    return _EXCESS_BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


class _HtmlToText(HTMLParser):
    _SKIPPED_TAGS = {"script", "style", "head", "title"}
    _BLOCK_TAGS = {
        "p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6",
        "blockquote", "pre", "table", "hr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._pieces: list[str] = []
        self._hidden_depth = 0

    def handle_starttag(self, tag, attrs):
        lowered = tag.lower()
        if lowered in self._SKIPPED_TAGS:
            self._hidden_depth += 1
        elif lowered in self._BLOCK_TAGS:
            self._pieces.append("\n")
        if lowered == "li":
            self._pieces.append("- ")

    def handle_endtag(self, tag):
        lowered = tag.lower()
        if lowered in self._SKIPPED_TAGS:
            self._hidden_depth = max(0, self._hidden_depth - 1)
        elif lowered in self._BLOCK_TAGS:
            self._pieces.append("\n")

    def handle_data(self, data):
        if not self._hidden_depth:
            self._pieces.append(data)


def html_to_text(markup: str) -> str:
    extractor = _HtmlToText()
    try:
        extractor.feed(markup)
        extractor.close()
    except Exception:
        pass
    return tidy_text("".join(extractor._pieces))


def _part_as_text(part) -> str:
    try:
        content = part.get_content()
        if isinstance(content, str):
            return content
    except Exception:
        pass
    payload = part.get_payload(decode=True) or b""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def extract_body(message: EmailMessage) -> tuple[str, Any]:
    """Readable text plus the MIME part it came from (plain preferred)."""
    try:
        part = message.get_body(preferencelist=("plain", "html"))
    except Exception:
        part = None
    if part is None:
        if message.is_multipart() or message.get_content_maintype() != "text":
            return "", None
        part = message
    rendered = _part_as_text(part)
    if part.get_content_subtype() == "html":
        return html_to_text(rendered), part
    return tidy_text(rendered), part


def list_attachments(message: EmailMessage, body_part) -> list[dict]:
    """Every non-body part as ``filename``/``type``/``bytes`` entries.

    A second text rendering of the body (the HTML twin of a plain-text part)
    carries no file name and no attachment disposition, so it is not listed;
    genuinely unnamed binary parts still are, with an empty file name.
    """
    found = []
    for part in message.walk():
        if part is body_part or part.is_multipart():
            continue
        try:
            filename = part.get_filename()
            disposition = part.get_content_disposition()
        except Exception:
            filename, disposition = None, None
        if (
            not filename
            and disposition != "attachment"
            and part.get_content_maintype() == "text"
        ):
            continue
        try:
            size: int | None = len(part.get_payload(decode=True) or b"")
        except Exception:
            size = None
        found.append(
            {
                "filename": filename or "",
                "type": part.get_content_type(),
                "bytes": size,
            }
        )
    return found


# --- matching helpers -----------------------------------------------------------


def query_terms(query: str) -> list[str]:
    terms = []
    for quoted, bare in _BRACKETED_OR_WORD.findall(query):
        candidate = quoted or bare
        if candidate.strip():
            terms.append(folded_text(candidate))
    return terms


def parse_day(value: str | None, label: str) -> date | None:
    if value is None:
        return None
    if not _DAY_SHAPE.match(value):
        raise ArchiveLookupError(f"{label} must be a date written YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ArchiveLookupError(f"{label} must be a real date written YYYY-MM-DD") from None


def make_snippet(body: str, terms: list[str]) -> str:
    flat = _WHITESPACE_RUN.sub(" ", body.replace("\n", " ")).strip()
    if not flat:
        return ""
    folded = folded_text(flat)
    positions = [folded.find(term) for term in terms]
    found_at = min((pos for pos in positions if pos != -1), default=-1)
    # Folding can change string length (expanding ligatures, for instance);
    # when the folded offset no longer lines up, quote from the start.
    if found_at == -1 or len(folded) != len(flat):
        found_at = 0
    start = max(0, found_at - SNIPPET_WIDTH // 3)
    piece = flat[start : start + SNIPPET_WIDTH]
    prefix = "…" if start else ""
    suffix = "…" if start + SNIPPET_WIDTH < len(flat) else ""
    return f"{prefix}{piece}{suffix}"


__all__ = [
    "SNIPPET_WIDTH",
    "address_header",
    "decode_header_value",
    "extract_body",
    "flag_words",
    "gmail_labels",
    "header_text",
    "html_to_text",
    "list_attachments",
    "make_snippet",
    "message_date",
    "parse_day",
    "query_terms",
    "tidy_text",
]
