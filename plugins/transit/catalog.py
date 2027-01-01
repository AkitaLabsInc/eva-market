"""Mobility Database catalog access: GitHub JSON sources plus the official CSV bulk index.

The Mobility Database publishes one JSON file per feed in
``MobilityData/mobility-database-catalogs`` (``catalogs/sources/gtfs/schedule/<slug>-gtfs-<id>.json``
and ``catalogs/sources/gtfs/realtime/<slug>-gtfs-rt-<vp|tu|sa>-<id>.json``). The repo has no
aggregate JSON file, so discovery works in two steps:

1. the git tree listing (one request, cached) gives every catalog path; the filename
   carries the country code, provider slug, data type, GTFS-RT entity types and numeric
   ``mdb_source_id``;
2. only the matching per-feed JSON files are downloaded from ``raw.githubusercontent.com``
   and normalised (name, provider, country/subdivision/municipality, URLs, auth, status).

When a query is broad (more matches than the per-call detail budget), the plugin switches to
the Mobility Database's documented bulk export ``https://files.mobilitydatabase.org/feeds_v2.csv``
(one request, cached) which carries the same metadata for every feed, so worldwide searches
stay a single request without skipping results. Every record reports which source served it.
"""

from __future__ import annotations

import csv
import io
import re
from typing import Any, Iterable, Mapping

TREE_URL = (
    "https://api.github.com/repos/MobilityData/mobility-database-catalogs/"
    "git/trees/main?recursive=1"
)
RAW_BASE = (
    "https://raw.githubusercontent.com/MobilityData/mobility-database-catalogs/main/"
)
CSV_URL = "https://files.mobilitydatabase.org/feeds_v2.csv"
GITHUB_HOSTS = frozenset({"api.github.com", "raw.githubusercontent.com"})
CSV_HOSTS = frozenset({"files.mobilitydatabase.org"})
ALL_HOSTS = GITHUB_HOSTS | CSV_HOSTS

DATA_TYPES = ("all", "gtfs", "gtfs_rt")
ENTITY_TYPES = ("vp", "tu", "sa")
STATUSES = ("any", "active", "deprecated", "inactive", "development", "future")

AUTH_LABELS = {
    0: "none",
    1: "api_key_query",
    2: "api_key_header",
    3: "ad_hoc",
}

_ALPHA2 = re.compile(r"^[A-Za-z]{2}$")


# ── filename / tree parsing ────────────────────────────────────────────────────


def parse_index_path(path: str) -> dict[str, Any] | None:
    """Parse one catalog path into index metadata (None when it is not a GTFS feed)."""
    if not path.endswith(".json"):
        return None
    if path.startswith("catalogs/sources/gtfs/realtime/"):
        kind = "realtime"
        marker = "-gtfs-rt-"
    elif path.startswith("catalogs/sources/gtfs/schedule/"):
        kind = "schedule"
        marker = "-gtfs"
    else:
        return None
    stem = path.rsplit("/", 1)[-1][: -len(".json")]
    if stem.endswith(".json"):  # a handful of catalog files carry a doubled suffix
        stem = stem[: -len(".json")]
    cut = stem.find(marker)
    if cut <= 0:
        return None
    slug = stem[:cut]
    tail = [token for token in stem[cut + len(marker) :].split("-") if token]
    entities: list[str] = []
    if kind == "realtime":
        while len(tail) > 1 and tail[0] in ENTITY_TYPES:
            entities.append(tail.pop(0))
    mdb_id: int | None = None
    if tail and tail[-1].isdigit():
        mdb_id = int(tail[-1])
    first = slug.split("-", 1)[0]
    country = first.upper() if _ALPHA2.match(first) else None
    return {
        "path": path,
        "kind": kind,
        "country_code": country,
        "mdb_source_id": mdb_id,
        "entity_types": entities,
        "slug": slug,
        "raw_url": RAW_BASE + path,
    }


def parse_catalog_tree(payload: Any) -> list[dict[str, Any]]:
    """Turn the GitHub git-tree response into a sorted list of feed index entries."""
    if not isinstance(payload, Mapping) or not isinstance(payload.get("tree"), list):
        raise ValueError("catalog tree payload has no tree array")
    entries: list[dict[str, Any]] = []
    for item in payload["tree"]:
        if not isinstance(item, Mapping) or item.get("type") != "blob":
            continue
        path = item.get("path")
        if not isinstance(path, str):
            continue
        entry = parse_index_path(path)
        if entry is not None:
            entries.append(entry)
    entries.sort(
        key=lambda e: (
            e["country_code"] or "ZZ",
            e["kind"],
            e["slug"],
            e["mdb_source_id"] or 0,
            e["path"],
        )
    )
    return entries


def _slug_tokens(slug: str) -> list[str]:
    return [token for token in re.split(r"[-_~]+", slug.lower()) if token]


def _acronym_tokens(tokens: list[str]) -> set[str]:
    """Initials of every contiguous token run: 'ttc' for toronto-transit-commission."""
    acronyms: set[str] = set()
    for start in range(len(tokens)):
        for size in range(2, min(6, len(tokens) - start) + 1):
            acronyms.add("".join(token[0] for token in tokens[start : start + size]))
    return acronyms


def _query_score(slug: str, mdb_id: int | None, query: str) -> int | None:
    """Score *query* against a filename slug; None when any token is unmatched."""
    tokens = _slug_tokens(slug)
    joined = " ".join(tokens)
    acronyms = _acronym_tokens(tokens)
    score = 0
    for raw in re.split(r"[\s,]+", query.strip().lower()):
        token = re.sub(r"[^a-z0-9]", "", raw)
        if not token:
            continue
        if token.isdigit() and mdb_id is not None and int(token) == mdb_id:
            score += 20
        elif token in tokens:
            score += 12
        elif token in acronyms:
            score += 9
        elif token in joined:
            score += 5
        else:
            return None
    return score


def index_matches(
    entries: Iterable[Mapping[str, Any]],
    *,
    query: str | None = None,
    country: str | None = None,
    data_type: str = "all",
    entity_type: str | None = None,
    mdb_id: int | None = None,
) -> list[tuple[int, Mapping[str, Any]]]:
    """Filter and rank catalog index entries; returns ``(score, entry)`` pairs."""
    cc = None
    if country:
        if not _ALPHA2.match(country.strip()):
            raise ValueError("country must be a two-letter ISO 3166-1 alpha-2 code (e.g. CA, US, FR)")
        cc = country.strip().upper()
    want_kind = {"gtfs": "schedule", "gtfs_rt": "realtime"}.get(data_type)
    if data_type not in DATA_TYPES:
        raise ValueError("data_type must be 'all', 'gtfs' or 'gtfs_rt'")
    if entity_type and entity_type not in ENTITY_TYPES:
        raise ValueError("entity_type must be 'vp', 'tu' or 'sa'")
    text = (query or "").strip()
    if text and not re.search(r"[A-Za-z0-9]", text):
        raise ValueError("query must contain letters or digits")

    ranked: list[tuple[int, Mapping[str, Any]]] = []
    for entry in entries:
        if cc and entry.get("country_code") != cc:
            continue
        if want_kind and entry.get("kind") != want_kind:
            continue
        if mdb_id is not None and entry.get("mdb_source_id") != mdb_id:
            continue
        if entity_type:
            if entry.get("kind") != "realtime":
                continue
            if entity_type not in (entry.get("entity_types") or ()):
                continue
        score = 0
        if text:
            matched = _query_score(str(entry.get("slug") or ""), entry.get("mdb_source_id"), text)
            if matched is None:
                continue
            score = matched
        ranked.append((score, entry))
    ranked.sort(
        key=lambda item: (
            -item[0],
            item[1].get("country_code") or "ZZ",
            item[1].get("kind") or "",
            item[1].get("slug") or "",
            item[1].get("mdb_source_id") or 0,
        )
    )
    return ranked


# ── record normalisation ───────────────────────────────────────────────────────


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def _float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _bool_flag(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    return None


def _list_field(value: Any, *, split_pipe: bool = False) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    if not text:
        return []
    parts = re.split(r"[|,]", text) if split_pipe else [text]
    return [part.strip() for part in parts if part.strip()]


def _static_refs(value: Any) -> list[str]:
    refs: list[str] = []
    for item in _list_field(value, split_pipe=True):
        refs.append(item[4:] if item.lower().startswith("mdb-") else item)
    return refs


def _auth_label(value: Any) -> str | None:
    number = _int(value)
    if number is None:
        return "none" if value is None else _text(value)
    return AUTH_LABELS.get(number, f"unknown_{number}")


def _bbox_from_location(location: Any) -> dict[str, float] | None:
    if not isinstance(location, Mapping):
        return None
    box = location.get("bounding_box")
    if not isinstance(box, Mapping):
        return None
    values = {
        key: _float(box.get(key))
        for key in (
            "minimum_latitude",
            "maximum_latitude",
            "minimum_longitude",
            "maximum_longitude",
        )
    }
    if any(value is None for value in values.values()):
        return None
    return {key.replace("minimum_", "min_").replace("maximum_", "max_"): value for key, value in values.items()}


def _base_record(
    *,
    mdb_source_id: int | None,
    record_id: str | None,
    name: str | None,
    provider: str | None,
    country_code: str | None,
    subdivision: str | None,
    municipality: str | None,
    data_type: str,
    entity_types: list[str],
    status: str | None,
    is_official: bool | None,
    urls: Mapping[str, Any],
    static_reference: list[str],
    features: list[str],
    note: str | None,
    location: Any,
    catalog_path: str | None,
    catalog_url: str | None,
    source: str,
) -> dict[str, Any]:
    auth_type = _int(urls.get("authentication_type"))
    return {
        "mdb_source_id": mdb_source_id,
        "id": record_id,
        "name": name,
        "provider": provider,
        "country_code": country_code,
        "subdivision": subdivision,
        "municipality": municipality,
        "data_type": data_type,
        "entity_types": entity_types,
        "status": status,
        "is_official": is_official,
        "direct_download": _text(urls.get("direct_download")),
        "latest_url": _text(urls.get("latest")),
        "authentication_type": auth_type,
        "authentication": _auth_label(auth_type if auth_type is not None else 0),
        "api_key_parameter_name": _text(urls.get("api_key_parameter_name")),
        "authentication_info": _text(urls.get("authentication_info")),
        "license_url": _text(urls.get("license")),
        "static_reference": static_reference,
        "features": features,
        "note": note,
        "bbox": _bbox_from_location(location),
        "catalog_path": catalog_path,
        "catalog_url": catalog_url,
        "source": source,
    }


def normalize_feed_json(
    payload: Any,
    entry: Mapping[str, Any],
    *,
    static_payload: Any = None,
) -> dict[str, Any]:
    """Normalise one per-feed catalog JSON plus its filename-derived metadata."""
    if not isinstance(payload, Mapping):
        raise ValueError("catalog feed JSON is not an object")
    urls = payload.get("urls")
    urls = urls if isinstance(urls, Mapping) else {}
    static = static_payload.get("location") if isinstance(static_payload, Mapping) else None
    location = payload.get("location") if isinstance(payload.get("location"), Mapping) else static
    location = location if isinstance(location, Mapping) else {}
    data_type = "gtfs_rt" if entry.get("kind") == "realtime" else "gtfs"
    json_type = _text(payload.get("data_type"))
    if json_type:
        data_type = "gtfs_rt" if json_type.lower() in ("gtfs-rt", "gtfs_rt") else "gtfs"
    entities = _list_field(payload.get("entity_type"))
    if not entities:
        entities = list(entry.get("entity_types") or ())
    mdb_id = _int(payload.get("mdb_source_id"))
    if mdb_id is None:
        mdb_id = entry.get("mdb_source_id")
    provider = _text(payload.get("provider"))
    name = _text(payload.get("name"))
    if not name and data_type == "gtfs_rt":
        # realtime catalog files rarely carry a name; the provider is the honest label
        name = provider
    country = _text(location.get("country_code")) or entry.get("country_code")
    return _base_record(
        mdb_source_id=mdb_id,
        record_id=f"mdb-{mdb_id}" if mdb_id is not None else None,
        name=name,
        provider=provider,
        country_code=country.upper() if country else None,
        subdivision=_text(location.get("subdivision_name")),
        municipality=_text(location.get("municipality")),
        data_type=data_type,
        entity_types=entities,
        status=_text(payload.get("status")),
        is_official=_bool_flag(payload.get("is_official")),
        urls=urls,
        static_reference=_static_refs(payload.get("static_reference")),
        features=_list_field(payload.get("features")),
        note=_text(payload.get("note")),
        location=location,
        catalog_path=str(entry.get("path") or ""),
        catalog_url=str(entry.get("raw_url") or ""),
        source="github_catalog_json",
    )


def parse_csv_catalog(text: str) -> list[dict[str, Any]]:
    """Parse ``feeds_v2.csv`` into normalised GTFS / GTFS-RT feed records."""
    reader = csv.DictReader(io.StringIO(text))
    records: list[dict[str, Any]] = []
    for row in reader:
        data_type = _text(row.get("data_type"))
        if data_type not in ("gtfs", "gtfs_rt"):
            continue
        record_id = _text(row.get("id"))
        mdb_id = None
        if record_id and record_id.lower().startswith("mdb-"):
            mdb_id = _int(record_id[4:])
        country = _text(row.get("location.country_code"))
        urls = {
            "direct_download": row.get("urls.direct_download"),
            "latest": row.get("urls.latest"),
            "authentication_type": row.get("urls.authentication_type"),
            "api_key_parameter_name": row.get("urls.api_key_parameter_name"),
            "authentication_info": row.get("urls.authentication_info"),
            "license": row.get("urls.license"),
        }
        box = {
            "minimum_latitude": row.get("location.bounding_box.minimum_latitude"),
            "maximum_latitude": row.get("location.bounding_box.maximum_latitude"),
            "minimum_longitude": row.get("location.bounding_box.minimum_longitude"),
            "maximum_longitude": row.get("location.bounding_box.maximum_longitude"),
        }
        records.append(
            _base_record(
                mdb_source_id=mdb_id,
                record_id=record_id,
                name=_text(row.get("name")),
                provider=_text(row.get("provider")),
                country_code=country.upper() if country else None,
                subdivision=_text(row.get("location.subdivision_name")),
                municipality=_text(row.get("location.municipality")),
                data_type=data_type,
                entity_types=_list_field(row.get("entity_type"), split_pipe=True),
                status=_text(row.get("status")),
                is_official=_bool_flag(row.get("is_official")),
                urls=urls,
                static_reference=_static_refs(row.get("static_reference")),
                features=_list_field(row.get("features"), split_pipe=True),
                note=_text(row.get("note")),
                location={"bounding_box": box},
                catalog_path=None,
                catalog_url=None,
                source="mobility_database_csv",
            )
        )
    return records


def _csv_text(record: Mapping[str, Any]) -> str:
    parts = [
        str(record.get("id") or ""),
        str(record.get("name") or ""),
        str(record.get("provider") or ""),
        str(record.get("country_code") or ""),
        str(record.get("subdivision") or ""),
        str(record.get("municipality") or ""),
        str(record.get("note") or ""),
        " ".join(record.get("features") or ()),
    ]
    return " ".join(parts).lower()


def search_csv_records(
    records: Iterable[Mapping[str, Any]],
    *,
    query: str | None = None,
    country: str | None = None,
    data_type: str = "all",
    entity_type: str | None = None,
    mdb_id: int | None = None,
    status: str = "any",
) -> list[dict[str, Any]]:
    """Filter CSV-backed records with the same filters as the GitHub index search."""
    cc = None
    if country:
        if not _ALPHA2.match(country.strip()):
            raise ValueError("country must be a two-letter ISO 3166-1 alpha-2 code (e.g. CA, US, FR)")
        cc = country.strip().upper()
    if data_type not in DATA_TYPES:
        raise ValueError("data_type must be 'all', 'gtfs' or 'gtfs_rt'")
    if entity_type and entity_type not in ENTITY_TYPES:
        raise ValueError("entity_type must be 'vp', 'tu' or 'sa'")
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    tokens = [
        re.sub(r"[^a-z0-9]", "", token)
        for token in re.split(r"[\s,]+", (query or "").strip().lower())
    ]
    tokens = [token for token in tokens if token]
    matches: list[tuple[int, dict[str, Any]]] = []
    for record in records:
        if cc and record.get("country_code") != cc:
            continue
        if data_type != "all" and record.get("data_type") != data_type:
            continue
        if mdb_id is not None and record.get("mdb_source_id") != mdb_id:
            continue
        if entity_type and entity_type not in (record.get("entity_types") or ()):
            continue
        if status != "any" and (record.get("status") or "") != status:
            continue
        text = _csv_text(record)
        score = 0
        if tokens:
            haystack = set(re.findall(r"[a-z0-9]+", text))
            for token in tokens:
                if token in haystack:
                    score += 10
                elif token in text:
                    score += 4
                else:
                    score = None
                    break
            if score is None:
                continue
        matches.append((score, dict(record)))
    matches.sort(
        key=lambda item: (
            -item[0],
            item[1].get("country_code") or "ZZ",
            item[1].get("data_type") or "",
            (item[1].get("provider") or "").lower(),
            item[1].get("mdb_source_id") or 0,
            item[1].get("id") or "",
        )
    )
    return [record for _, record in matches]


__all__ = [
    "ALL_HOSTS",
    "CSV_HOSTS",
    "CSV_URL",
    "DATA_TYPES",
    "ENTITY_TYPES",
    "GITHUB_HOSTS",
    "RAW_BASE",
    "STATUSES",
    "TREE_URL",
    "index_matches",
    "normalize_feed_json",
    "parse_catalog_tree",
    "parse_csv_catalog",
    "parse_index_path",
    "search_csv_records",
]
