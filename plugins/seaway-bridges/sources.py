"""Group catalogue, HTML parsing and status normalisation for the seaway-bridges plugin.

The official St. Lawrence Seaway bridge-status pages are HTML only — there is no JSON API.
Two markups are served today:

- **Legacy table layout** (``detailsnai`` and ``detailsmai`` pages): each bridge sits in a
  ``table#grey_box`` row with a ``span.lgtextblack`` name, a ``span#status`` status, an
  optional ``img`` colour signal (green / yellow / red) and an optional
  ``span.lgtextblack10`` "Next Arrival" line.
- **Card layout** (the Salaberry / Beauharnois / Suroît ``detailsmai2`` page): each bridge is
  a ``div.bridge-item`` with an ``h3`` name, ``h1.status-title`` status and one or more
  ``p.item-data`` lift forecasts.

Planned closures appear as ``div.closuretext`` blocks whose anchors point at
``/bridgestatus/detailsclosure/<id>``. The detail pages behind those links are not fetched.

A page that yields no bridge entries is treated as a parse failure (the markup probably
changed) rather than as an empty, healthy result.
"""

from __future__ import annotations

import re
import unicodedata
import urllib.parse
from html.parser import HTMLParser
from typing import Any, Mapping

BASE_URL = "https://seaway-greatlakes.com"
SITE_HOSTS = frozenset({"seaway-greatlakes.com", "www.seaway-greatlakes.com"})

GROUP_ORDER: tuple[str, ...] = (
    "st-catharines-thorold",
    "port-colborne",
    "salaberry-beauharnois-suroit",
    "montreal-south-shore",
    "kahnawake",
)

GROUPS: dict[str, dict[str, str]] = {
    "st-catharines-thorold": {
        "group": "st-catharines-thorold",
        "label": "St. Catharines / Thorold",
        "key": "BridgeSCT",
        "url": f"{BASE_URL}/bridgestatus/detailsnai?key=BridgeSCT",
        "layout": "table",
    },
    "port-colborne": {
        "group": "port-colborne",
        "label": "Port Colborne",
        "key": "BridgePC",
        "url": f"{BASE_URL}/bridgestatus/detailsnai?key=BridgePC",
        "layout": "table",
    },
    "salaberry-beauharnois-suroit": {
        "group": "salaberry-beauharnois-suroit",
        "label": "Salaberry / Beauharnois / Suroît",
        "key": "BridgeSBS",
        "url": f"{BASE_URL}/bridgestatus/detailsmai2?key=BridgeSBS",
        "layout": "card",
    },
    "montreal-south-shore": {
        "group": "montreal-south-shore",
        "label": "Montreal South Shore",
        "key": "BridgeM",
        "url": f"{BASE_URL}/bridgestatus/detailsmai?key=BridgeM",
        "layout": "table",
    },
    "kahnawake": {
        "group": "kahnawake",
        "label": "Kahnawake",
        "key": "BridgeK",
        "url": f"{BASE_URL}/bridgestatus/detailsmai?key=BridgeK",
        "layout": "table",
    },
}

# Accepted spellings for each group (folded via _fold, so case, accents, punctuation,
# "&", "/" and spacing do not matter: "St. Catharines / Thorold", "stcatharines-thorold",
# "SCT" and "BridgeSCT" all reach the same group).
GROUP_ALIASES: dict[str, tuple[str, ...]] = {
    "st-catharines-thorold": (
        "sct", "stcatharines-thorold", "stcatharines", "st-catharines", "st catharines",
        "st catharines thorold", "thorold", "bridgesct",
    ),
    "port-colborne": (
        "pc", "colborne", "port colborne", "bridgepc",
    ),
    "salaberry-beauharnois-suroit": (
        "sbs", "salaberry", "beauharnois", "suroit", "suroit region", "salaberry suroit",
        "valleyfield", "bridgesbs",
    ),
    "montreal-south-shore": (
        "m", "montreal", "south shore", "montreal south shore", "bridgem",
    ),
    "kahnawake": (
        "k", "bridgek",
    ),
}

SIGNAL_STATES: dict[str, str] = {
    "green": "available",
    "yellow": "raising_soon",
    "red": "unavailable",
}

VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
})

_WS_RE = re.compile(r"\s+")
_CLOSURE_PATH_RE = re.compile(r"/detailsclosure/([A-Za-z0-9_-]+)")
_RAISED_SINCE_RE = re.compile(r"raised\s+since\s+(\d{1,2}:\d{2})", re.I)
_NEXT_ARRIVAL_RE = re.compile(r"Next\s+Arrival\s*:\s*(\d{1,2}:\d{2})", re.I)
_SIGNAL_RE = re.compile(r"(green|yellow|red)\.gif", re.I)
_CLOSURE_BRIDGE_RE = re.compile(r"^(.*?)\s+closure\b", re.I)


class SourceError(RuntimeError):
    """The page could not be turned into bridge data (download or parse failure)."""


def collapse_ws(text: Any) -> str:
    """Collapse runs of whitespace (including NBSP and newlines) to single spaces."""
    return _WS_RE.sub(" ", str(text or "")).replace("\u00a0", " ").strip()


def fold(text: Any) -> str:
    """ASCII-fold, lowercase and collapse punctuation — for matching names and aliases."""
    raw = unicodedata.normalize("NFKD", str(text or ""))
    stripped = "".join(ch for ch in raw if not unicodedata.combining(ch))
    lowered = stripped.lower().replace("’", "'")
    return re.sub(r"[^a-z0-9]+", " ", lowered).strip()


def _fold(text: Any) -> str:
    return fold(text)


def _build_group_lookup() -> dict[str, str]:
    lookup: dict[str, str] = {}
    for gid in GROUP_ORDER:
        spec = GROUPS[gid]
        for value in (gid, spec["label"], spec["key"], *GROUP_ALIASES[gid]):
            lookup.setdefault(_fold(value), gid)
    return lookup


GROUP_LOOKUP: dict[str, str] = _build_group_lookup()


def resolve_group(value: Any = None) -> str:
    """Resolve a group name or alias to a canonical id, or ``"all"``.

    Raises ``ValueError`` for anything unrecognised.
    """
    folded = _fold(value)
    if folded in ("", "all", "every", "every group", "all groups"):
        return "all"
    gid = GROUP_LOOKUP.get(folded)
    if gid is None:
        raise ValueError(
            f"Unknown bridge group {value!r}. Use 'all' or one of: "
            f"{', '.join(GROUP_ORDER)} (short aliases: sct, pc, sbs, m, k)."
        )
    return gid


def slugify(text: Any) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", _fold(text)).strip("-")
    return slug or "bridge"


def normalize_status(raw: Any, signal: str | None = None) -> dict[str, Any]:
    """Turn published status text (and optional colour signal) into a normalised state.

    State precedence: ``unavailable`` (text mentions unavailable/closed), then
    ``raising_soon`` (text mentions "raising soon"), then ``available`` (text mentions
    available). If the text says none of those, the colour signal decides; if that is also
    absent the state is ``unknown`` (never silently reported as available).
    """
    text = collapse_ws(raw)
    lowered = text.lower()
    raised_since = None
    match = _RAISED_SINCE_RE.search(text)
    if match:
        raised_since = match.group(1)

    if "unavailable" in lowered or "closed" in lowered:
        state = "unavailable"
    elif "raising soon" in lowered:
        state = "raising_soon"
    elif "available" in lowered:
        state = "available"
    elif signal in SIGNAL_STATES:
        state = SIGNAL_STATES[signal]
    else:
        state = "unknown"

    return {
        "state": state,
        "available": state in ("available", "raising_soon"),
        "raising_soon": state == "raising_soon",
        "raised_since": raised_since,
    }


def parse_next_arrival(raw: Any) -> str | None:
    """Extract the ``HH:MM`` from a "Next Arrival: 17:48" line; ``----`` means none."""
    match = _NEXT_ARRIVAL_RE.search(collapse_ws(raw))
    return match.group(1) if match else None


def _closure_ref(href: str | None) -> tuple[str | None, str | None]:
    """Return ``(closure_id, absolute_url)`` for an on-site closure link, else (None, None)."""
    raw = (href or "").strip()
    if not raw:
        return None, None
    try:
        absolute = urllib.parse.urljoin(BASE_URL + "/bridgestatus/", raw)
        parsed = urllib.parse.urlsplit(absolute)
    except ValueError:
        return None, None
    if parsed.scheme not in ("http", "https"):
        return None, None
    if (parsed.hostname or "").lower() not in SITE_HOSTS:
        return None, None
    match = _CLOSURE_PATH_RE.search(parsed.path)
    closure_id = match.group(1) if match else None
    clean = urllib.parse.urlunsplit(
        ("https", "seaway-greatlakes.com", parsed.path, parsed.query, "")
    )
    return closure_id, clean


def closure_bridge(text: str) -> str | None:
    """Best-effort bridge name at the start of a closure notice ("X Closure. …")."""
    match = _CLOSURE_BRIDGE_RE.match(text)
    if not match:
        return None
    candidate = match.group(1).strip().rstrip(".:- ")
    return candidate or None


class _Capture:
    __slots__ = ("field", "tag", "depth", "chunks", "meta")

    def __init__(self, field: str, tag: str, depth: int, meta: dict[str, Any] | None = None):
        self.field = field
        self.tag = tag
        self.depth = depth
        self.chunks: list[str] = []
        self.meta = meta or {}

    @property
    def text(self) -> str:
        return collapse_ws("".join(self.chunks))


class _PageParser(HTMLParser):
    """Collects bridges and closure notices from either page markup in one pass."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.bridges: list[dict[str, Any]] = []
        self.closure_entries: list[dict[str, Any]] = []
        self.title_parts: list[str] = []
        self._depth = 0
        self._captures: list[_Capture] = []
        self._legacy_stack: list[dict[str, Any]] = []
        self._card_stack: list[dict[str, Any]] = []
        self._closure_blocks: list[dict[str, Any]] = []

    # ── tag events ───────────────────────────────────────────────────────────

    def handle_startendtag(self, tag, attrs):  # noqa: ANN001
        if tag in VOID_TAGS:
            self._note_void(tag, self._attrs(attrs))

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        if tag in VOID_TAGS:
            self._note_void(tag, self._attrs(attrs))
            return
        self._depth += 1
        attr = self._attrs(attrs)
        classes = attr.get("class", "").split()

        if tag == "title":
            self._push("title", tag)
        elif tag == "table" and attr.get("id") == "grey_box":
            self._legacy_stack.append({
                "depth": self._depth,
                "name": [],
                "status": [],
                "next": [],
                "signal": None,
            })
        elif tag == "div" and "bridge-item" in classes:
            self._card_stack.append({
                "depth": self._depth,
                "name": [],
                "status": [],
                "lift": [],
            })
        elif tag == "div" and "closuretext" in classes:
            self._closure_blocks.append({"depth": self._depth, "chunks": [], "anchors": 0})
        elif tag == "span" and self._legacy_stack:
            top = self._legacy_stack[-1]
            if not top["name"] and "lgtextblack" in classes:
                self._push("legacy_name", tag)
            elif not top["status"] and attr.get("id") == "status":
                self._push("legacy_status", tag)
            elif not top["next"] and "lgtextblack10" in classes:
                self._push("legacy_next", tag)
        elif self._card_stack:
            top = self._card_stack[-1]
            if tag == "h3" and not top["name"]:
                self._push("card_name", tag)
            elif tag == "h1" and "status-title" in classes and not top["status"]:
                self._push("card_status", tag)
            elif tag == "p" and "item-data" in classes:
                self._push("card_lift", tag)
        if tag == "a":
            href = attr.get("href", "")
            if self._closure_blocks:
                self._closure_blocks[-1]["anchors"] += 1
            if "detailsclosure" in href:
                self._push("closure_anchor", tag, {"href": href})

    def handle_endtag(self, tag):  # noqa: ANN001
        if tag in VOID_TAGS:
            return
        depth = self._depth
        while self._captures and self._captures[-1].depth == depth and self._captures[-1].tag == tag:
            self._finish(self._captures.pop())
        if tag == "table" and self._legacy_stack and self._legacy_stack[-1]["depth"] == depth:
            self._flush_captures_above(depth)
            self._finish_legacy(self._legacy_stack.pop())
        elif tag == "div" and self._card_stack and self._card_stack[-1]["depth"] == depth:
            self._flush_captures_above(depth)
            self._finish_card(self._card_stack.pop())
        elif tag == "div" and self._closure_blocks and self._closure_blocks[-1]["depth"] == depth:
            self._flush_captures_above(depth)
            self._finish_closure_block(self._closure_blocks.pop())
        self._depth -= 1

    def handle_data(self, data):  # noqa: ANN001
        for capture in self._captures:
            capture.chunks.append(data)
        for block in self._closure_blocks:
            block["chunks"].append(data)

    # ── helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _attrs(raw) -> dict[str, str]:  # noqa: ANN001
        out: dict[str, str] = {}
        for key, value in raw:
            out[str(key).lower()] = "" if value is None else str(value)
        return out

    def _push(self, field: str, tag: str, meta: dict[str, Any] | None = None) -> None:
        self._captures.append(_Capture(field, tag, self._depth, meta))

    def _note_void(self, tag: str, attr: Mapping[str, str]) -> None:
        if tag == "img" and self._legacy_stack and self._legacy_stack[-1]["signal"] is None:
            match = _SIGNAL_RE.search(attr.get("src", ""))
            if match:
                self._legacy_stack[-1]["signal"] = match.group(1).lower()

    def _flush_captures_above(self, depth: int) -> None:
        """Finish captures left open by unclosed markup inside the block being closed."""
        while self._captures and self._captures[-1].depth > depth:
            self._finish(self._captures.pop())

    def _finish(self, capture: _Capture) -> None:
        field = capture.field
        text = capture.text
        if field == "title":
            self.title_parts.append(text)
        elif field == "legacy_name" and self._legacy_stack:
            self._legacy_stack[-1]["name"].append(text)
        elif field == "legacy_status" and self._legacy_stack:
            self._legacy_stack[-1]["status"].append(text)
        elif field == "legacy_next" and self._legacy_stack:
            self._legacy_stack[-1]["next"].append(text)
        elif field == "card_name" and self._card_stack:
            self._card_stack[-1]["name"].append(text)
        elif field == "card_status" and self._card_stack:
            self._card_stack[-1]["status"].append(text)
        elif field == "card_lift" and self._card_stack:
            if text:
                self._card_stack[-1]["lift"].append(text)
        elif field == "closure_anchor":
            raw_id, url = _closure_ref(capture.meta.get("href"))
            if text:
                self.closure_entries.append({
                    "closure_id": raw_id,
                    "bridge": closure_bridge(text),
                    "text": text,
                    "url": url,
                })
            elif raw_id:
                # A link with no visible text still identifies a closure.
                self.closure_entries.append({
                    "closure_id": raw_id,
                    "bridge": None,
                    "text": None,
                    "url": url,
                })

    def _finish_legacy(self, record: dict[str, Any]) -> None:
        name = collapse_ws("".join(record["name"]))
        if not name:
            return
        raw_status = collapse_ws("".join(record["status"])) or None
        raw_next = collapse_ws("".join(record["next"]))
        self.bridges.append({
            "name": name,
            "status": raw_status,
            "signal": record["signal"],
            "next_arrival": parse_next_arrival(raw_next),
            "lift_forecast": None,
        })

    def _finish_card(self, record: dict[str, Any]) -> None:
        name = collapse_ws("".join(record["name"]))
        if not name:
            return
        raw_status = collapse_ws("".join(record["status"])) or None
        lifts = list(dict.fromkeys(item for item in record["lift"] if item))
        self.bridges.append({
            "name": name,
            "status": raw_status,
            "signal": None,
            "next_arrival": None,
            "lift_forecast": "; ".join(lifts) if lifts else None,
        })

    def _finish_closure_block(self, block: dict[str, Any]) -> None:
        if block["anchors"]:
            return
        text = collapse_ws("".join(block["chunks"])).lstrip("•· \t\r\n\u00a0").strip()
        if text:
            self.closure_entries.append({
                "closure_id": None,
                "bridge": closure_bridge(text),
                "text": text,
                "url": None,
            })


def parse_page(html: str | bytes, group: Mapping[str, Any] | str | None = None) -> dict[str, Any]:
    """Parse one bridge-status page into ``{page_title, bridges, closures}``.

    ``group`` may be a spec from :data:`GROUPS` or a canonical group id; it is stamped on
    every bridge and closure so results from several groups can be merged safely.
    """
    if isinstance(html, bytes):
        html = html.decode("utf-8", errors="replace")
    if isinstance(group, Mapping):
        group_id = str(group.get("group") or "")
        group_label = str(group.get("label") or group_id)
    else:
        group_id = str(group or "")
        group_label = str(GROUPS.get(group_id, {}).get("label") or group_id)

    parser = _PageParser()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception as exc:  # HTMLParser is lenient; this is a last-resort guard
        raise SourceError(f"could not parse bridge-status HTML ({type(exc).__name__})") from exc

    if not parser.bridges:
        where = f" for {group_label}" if group_label else ""
        raise SourceError(
            f"No bridge status entries were found{where} — the page markup may have changed."
        )

    seen_ids: set[str] = set()
    bridges: list[dict[str, Any]] = []
    for raw in parser.bridges:
        base_id = f"{group_id}:{slugify(raw['name'])}" if group_id else slugify(raw["name"])
        bridge_id = base_id
        suffix = 2
        while bridge_id in seen_ids:
            bridge_id = f"{base_id}-{suffix}"
            suffix += 1
        seen_ids.add(bridge_id)
        norm = normalize_status(raw["status"], raw["signal"])
        bridges.append({
            "id": bridge_id,
            "group": group_id or None,
            "group_label": group_label or None,
            "name": raw["name"],
            "status": raw["status"],
            "signal": raw["signal"],
            "state": norm["state"],
            "available": norm["available"],
            "raising_soon": norm["raising_soon"],
            "raised_since": norm["raised_since"],
            "next_arrival": raw["next_arrival"],
            "lift_forecast": raw["lift_forecast"],
        })

    closures: list[dict[str, Any]] = []
    seen_closures: set[tuple[Any, ...]] = set()
    for raw in parser.closure_entries:
        key = (raw["closure_id"], raw["text"], raw["url"])
        if key in seen_closures:
            continue
        seen_closures.add(key)
        closures.append({
            "id": raw["closure_id"],
            "closure_id": raw["closure_id"],
            "group": group_id or None,
            "group_label": group_label or None,
            "bridge": raw["bridge"],
            "text": raw["text"],
            "url": raw["url"],
        })

    title = collapse_ws(" ".join(parser.title_parts)) or None
    return {"page_title": title, "bridges": bridges, "closures": closures}
