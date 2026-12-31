"""Feed fetching, parsing, normalisation and priority scoring for finance-news.

Stdlib only. Nothing in this module imports Eva's SDK: ``__init__.py`` adapts these
functions to the plugin's tools and CLI. Every network fetch is a public RSS/Atom/RDF
feed read straight from its host with a small, explicit set of guards:

* only ``http``/``https`` URLs on ports 80/443, with no credentials in the URL;
* the host must resolve to public addresses only (no loopback, RFC1918, link-local or
  other non-global ranges), re-checked on every redirect;
* at most 5 redirects, at most 2 MB per body (compressed or decompressed), 20 s timeout;
* at most 2 gzip layers, bounded while decompressing so a compression bomb cannot grow.

Nothing here writes files or telemetry.
"""

from __future__ import annotations

import gzip
import hashlib
import html
import io
import ipaddress
import re
import socket
import unicodedata
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

#: Sent on every feed request. SEC asks for an identifying User-Agent with contact.
USER_AGENT = (
    "EvaFinanceNews/0.1 (finance-news Eva plugin; "
    "+https://github.com/AkitaLabsInc/eva-market)"
)

#: Hard response limits (bytes). Compressed and decompressed bodies share the cap.
MAX_BYTES = 2_000_000
MAX_COMPRESSED_BYTES = 2_000_000
MAX_GZIP_LAYERS = 2
MAX_REDIRECTS = 5
FETCH_TIMEOUT = 20.0

#: Kinds a registered source may have. The first five count as the official tier.
SOURCE_KINDS = ("fed", "sec", "treasury", "bls", "bea", "user")
OFFICIAL_KINDS = frozenset(("fed", "sec", "treasury", "bls", "bea"))

#: Breaking-news terms looked for in an item's *title* (whole word, case-insensitive).
BREAKING_TERMS = (
    "rate cut",
    "rate hike",
    "emergency",
    "bankruptcy",
    "halted",
    "default",
    "ipo",
    "acquisition",
    "merger",
    "earnings",
    "guidance",
    "tariff",
    "sanctions",
    "cpi",
    "payrolls",
    "inflation",
)

#: Priority score at which an item becomes ``high``.
HIGH_PRIORITY_SCORE = 3
#: Source tier: official central bank, securities regulator or statistics agency.
OFFICIAL_SCORE = 2
#: Watchlist hit (any one or more watch terms).
WATCH_SCORE = 2
#: Breaking keyword in the title (any one or more).
BREAKING_SCORE = 1

#: Query parameters removed when canonicalising a link for dedupe.
TRACKING_PARAMS = frozenset(
    (
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "igshid",
    )
)

#: Curated official feeds, verified live on 2026-12-31 from this host. Treasury's old
#: RSS endpoint answered 404 and is deliberately absent; see README.md.
DEFAULT_SOURCES = (
    {
        "url": "https://www.federalreserve.gov/feeds/press_monetary.xml",
        "name": "Federal Reserve - Monetary Policy",
        "kind": "fed",
        "enabled": True,
    },
    {
        "url": "https://www.sec.gov/news/pressreleases.rss",
        "name": "SEC - Press Releases",
        "kind": "sec",
        "enabled": True,
    },
    {
        "url": "https://www.bls.gov/feed/bls_latest.rss",
        "name": "BLS - Latest Economic Indicators",
        "kind": "bls",
        "enabled": True,
    },
    {
        "url": "https://www.bea.gov/rss/news.xml",
        "name": "BEA - News Releases",
        "kind": "bea",
        "enabled": True,
    },
    {
        "url": "https://www.federalreserve.gov/feeds/press_all.xml",
        "name": "Federal Reserve - All Press Releases",
        "kind": "fed",
        "enabled": False,
    },
    {
        "url": "https://www.sec.gov/rss/litigation/litreleases.xml",
        "name": "SEC - Litigation Releases",
        "kind": "sec",
        "enabled": False,
    },
)


class FeedError(Exception):
    """A feed could not be fetched or understood. The message is safe to show a user."""


# ── time helpers ───────────────────────────────────────────────────────────────


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(moment: datetime) -> str:
    """Second-precision UTC ISO 8601, e.g. ``2026-12-31T21:00:00Z``."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (
        moment.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def iso_utc_us(moment: datetime) -> str:
    """Microsecond-precision UTC ISO 8601, used for ``first_seen`` and poll cursors."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def parse_cursor(raw: str) -> datetime | None:
    """Parse an ISO 8601 cursor into an aware UTC datetime; None when blank.

    Raises ``ValueError`` for text that is not an ISO date or date-time.
    """
    text = str(raw or "").strip()
    if not text:
        return None
    candidate = text
    if candidate.endswith(("Z", "z")):
        candidate = candidate[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError("since_cursor must be an ISO 8601 date or date-time.") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def parse_entry_date(value: object) -> datetime | None:
    """Parse an RFC 822 or ISO 8601 entry date; None when the value is not a date."""
    if isinstance(value, datetime):
        moment = value
    else:
        text = " ".join(str(value or "").split())
        if not text:
            return None
        moment = None
        try:
            moment = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            moment = None
        if moment is None:
            candidate = text
            if candidate.endswith(("Z", "z")):
                candidate = candidate[:-1] + "+00:00"
            try:
                moment = datetime.fromisoformat(candidate)
            except ValueError:
                match = re.search(
                    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?"
                    r"(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?",
                    text,
                )
                if match:
                    candidate = match.group(0)
                    if candidate.endswith(("Z", "z")):
                        candidate = candidate[:-1] + "+00:00"
                    try:
                        moment = datetime.fromisoformat(candidate)
                    except ValueError:
                        moment = None
        if moment is None:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    try:
        return moment.astimezone(timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


# ── text helpers ───────────────────────────────────────────────────────────────


class _TextExtractor(HTMLParser):
    """Collect visible text from a fragment of HTML, breaking words at block tags."""

    BLOCK = frozenset(
        (
            "address",
            "article",
            "aside",
            "blockquote",
            "br",
            "dd",
            "div",
            "dl",
            "dt",
            "figcaption",
            "figure",
            "footer",
            "form",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "header",
            "hr",
            "li",
            "main",
            "nav",
            "ol",
            "p",
            "pre",
            "section",
            "table",
            "tbody",
            "td",
            "tfoot",
            "th",
            "thead",
            "tr",
            "ul",
        )
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):  # noqa: ANN001 - HTMLParser signature
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append(" ")

    def handle_startendtag(self, tag, attrs):  # noqa: ANN001
        if tag in self.BLOCK:
            self.parts.append(" ")

    def handle_endtag(self, tag):  # noqa: ANN001
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK:
            self.parts.append(" ")

    def handle_data(self, data):  # noqa: ANN001
        if not self._skip:
            self.parts.append(data)


def strip_html(value: object) -> str:
    """Strip tags and entities from a feed snippet and collapse whitespace."""
    raw = str(value or "")
    if not raw:
        return ""
    if "<" in raw or "&" in raw:
        parser = _TextExtractor()
        try:
            parser.feed(raw)
            parser.close()
            raw = "".join(parser.parts)
        except Exception:
            raw = re.sub(r"<[^>]*>", " ", raw)
            raw = html.unescape(raw)
    raw = raw.replace("\xa0", " ").replace("\u200b", "").replace("\ufeff", "")
    return " ".join(raw.split())


def truncate(text: str, limit: int) -> str:
    """Cut *text* to at most *limit* characters, marking a cut with an ellipsis."""
    text = str(text or "")
    limit = int(limit)
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit == 1:
        return "…"
    return text[: limit - 1].rstrip() + "…"


def clean_summary(value: object, limit: int) -> str:
    return truncate(strip_html(value), limit)


# ── canonicalisation and identity ──────────────────────────────────────────────


def canonical_link(raw: object) -> str:
    """Canonical form of a link for dedupe: ``https`` scheme, lower-case host, no
    ``www.``, no tracking parameters, no fragment, no trailing slash, sorted query."""
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        parsed = urlparse(text)
    except ValueError:
        return text
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return text
    host = parsed.hostname.lower()
    if host.startswith("www."):
        host = host[4:]
    try:
        port = parsed.port
    except ValueError:
        port = None
    netloc = host
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"
    path = parsed.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in TRACKING_PARAMS
    ]
    query.sort()
    # http and https name the same resource for dedupe purposes.
    return urlunparse(("https", netloc, path, "", urlencode(query, doseq=True), ""))


def normalise_title(title: object) -> str:
    """Case-folded title with punctuation collapsed to single spaces (dedupe key)."""
    text = unicodedata.normalize("NFKC", str(title or "")).casefold()
    cleaned = "".join(ch if ch.isalnum() else " " for ch in text)
    return " ".join(cleaned.split())


def item_id(link: object, title: object) -> str:
    """Stable SHA-256 item id: the canonical link, else the normalised title."""
    canonical = canonical_link(link)
    if not canonical:
        key = normalise_title(title)
        if not key:
            return ""
        canonical = "title:" + key
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ── term matching and priority ─────────────────────────────────────────────────


def _term_pattern(term: str) -> re.Pattern[str] | None:
    words = [word for word in str(term or "").split() if word]
    if not words:
        return None
    body = r"\s+".join(re.escape(word) for word in words)
    # Whole word, case-insensitive; a trailing plural s/es counts as the same word so
    # "tariff" finds "tariffs" and "rate cut" finds "rate cuts".
    return re.compile(r"(?<!\w)" + body + r"(?:s|es)?(?!\w)", re.IGNORECASE)


def find_terms(text: object, terms: object) -> list[str]:
    """Terms from *terms* that match *text* as whole words, in the order given."""
    haystack = str(text or "")
    found: list[str] = []
    for term in terms or ():
        pattern = _term_pattern(str(term))
        if pattern is not None and pattern.search(haystack) and term not in found:
            found.append(term)
    return found


def score_item(item: dict, watch_terms: object = ()) -> dict:
    """Transparent priority score for one item.

    +2 official source (kind fed/sec/treasury/bls/bea), +2 any watchlist hit in
    title+summary, +1 any breaking keyword in the title. ``high`` at 3 or more.
    """
    score = 0
    kind = str(item.get("source_kind") or "").strip().lower()
    if kind in OFFICIAL_KINDS:
        score += OFFICIAL_SCORE
    text = f"{item.get('title', '')} {item.get('summary', '')}"
    matched = find_terms(text, watch_terms)
    if matched:
        score += WATCH_SCORE
    breaking = find_terms(str(item.get("title") or ""), BREAKING_TERMS)
    if breaking:
        score += BREAKING_SCORE
    return {
        "score": score,
        "matched_watch": matched,
        "breaking": breaking,
        "priority": "high" if score >= HIGH_PRIORITY_SCORE else "normal",
    }


def public_item(item: dict, watch_terms: object = ()) -> dict:
    """The public shape returned by every read tool."""
    scored = score_item(item, watch_terms)
    return {
        "id": item.get("id", ""),
        "title": item.get("title", ""),
        "link": item.get("link", ""),
        "source": item.get("source", ""),
        "source_kind": item.get("source_kind", "user"),
        "published": item.get("published", ""),
        "summary": item.get("summary", ""),
        "matched_watch": scored["matched_watch"],
        "priority": scored["priority"],
    }


# ── URL / network guards ───────────────────────────────────────────────────────


def validate_feed_url(raw: object) -> str:
    """Return the URL when it is a public HTTP(S) feed URL, else raise ValueError."""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("Feed URL is required.")
    try:
        parsed = urlparse(text)
    except ValueError as exc:
        raise ValueError("Use a public HTTP(S) feed URL.") from exc
    if parsed.scheme not in ("http", "https") or parsed.username is not None or parsed.password is not None:
        raise ValueError("Use a public HTTP(S) feed URL without credentials.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Feed URLs must use a standard HTTP or HTTPS port.") from exc
    if port and port not in (80, 443):
        raise ValueError("Feed URLs must use a standard HTTP or HTTPS port.")
    hostname = parsed.hostname or ""
    host = hostname.lower()
    if not host:
        raise ValueError("Feed host must be public.")
    if host.endswith((".local", ".internal", ".localhost")) or host in ("localhost", "local"):
        raise ValueError("Private feed hosts are blocked.")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not literal.is_global:
            raise ValueError("Private feed hosts are blocked.")
    elif "." not in hostname:
        raise ValueError("Feed host must be public.")
    return parsed.geturl()


def resolve_public(hostname: str) -> None:
    """Refuse a host that resolves to any non-public address (or does not resolve)."""
    host = (hostname or "").strip().lower()
    if not host:
        raise ValueError("Feed host must be public.")
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("Feed host could not be resolved.") from exc
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0]).split("%", 1)[0]
        addresses.append(address)
    if not addresses:
        raise ValueError("Feed host could not be resolved.")
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise ValueError("Feed host must resolve to a public address.") from exc
        if not ip.is_global:
            raise ValueError("Feed host must resolve to a public address.")


class SafeRedirectHandler(HTTPRedirectHandler):
    """Follow a bounded number of redirects, re-validating every new target."""

    def __init__(self) -> None:
        super().__init__()
        self.hops = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        self.hops += 1
        if self.hops > MAX_REDIRECTS:
            raise FeedError("The feed redirects too many times.")
        target = validate_feed_url(urljoin(req.full_url, str(newurl)))
        resolve_public(urlparse(target).hostname or "")
        # Never copy Host (or body headers): urllib derives Host from the new URL, and
        # forwarding the old one makes cross-host redirects (BEA -> apps.bea.gov) loop.
        forwarded = {
            key: value
            for key, value in req.header_items()
            if key.lower() not in ("host", "content-length", "content-type")
        }
        return Request(target, headers=forwarded, unverifiable=True)


def _declares_gzip(headers: object) -> bool:
    value = ""
    try:
        value = str(headers.get("Content-Encoding") or "")  # type: ignore[union-attr]
    except Exception:
        value = ""
    return any(part.strip().lower() == "gzip" for part in value.split(","))


def decode_body(body: bytes, declared_gzip: bool = False) -> bytes:
    """Undo up to MAX_GZIP_LAYERS gzip layers, bounded to MAX_BYTES, and enforce the cap."""
    data = bytes(body or b"")
    layers = 0
    while layers < MAX_GZIP_LAYERS and ((layers == 0 and declared_gzip) or data[:2] == b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                data = stream.read(MAX_BYTES + 1)
        except (OSError, EOFError, zlib.error) as exc:
            raise FeedError("The feed declared gzip but the body is not valid gzip.") from exc
        layers += 1
        if len(data) > MAX_BYTES:
            raise FeedError("Feed exceeds 2 MB.")
    if data[:2] == b"\x1f\x8b":
        raise FeedError("The feed uses more compression layers than this plugin undoes.")
    if len(data) > MAX_BYTES:
        raise FeedError("Feed exceeds 2 MB.")
    return data


def fetch_feed_bytes(url: str, timeout: float = FETCH_TIMEOUT) -> bytes:
    """Download one public feed body with the guards described in the module docstring."""
    target = validate_feed_url(url)
    resolve_public(urlparse(target).hostname or "")
    request = Request(
        target,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.1",
        },
    )
    opener = build_opener(SafeRedirectHandler())
    try:
        with opener.open(request, timeout=timeout) as response:
            status = getattr(response, "status", None)
            if status is not None and int(status) != 200:
                raise FeedError(f"The feed answered HTTP {int(status)}.")
            compressed = response.read(MAX_COMPRESSED_BYTES + 1)
            if len(compressed) > MAX_COMPRESSED_BYTES:
                raise FeedError("Feed exceeds 2 MB.")
            declared = _declares_gzip(getattr(response, "headers", None))
    except HTTPError as exc:
        raise FeedError(f"The feed answered HTTP {exc.code}.") from exc
    except URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise FeedError("The feed timed out.") from exc
        raise FeedError("The feed host could not be reached.") from exc
    except FeedError:
        raise
    except (TimeoutError, socket.timeout) as exc:
        raise FeedError("The feed timed out.") from exc
    except (OSError, ValueError, HTTPException) as exc:
        raise FeedError(str(exc).strip() or "The feed could not be fetched.") from exc
    return decode_body(compressed, declared)


# ── feed parsing ───────────────────────────────────────────────────────────────

_XML_ILLEGAL = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _local(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1].lower()


def _child(element: ET.Element, *names: str) -> ET.Element | None:
    wanted = set(names)
    for child in element:
        if isinstance(child.tag, str) and _local(child.tag) in wanted:
            return child
    return None


def _children(element: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in element if isinstance(child.tag, str) and _local(child.tag) == name]


def _text(element: ET.Element | None) -> str:
    if element is None:
        return ""
    return "".join(element.itertext()).strip()


def _entry_link(entry: ET.Element, is_atom: bool) -> str:
    if is_atom:
        fallback = ""
        for child in entry:
            if _local(child.tag) != "link":
                continue
            href = str(child.get("href") or "").strip()
            if href:
                rel = str(child.get("rel") or "").strip().lower()
                if rel in ("", "alternate"):
                    return href
                if not fallback:
                    fallback = href
            else:
                text = _text(child)
                if text and not fallback:
                    fallback = text
        if fallback:
            return fallback
    link_el = _child(entry, "link")
    value = _text(link_el)
    if value:
        return value
    for child in entry:
        if _local(child.tag) == "link":
            href = str(child.get("href") or "").strip()
            if href:
                return href
    guid = _text(_child(entry, "guid"))
    if guid.startswith(("http://", "https://")):
        return guid
    return ""


def _entry_summary(entry: ET.Element, is_atom: bool) -> str:
    names = (
        ("summary", "content", "description", "encoded")
        if is_atom
        else ("description", "encoded", "summary", "content")
    )
    for name in names:
        element = _child(entry, name)
        if element is None:
            continue
        text = strip_html(_text(element))
        if text:
            return text
    return ""


def _entry_date(entry: ET.Element, is_atom: bool) -> datetime | None:
    names = (
        ("published", "updated", "pubdate", "date", "issued", "created")
        if is_atom
        else ("pubdate", "published", "updated", "date", "issued", "created")
    )
    for name in names:
        for child in entry:
            if _local(child.tag) != name:
                continue
            moment = parse_entry_date(_text(child))
            if moment is not None:
                return moment
    return None


def parse_feed(body: bytes | str, fetched_at: datetime | None = None) -> list[dict]:
    """Parse RSS 2.0, Atom or RDF (RSS 1.0) into entry dicts.

    Tolerant of BOMs, illegal control bytes, namespaces and stray markup; raises
    ``FeedError`` (never a parser exception) when the body is not a feed. Entries keep
    feed order; entries with neither title nor link are skipped. A missing or
    unreadable date falls back to *fetched_at* (or now).
    """
    fallback = fetched_at or utcnow()
    if fallback.tzinfo is None:
        fallback = fallback.replace(tzinfo=timezone.utc)
    fallback = fallback.astimezone(timezone.utc)
    raw = body.encode("utf-8") if isinstance(body, str) else bytes(body or b"")
    raw = raw.lstrip(b"\xef\xbb\xbf")
    raw = _XML_ILLEGAL.sub(b"", raw)
    if not raw.strip():
        raise FeedError("The feed returned no data.")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise FeedError("The feed is not valid RSS, Atom or RDF XML.") from exc

    root_name = _local(root.tag)
    is_atom = root_name == "feed"
    entries: list[ET.Element] = []
    if root_name == "rss":
        channel = _child(root, "channel")
        if channel is not None:
            entries = _children(channel, "item")
    elif is_atom:
        entries = _children(root, "entry")
    elif root_name == "rdf":
        seen: set[int] = set()
        channel = _child(root, "channel")
        groups = [_children(channel, "item")] if channel is not None else []
        groups.append(_children(root, "item"))
        for group in groups:
            for element in group:
                if id(element) not in seen:
                    seen.add(id(element))
                    entries.append(element)
    else:
        entries = [
            element
            for element in root.iter()
            if element is not root and _local(element.tag) in ("item", "entry")
        ]
    if not entries:
        # Valid XML but no items: an empty feed is not an error.
        return []

    items: list[dict] = []
    for entry in entries:
        title = strip_html(_text(_child(entry, "title")))
        link = _entry_link(entry, is_atom)
        summary = _entry_summary(entry, is_atom)
        published = _entry_date(entry, is_atom) or fallback
        if not title and not link:
            continue
        if not title:
            title = "(untitled)"
        items.append(
            {
                "title": title,
                "link": link,
                "summary": summary,
                "published": published,
            }
        )
    return items


def fetch_entries(
    url: str,
    *,
    max_items: int = 50,
    summary_chars: int = 400,
    now: datetime | None = None,
    timeout: float = FETCH_TIMEOUT,
) -> list[dict]:
    """Fetch one feed and return its newest entries, summaries cleaned and capped."""
    moment = now or utcnow()
    body = fetch_feed_bytes(url, timeout=timeout)
    entries = parse_feed(body, fetched_at=moment)
    limit = max(1, int(max_items))
    chars = max(20, int(summary_chars))
    for entry in entries:
        entry["summary"] = clean_summary(entry.get("summary"), chars)
    entries.sort(key=lambda entry: entry["published"], reverse=True)
    return entries[:limit]
