"""Scholarly literature search via OpenAlex, PubMed E-utilities and Europe PMC.

All three upstream APIs are keyless. Production transport is stdlib ``urllib`` only:
HTTPS, a descriptive User-Agent, a per-request timeout and an 8 MiB response cap.
Tests inject a ``fetcher(url, headers)`` returning decoded JSON (or text for XML)
or monkeypatch ``urllib.request.urlopen`` so no test touches the network.

Live probes on 2027-01-02 confirmed the shapes used here:

* OpenAlex works search ``GET https://api.openalex.org/works?search=&per-page=&
  filter=from_publication_date:YYYY-01-01,to_publication_date:YYYY-12-31,
  type:article&sort=relevance_score:desc|cited_by_count:desc&select=...`` returned
  HTTP 200 ``{meta: {count, per_page, page, ...}, results: [...]}``. A single work
  at ``/works/{id}`` or ``/works/doi:{doi}`` returned ``{id, doi, title,
  display_name, publication_year, cited_by_count, authorships, primary_location,
  open_access, type, ids, abstract_inverted_index, topics, concepts, ...}``.
  Authors search ``/authors?search=`` and ``/authors/{id}`` returned
  ``{id, display_name, orcid, works_count, cited_by_count,
  last_known_institutions, topics, ...}``. Author works filter
  ``/works?filter=author.id:A...&sort=cited_by_count:desc`` returned HTTP 200.
  OpenAlex's live ``meta.notice`` (2027-01-02) said keyless requests share one
  free daily budget per network IP and that ``mailto`` does not raise it; HTTP
  429 is mapped to ``rate_limit``.
* PubMed E-utilities: ``esearch.fcgi?db=pubmed&term=&retmax=&retmode=json``
  returned ``{esearchresult: {count, idlist, ...}}``; ``esummary.fcgi`` returned
  ``{result: {uids: [...], <pmid>: {title, authors, source, fulljournalname,
  pubdate, articleids, ...}}}``; ``efetch.fcgi?rettype=abstract&retmode=xml``
  returned PubmedArticle XML with ``Abstract/AbstractText`` (sometimes labelled)
  and ``MeshHeadingList``. An unknown PMID appears in esummary as ``{error:
  "cannot get document summary"}``. PubMed has no keyless citation count.
* Europe PMC ``search?query=&format=json&pageSize=&resultType=core`` returned
  ``{hitCount, resultList: {result: [...]}}``. Each core result carries
  ``id, source, pmid, pmcid, doi, title, authorString, authorList, abstractText,
  journalInfo, pubYear, citedByCount, isOpenAccess, inEPMC, fullTextUrlList,
  meshHeadingList, ...``. ``sort=CITED desc``, ``FIRST_PDATE:[YYYY-01-01 TO
  YYYY-12-31]`` and ``EXT_ID:{id}`` / ``DOI:"..."`` queries worked.

Citation counts vary by source and snapshot date; OpenAlex search is filtered to
``type:article``, PubMed is biomedical-only and Europe PMC is life-sciences
oriented with preprints included. The plugin never bypasses paywalls: it only
returns metadata and links the upstream APIs expose.
"""
from __future__ import annotations

import gzip
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Callable, Mapping

VERSION = "0.1.0"
USER_AGENT = "Eva Scholar Desk/0.1 (contact@example.invalid)"
VERIFIED_ON = "2027-01-02"

OPENALEX_BASE = "https://api.openalex.org"
OPENALEX_WORKS_URL = "https://api.openalex.org/works"
OPENALEX_AUTHORS_URL = "https://api.openalex.org/authors"
PUBMED_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
PUBMED_ESEARCH_URL = f"{PUBMED_BASE}/esearch.fcgi"
PUBMED_ESUMMARY_URL = f"{PUBMED_BASE}/esummary.fcgi"
PUBMED_EFETCH_URL = f"{PUBMED_BASE}/efetch.fcgi"
PUBMED_ARTICLE_BASE = "https://pubmed.ncbi.nlm.nih.gov/"
PUBMED_PMC_ARTICLE_BASE = "https://www.ncbi.nlm.nih.gov/pmc/articles/"
EPMC_SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
EPMC_ARTICLE_BASE = "https://europepmc.org/article/"

MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_LIMIT = 25
DEFAULT_LIMIT = 10
MAX_QUERY_CHARS = 256
MAX_ID_CHARS = 256
ABSTRACT_MAX_CHARS = 2000
SEARCH_AUTHORS_MAX = 5
TOPICS_MAX = 5
DETAIL_TOPICS_MAX = 5
MIN_YEAR = 1800
MAX_YEAR = 2100

SOURCES = ("all", "openalex", "pubmed", "europepmc")
DETAIL_SOURCES = ("openalex", "pubmed", "europepmc")
SORTS = ("relevance", "cited")
SOURCE_ORDER = ("openalex", "pubmed", "europepmc")

# Compact OpenAlex work projection verified live 2027-01-02.
OPENALEX_SEARCH_SELECT = (
    "id,doi,title,display_name,publication_year,cited_by_count,authorships,"
    "primary_location,open_access,type,ids"
)
OPENALEX_AUTHOR_WORK_SELECT = (
    "id,doi,title,display_name,publication_year,cited_by_count,"
    "primary_location,open_access,type"
)
OPENALEX_WORK_SELECT = (
    "id,doi,title,display_name,publication_year,cited_by_count,authorships,"
    "primary_location,open_access,type,ids,abstract_inverted_index,topics,"
    "concepts,publication_date"
)

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
    "default_search_limit": DEFAULT_LIMIT,
    "openalex_mailto": "",
}

DOI_RE = re.compile(r"^10\.[0-9]{4,9}/\S+$")
OPENALEX_WORK_ID_RE = re.compile(r"^W[0-9]+$")
OPENALEX_AUTHOR_ID_RE = re.compile(r"^A[0-9]+$")
PMID_RE = re.compile(r"^[0-9]{1,9}$")
EPMC_ID_RE = re.compile(r"^[A-Za-z]{1,4}[0-9]+$")
YEAR_RE = re.compile(r"(?<![0-9])(1[0-9]{3}|20[0-9]{2}|2100)(?![0-9])")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

Fetcher = Callable[[str, dict[str, str]], Any]


class ScholarError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# -- small normalizers -------------------------------------------------------


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    text = "\n".join(lines).strip()
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _string_list(value: Any, cap: int | None = None) -> list[str]:
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else [value]
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = _clean(item)
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
        if cap is not None and len(out) >= cap:
            break
    return out


def _shorten(value: Any, limit: int) -> tuple[str | None, bool, int]:
    text = _clean_text(value)
    if not text:
        return None, False, 0
    total = len(text)
    if total <= limit:
        return text, False, total
    return text[: limit - 1].rstrip() + "…", True, total


def _web_url(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    if text.startswith("//"):
        text = "https:" + text
    if text.lower().startswith(("https://", "http://")):
        return text
    return None


def _normalize_doi(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    low = text.lower()
    if low.startswith("https://doi.org/"):
        text = text[len("https://doi.org/"):]
    elif low.startswith("http://doi.org/"):
        text = text[len("http://doi.org/"):]
    elif low.startswith("http://dx.doi.org/"):
        text = text[len("http://dx.doi.org/"):]
    elif low.startswith("https://dx.doi.org/"):
        text = text[len("https://dx.doi.org/"):]
    elif low.startswith("doi:"):
        text = text[4:]
    text = text.strip().rstrip(".")
    if not text or not DOI_RE.match(text):
        return None
    return text


def _extract_openalex_work_id(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    for prefix in (
        "https://openalex.org/works/",
        "http://openalex.org/works/",
        "https://openalex.org/",
        "http://openalex.org/",
        "works/",
        "/works/",
    ):
        if text.lower().startswith(prefix.lower()):
            text = text[len(prefix):]
            break
    text = text.strip("/")
    if OPENALEX_WORK_ID_RE.match(text):
        return text
    return None


def _extract_openalex_author_id(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    for prefix in (
        "https://openalex.org/authors/",
        "http://openalex.org/authors/",
        "https://openalex.org/",
        "http://openalex.org/",
        "authors/",
        "/authors/",
    ):
        if text.lower().startswith(prefix.lower()):
            text = text[len(prefix):]
            break
    text = text.strip("/")
    if OPENALEX_AUTHOR_ID_RE.match(text):
        return text
    return None


def _parse_year(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value if MIN_YEAR <= value <= MAX_YEAR else None
    text = _clean(value)
    if not text:
        return None
    match = YEAR_RE.search(text)
    if not match:
        return None
    year = int(match.group(1))
    return year if MIN_YEAR <= year <= MAX_YEAR else None


def _authors_from_authorships(authorships: Any) -> list[str]:
    if not isinstance(authorships, list):
        return []
    names: list[str] = []
    for entry in authorships:
        item = _as_dict(entry)
        name = _clean(_as_dict(item.get("author")).get("display_name"))
        if not name:
            name = _clean(item.get("raw_author_name"))
        if name:
            names.append(name)
    return _string_list(names)


def _reconstruct_abstract(inverted: Any) -> str | None:
    """Rebuild OpenAlex plain text from its abstract_inverted_index map."""
    index = _as_dict(inverted)
    if not index:
        return None
    positions: dict[int, str] = {}
    for word, slots in index.items():
        if not isinstance(slots, list):
            continue
        word_text = str(word)
        for slot in slots:
            if isinstance(slot, int) and not isinstance(slot, bool) and 0 <= slot <= 200000:
                positions[slot] = word_text
    if not positions:
        return None
    max_slot = max(positions)
    # A gap in the upstream positions is skipped; words at present slots are joined by
    # single spaces (OpenAlex stores tokenized words, not punctuation spacing).
    words = [positions[slot] for slot in sorted(positions) if slot <= max_slot]
    text = _clean(" ".join(words))
    return text or None


def _abstract_fields(text: Any) -> dict[str, Any]:
    short, cut, chars = _shorten(text, ABSTRACT_MAX_CHARS)
    return {
        "abstract_short": short,
        "abstract_truncated": cut,
        "abstract_chars": chars,
    }


def _openalex_venue(record: dict[str, Any]) -> str | None:
    primary = _as_dict(record.get("primary_location"))
    source = _as_dict(primary.get("source"))
    return _clean(source.get("display_name"))


def _openalex_landing_url(record: dict[str, Any], work_id: str | None, doi: str | None) -> str | None:
    primary = _as_dict(record.get("primary_location"))
    url = _web_url(primary.get("landing_page_url"))
    if url:
        return url
    if doi:
        return f"https://doi.org/{doi}"
    if work_id:
        return f"https://openalex.org/{work_id}"
    return None


def _openalex_pmid(record: dict[str, Any]) -> str | None:
    ids = _as_dict(record.get("ids"))
    raw = _clean(ids.get("pmid"))
    if not raw:
        return None
    match = re.search(r"([0-9]{1,9})/?$", raw)
    return match.group(1) if match else None


def normalize_openalex_search(row: Any) -> dict[str, Any]:
    record = _as_dict(row)
    work_id = _extract_openalex_work_id(record.get("id"))
    doi = _normalize_doi(record.get("doi"))
    authors_raw = _authors_from_authorships(record.get("authorships"))
    authors = authors_raw[:SEARCH_AUTHORS_MAX]
    venue = _openalex_venue(record)
    oa = _as_dict(record.get("open_access"))
    oa_url = _web_url(oa.get("oa_url"))
    return {
        "source": "openalex",
        "id": work_id or _clean(record.get("id")),
        "title": _clean(record.get("title")) or _clean(record.get("display_name")),
        "authors": authors,
        "authors_total": len(authors_raw),
        "year": _int_or_none(record.get("publication_year")),
        "venue": venue,
        "doi": doi,
        "pmid": _openalex_pmid(record),
        "cited_by": _int_or_none(record.get("cited_by_count")),
        "open_access": bool(oa.get("is_oa")) if "is_oa" in oa else None,
        "open_access_url": oa_url,
        "url": _openalex_landing_url(record, work_id, doi),
    }


def normalize_openalex_detail(record: Any) -> dict[str, Any]:
    data = _as_dict(record)
    base = normalize_openalex_search(data)
    topics = []
    for entry in data.get("topics") if isinstance(data.get("topics"), list) else []:
        name = _clean(_as_dict(entry).get("display_name"))
        if name and name not in topics:
            topics.append(name)
    concepts = []
    for entry in data.get("concepts") if isinstance(data.get("concepts"), list) else []:
        name = _clean(_as_dict(entry).get("display_name"))
        if name and name not in concepts:
            concepts.append(name)
    abstract = _reconstruct_abstract(data.get("abstract_inverted_index"))
    result = dict(base)
    result.update(
        {
            "authors": _authors_from_authorships(data.get("authorships")),
            **_abstract_fields(abstract),
            "topics": topics[:DETAIL_TOPICS_MAX],
            "concepts": concepts[:DETAIL_TOPICS_MAX],
            "type": _clean(data.get("type")),
            "publication_date": _clean(data.get("publication_date")),
        }
    )
    if result["authors_total"] == 0:
        result["authors_total"] = len(result["authors"])
    return result


# -- PubMed normalizers ------------------------------------------------------


def _pubmed_ids(item: dict[str, Any]) -> dict[str, str | None]:
    out: dict[str, str | None] = {"doi": None, "pmc": None, "pubmed": None}
    for entry in item.get("articleids") if isinstance(item.get("articleids"), list) else []:
        entry = _as_dict(entry)
        idtype = (_clean(entry.get("idtype")) or "").lower()
        value = _clean(entry.get("value"))
        if not value:
            continue
        if idtype in ("doi", "pmc", "pubmed") and out[idtype] is None:
            out[idtype] = value
    if out["doi"] is None:
        location = _clean(item.get("elocationid"))
        if location and location.lower().startswith("doi:"):
            candidate = _normalize_doi(location[4:])
            if candidate:
                out["doi"] = candidate
    out["doi"] = _normalize_doi(out["doi"])
    return out


def _pubmed_venue(item: dict[str, Any]) -> str | None:
    return _clean(item.get("fulljournalname")) or _clean(item.get("source"))


def normalize_pubmed_summary(uid: str, item: Any) -> dict[str, Any]:
    record = _as_dict(item)
    ids = _pubmed_ids(record)
    pmid = _clean(record.get("uid")) or _clean(uid)
    authors = []
    for entry in record.get("authors") if isinstance(record.get("authors"), list) else []:
        name = _clean(_as_dict(entry).get("name"))
        if name and name not in authors:
            authors.append(name)
    year = _parse_year(record.get("pubdate")) or _parse_year(record.get("sortpubdate"))
    pmc = ids.get("pmc")
    return {
        "source": "pubmed",
        "id": pmid,
        "title": _clean(record.get("title")) or _clean(record.get("sorttitle")),
        "authors": authors[:SEARCH_AUTHORS_MAX],
        "authors_total": len(authors),
        "year": year,
        "venue": _pubmed_venue(record),
        "doi": ids.get("doi"),
        "pmid": pmid,
        "cited_by": None,
        "open_access": None,
        "open_access_url": f"{PUBMED_PMC_ARTICLE_BASE}{pmc}/" if pmc else None,
        "url": f"{PUBMED_ARTICLE_BASE}{pmid}/" if pmid else None,
    }


def parse_pubmed_efetch(xml_text: str) -> dict[str, Any]:
    """Extract abstract, MeSH topics, authors and metadata from PubMed XML."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ScholarError(
            "pubmed efetch: response was not valid XML", reason="bad_upstream_response"
        ) from exc
    article = root.find(".//PubmedArticle")
    if article is None:
        return {}
    title_el = article.find(".//ArticleTitle")
    title = _clean("".join(title_el.itertext())) if title_el is not None else None
    parts: list[str] = []
    for el in article.findall(".//Abstract/AbstractText"):
        text = _clean("".join(el.itertext()))
        if not text:
            continue
        label = _clean(el.get("Label"))
        parts.append(f"{label}: {text}" if label else text)
    abstract = _clean_text("\n".join(parts)) or None
    topics: list[str] = []
    for el in article.findall(".//MeshHeadingList/MeshHeading/DescriptorName"):
        name = _clean("".join(el.itertext()))
        if name and name not in topics:
            topics.append(name)
    authors: list[str] = []
    for entry in article.findall(".//AuthorList/Author"):
        collective = entry.find("CollectiveName")
        last = _clean(entry.findtext("LastName"))
        fore = _clean(entry.findtext("ForeName"))
        initials = _clean(entry.findtext("Initials"))
        if collective is not None and _clean("".join(collective.itertext())):
            name = _clean("".join(collective.itertext()))
        elif fore and last:
            name = f"{fore} {last}"
        elif last:
            name = f"{last} {initials}".strip()
        else:
            name = None
        if name and name not in authors:
            authors.append(name)
    ids: dict[str, str] = {}
    for el in article.findall(".//ArticleIdList/ArticleId"):
        idtype = (_clean(el.get("IdType")) or "").lower()
        value = _clean(el.text)
        if idtype and value and idtype not in ids:
            ids[idtype] = value
    doi = _normalize_doi(ids.get("doi"))
    if doi is None:
        for el in article.findall(".//ELocationID"):
            if (_clean(el.get("EIdType")) or "").lower() == "doi":
                doi = _normalize_doi(el.text)
                if doi:
                    break
    year = (
        _parse_year(article.findtext(".//Journal/JournalIssue/PubDate/Year"))
        or _parse_year(article.findtext(".//Journal/JournalIssue/PubDate/MedlineDate"))
        or _parse_year(article.findtext(".//ArticleDate/Year"))
    )
    return {
        "title": title,
        "abstract": abstract,
        "topics": topics,
        "authors": authors,
        "doi": doi,
        "pmc": ids.get("pmc"),
        "year": year,
        "venue": _clean(article.findtext(".//Journal/Title")),
        "volume": _clean(article.findtext(".//Journal/JournalIssue/Volume")),
        "issue": _clean(article.findtext(".//Journal/JournalIssue/Issue")),
        "pages": _clean(article.findtext(".//Pagination/MedlinePgn")),
    }


def normalize_pubmed_detail(pmid: str, summary: Any, xml_meta: dict[str, Any]) -> dict[str, Any]:
    base = normalize_pubmed_summary(pmid, summary)
    summary_record = _as_dict(summary)
    ids = _pubmed_ids(summary_record)
    pmc = _clean(xml_meta.get("pmc")) or ids.get("pmc")
    authors_xml = xml_meta.get("authors") or []
    authors = authors_xml if authors_xml else base["authors"]
    topics = xml_meta.get("topics") or []
    result = dict(base)
    result.update(
        {
            "title": _clean(xml_meta.get("title")) or base["title"],
            "authors": authors,
            "authors_total": len(authors),
            "year": xml_meta.get("year") or base["year"],
            "venue": _clean(xml_meta.get("venue")) or base["venue"],
            "doi": xml_meta.get("doi") or ids.get("doi"),
            **_abstract_fields(xml_meta.get("abstract")),
            "topics": topics[:DETAIL_TOPICS_MAX],
            "concepts": [],
            "open_access_url": f"{PUBMED_PMC_ARTICLE_BASE}{pmc}/" if pmc else None,
            "volume": _clean(xml_meta.get("volume")),
            "issue": _clean(xml_meta.get("issue")),
            "pages": _clean(xml_meta.get("pages")),
            "type": None,
            "publication_date": None,
        }
    )
    if not authors:
        result["authors"] = []
        result["authors_total"] = 0
    return result


# -- Europe PMC normalizers --------------------------------------------------


def _epmc_authors(record: dict[str, Any]) -> list[str]:
    authors: list[str] = []
    author_list = _as_dict(record.get("authorList")).get("author")
    if isinstance(author_list, list):
        for entry in author_list:
            item = _as_dict(entry)
            name = _clean(item.get("fullName")) or _clean(item.get("collectiveName"))
            if not name:
                first = _clean(item.get("firstName"))
                last = _clean(item.get("lastName"))
                name = _clean(f"{first or ''} {last or ''}".strip()) if (first or last) else None
            if name and name not in authors:
                authors.append(name)
    if not authors:
        raw = _clean(record.get("authorString"))
        if raw:
            for piece in raw.rstrip(".").split(","):
                name = _clean(piece)
                if name and name not in authors:
                    authors.append(name)
    return authors


def _epmc_venue(record: dict[str, Any]) -> str | None:
    explicit = _clean(record.get("journalTitle"))
    if explicit:
        return explicit
    journal = _as_dict(_as_dict(record.get("journalInfo")).get("journal"))
    title = _clean(journal.get("title"))
    if title:
        return title
    book = _as_dict(record.get("bookOrReportDetails"))
    return _clean(book.get("title"))


def _epmc_oa_url(record: dict[str, Any]) -> str | None:
    pmcid = _clean(record.get("pmcid"))
    if pmcid and (_clean(record.get("inEPMC")) or "").upper() == "Y":
        return f"https://europepmc.org/articles/{pmcid}"
    listing = _as_dict(record.get("fullTextUrlList"))
    entries = listing.get("fullTextUrl")
    if isinstance(entries, list):
        candidates: list[str] = []
        for entry in entries:
            item = _as_dict(entry)
            if (_clean(item.get("availabilityCode")) or "").upper() != "OA":
                continue
            url = _web_url(item.get("url"))
            if url:
                candidates.append(url)
        for url in candidates:
            if "pdf" not in url.lower():
                return url
        if candidates:
            return candidates[0]
    return None


def _epmc_topics(record: dict[str, Any]) -> list[str]:
    topics: list[str] = []
    headings = _as_dict(record.get("meshHeadingList")).get("meshHeading")
    if isinstance(headings, list):
        for entry in headings:
            name = _clean(_as_dict(entry).get("descriptorName"))
            if name and name not in topics:
                topics.append(name)
    return topics


def _epmc_url(record: dict[str, Any], fallback_id: str | None) -> str | None:
    source = _clean(record.get("source")) or "MED"
    identifier = _clean(record.get("id")) or fallback_id
    if not identifier:
        return None
    return f"{EPMC_ARTICLE_BASE}{source}/{urllib.parse.quote(str(identifier), safe='')}"


def normalize_epmc_search(row: Any) -> dict[str, Any]:
    record = _as_dict(row)
    authors_raw = _epmc_authors(record)
    oa_raw = _clean(record.get("isOpenAccess"))
    oa = True if oa_raw and oa_raw.upper() == "Y" else (False if oa_raw and oa_raw.upper() == "N" else None)
    return {
        "source": "europepmc",
        "id": _clean(record.get("id")) or _clean(record.get("pmid")),
        "title": _clean(record.get("title")),
        "authors": authors_raw[:SEARCH_AUTHORS_MAX],
        "authors_total": len(authors_raw),
        "year": _parse_year(record.get("pubYear")),
        "venue": _epmc_venue(record),
        "doi": _normalize_doi(record.get("doi")),
        "pmid": _clean(record.get("pmid")),
        "cited_by": _int_or_none(record.get("citedByCount")),
        "open_access": oa,
        "open_access_url": _epmc_oa_url(record),
        "url": _epmc_url(record, _clean(record.get("pmid"))),
    }


def normalize_epmc_detail(row: Any) -> dict[str, Any]:
    record = _as_dict(row)
    base = normalize_epmc_search(record)
    topics = _epmc_topics(record)
    result = dict(base)
    result.update(
        {
            "authors": _epmc_authors(record),
            "authors_total": base["authors_total"],
            **_abstract_fields(record.get("abstractText")),
            "topics": topics[:DETAIL_TOPICS_MAX],
            "concepts": [],
            "pmcid": _clean(record.get("pmcid")),
            "type": _clean(record.get("pubType")),
            "publication_date": _clean(record.get("firstPublicationDate")),
        }
    )
    if result["authors_total"] == 0:
        result["authors_total"] = len(result["authors"])
    return result


def _extract_author_summary(record: Any) -> dict[str, Any]:
    data = _as_dict(record)
    author_id = _extract_openalex_author_id(data.get("id"))
    institutions: list[str] = []
    for entry in data.get("last_known_institutions") if isinstance(data.get("last_known_institutions"), list) else []:
        name = _clean(_as_dict(entry).get("display_name"))
        if name and name not in institutions:
            institutions.append(name)
    if not institutions:
        for entry in data.get("affiliations") if isinstance(data.get("affiliations"), list) else []:
            inst = _as_dict(_as_dict(entry).get("institution"))
            name = _clean(inst.get("display_name"))
            if name and name not in institutions:
                institutions.append(name)
    topics: list[str] = []
    for entry in data.get("topics") if isinstance(data.get("topics"), list) else []:
        name = _clean(_as_dict(entry).get("display_name"))
        if name and name not in topics:
            topics.append(name)
    orcid = _clean(data.get("orcid"))
    return {
        "source": "openalex",
        "id": author_id or _clean(data.get("id")),
        "name": _clean(data.get("display_name")) or _clean(data.get("full_name")),
        "institution": institutions[0] if institutions else None,
        "institutions": institutions,
        "works_count": _int_or_none(data.get("works_count")),
        "cited_by_count": _int_or_none(data.get("cited_by_count")),
        "orcid": orcid if orcid and orcid.lower().startswith(("https://orcid.org/", "http://orcid.org/")) else None,
        "topics": topics[:DETAIL_TOPICS_MAX],
        "top_works": [],
        "url": f"https://openalex.org/{author_id}" if author_id else None,
    }


def normalize_openalex_author_work(record: Any) -> dict[str, Any]:
    row = normalize_openalex_search(record)
    return {
        "id": row["id"],
        "title": row["title"],
        "year": row["year"],
        "cited_by": row["cited_by"],
        "doi": row["doi"],
        "venue": row["venue"],
        "url": row["url"],
    }


# -- HTTP store --------------------------------------------------------------


def _decode_json(body: bytes, source: str) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise ScholarError(
                f"{source}: unreadable gzip response", reason="bad_upstream_response"
            ) from exc
    if len(body) > MAX_BODY_BYTES:
        raise ScholarError(f"{source}: response too large", reason="too_large")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise ScholarError(
            f"{source}: response was not valid JSON", reason="bad_upstream_response"
        ) from exc


def _http_error(source: str, code: int) -> ScholarError:
    code = int(code)
    if code == 404:
        return ScholarError(f"{source}: not found (HTTP 404)", reason="not_found", status=404)
    if code == 429:
        return ScholarError(
            f"{source}: rate limited (HTTP 429); retry later or reduce request frequency",
            reason="rate_limit",
            status=429,
        )
    return ScholarError(f"{source}: HTTP {code}", reason="http", status=code)


class ScholarStore:
    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._settings.get(key))
        if raw is None or not float(raw).is_integer():
            return default
        return max(low, min(high, int(raw)))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    def _default_search_limit(self) -> int:
        return self._int_setting("default_search_limit", DEFAULT_LIMIT, 1, MAX_LIMIT)

    def _mailto(self) -> str:
        text = _clean(self._settings.get("openalex_mailto")) or ""
        if not text:
            return ""
        if CONTROL_RE.search(text) or len(text) > 200 or "@" not in text:
            return ""
        return text

    def _limit(self, raw: Any) -> int:
        if raw is None:
            return self._default_search_limit()
        value = _int_or_none(raw)
        if value is None:
            raise ScholarError("limit must be an integer", reason="invalid_limit")
        return max(1, min(value, MAX_LIMIT))

    # -- HTTP -----------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        return {"User-Agent": USER_AGENT, "Accept": "application/json, application/xml;q=0.9, */*;q=0.5"}

    def _read_body(self, source: str, request: urllib.request.Request) -> bytes:
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except ScholarError:
            raise
        except urllib.error.HTTPError as exc:
            raise _http_error(source, int(exc.code)) from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ScholarError(f"{source}: network error ({type(exc).__name__})", reason="network") from None
        if len(body) > MAX_BODY_BYTES:
            raise ScholarError(f"{source}: response too large", reason="too_large")
        if body[:2] == b"\x1f\x8b":
            try:
                body = gzip.decompress(body)
            except OSError as exc:
                raise ScholarError(
                    f"{source}: unreadable gzip response", reason="bad_upstream_response"
                ) from exc
        return body

    def _fetch_bytes_any(self, source: str, url: str) -> bytes | Any:
        headers = self._headers()
        if self._fetcher is not None:
            try:
                return self._fetcher(url, dict(headers))
            except ScholarError:
                raise
            except urllib.error.HTTPError as exc:
                raise _http_error(source, int(exc.code)) from None
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise ScholarError(f"{source}: request failed ({type(exc).__name__})", reason="network") from None
        request = urllib.request.Request(url, headers=headers, method="GET")
        return self._read_body(source, request)

    def _fetch_json(self, source: str, url: str) -> Any:
        payload = self._fetch_bytes_any(source, url)
        if self._fetcher is not None:
            if isinstance(payload, (bytes, bytearray)):
                return _decode_json(bytes(payload), source)
            return payload
        return _decode_json(payload, source)

    def _fetch_text(self, source: str, url: str) -> str:
        payload = self._fetch_bytes_any(source, url)
        if isinstance(payload, (bytes, bytearray)):
            try:
                return bytes(payload).decode("utf-8", "replace")
            except Exception as exc:  # noqa: BLE001
                raise ScholarError(f"{source}: unreadable text response", reason="bad_upstream_response") from exc
        if isinstance(payload, str):
            return payload
        raise ScholarError(f"{source}: unexpected response format", reason="bad_upstream_response")

    def _with_mailto(self, params: dict[str, Any]) -> dict[str, Any]:
        mailto = self._mailto()
        if mailto:
            params["mailto"] = mailto
        return params

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "scholar-desk",
            "version": VERSION,
            "keyless": True,
            "verified_on": VERIFIED_ON,
            "sources": {
                "openalex_search": {
                    "name": "OpenAlex Works API",
                    "endpoint": OPENALEX_WORKS_URL,
                    "method": "GET",
                    "params": ["search", "per-page", "filter", "sort", "select", "mailto"],
                    "filter": "from_publication_date, to_publication_date, type:article",
                    "sorts": {"relevance": "relevance_score:desc", "cited": "cited_by_count:desc"},
                },
                "openalex_work": {
                    "name": "OpenAlex single work",
                    "endpoint": f"{OPENALEX_BASE}/works/{{id_or_doi}}",
                    "method": "GET",
                    "accepts": ["W...", "10.xxxx/...", "doi:10.xxxx/...", "https://doi.org/..."],
                },
                "openalex_author_search": {
                    "name": "OpenAlex Authors search",
                    "endpoint": OPENALEX_AUTHORS_URL,
                    "method": "GET",
                    "params": ["search", "per-page", "mailto"],
                },
                "openalex_author": {
                    "name": "OpenAlex single author and author works",
                    "endpoint": f"{OPENALEX_AUTHORS_URL}/{{author_id}}",
                    "works_endpoint": f"{OPENALEX_WORKS_URL}?filter=author.id:{{author_id}}",
                    "method": "GET",
                },
                "pubmed_esearch": {
                    "name": "NCBI PubMed E-utilities esearch",
                    "endpoint": PUBMED_ESEARCH_URL,
                    "method": "GET",
                    "params": ["db=pubmed", "term", "retmax", "retmode=json", "mindate", "maxdate", "datetype=pdat"],
                },
                "pubmed_esummary": {
                    "name": "NCBI PubMed E-utilities esummary",
                    "endpoint": PUBMED_ESUMMARY_URL,
                    "method": "GET",
                    "params": ["db=pubmed", "id", "retmode=json"],
                },
                "pubmed_efetch": {
                    "name": "NCBI PubMed E-utilities efetch (abstract XML)",
                    "endpoint": PUBMED_EFETCH_URL,
                    "method": "GET",
                    "params": ["db=pubmed", "id", "rettype=abstract", "retmode=xml"],
                },
                "europepmc_search": {
                    "name": "Europe PMC REST search",
                    "endpoint": EPMC_SEARCH_URL,
                    "method": "GET",
                    "params": ["query", "format=json", "pageSize", "resultType=core", "sort"],
                },
            },
            "limits": {
                "search_limit_max": MAX_LIMIT,
                "default_search_limit": self._default_search_limit(),
                "query_max_chars": MAX_QUERY_CHARS,
                "id_max_chars": MAX_ID_CHARS,
                "abstract_max_chars": ABSTRACT_MAX_CHARS,
                "search_authors_max": SEARCH_AUTHORS_MAX,
                "detail_topics_max": DETAIL_TOPICS_MAX,
                "response_bytes_max": MAX_BODY_BYTES,
                "year_min": MIN_YEAR,
                "year_max": MAX_YEAR,
            },
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "default_search_limit": self._default_search_limit(),
                "openalex_mailto": self._mailto(),
            },
            "timeout_seconds": self._timeout(),
            "user_agent": USER_AGENT,
            "polite_pool": {
                "openalex": (
                    "A descriptive User-Agent is always sent and an optional mailto= contact "
                    "can be configured. OpenAlex's live API notice on 2027-01-02 said keyless "
                    "requests share one free daily budget per network IP and that mailto does "
                    "not raise it (an API key would); this plugin stays keyless and maps HTTP "
                    "429 to rate_limit."
                ),
                "ncbi": (
                    "NCBI E-utilities asks clients to identify themselves and limit rates to "
                    "3 requests/second without an API key; a PubMed search makes esearch + "
                    "esummary calls and a detail makes esummary + efetch calls."
                ),
                "europepmc": "Europe PMC REST API is keyless; no contact parameter is required.",
            },
            "attribution": {
                "openalex": "OpenAlex — https://openalex.org (CC0 data; cite OpenAlex)",
                "pubmed": "PubMed — https://pubmed.ncbi.nlm.nih.gov/ (NCBI/NLM)",
                "europepmc": "Europe PMC — https://europepmc.org/ (EMBL-EBI)",
            },
            "caveats": [
                "These sources do not cover all literature: OpenAlex spans many disciplines and includes non-journal works, PubMed is biomedical-focused, and Europe PMC is life-sciences oriented and includes preprints. Search coverage, indexing lag and totals differ by source.",
                "OpenAlex search here is filtered to type:article; book chapters, preprints, reviews, editorials and datasets are excluded from search results (detail can still fetch them by id or DOI).",
                "Citation counts are upstream snapshots that vary by source, date and indexing; PubMed exposes no keyless citation count, so cited_by is null for PubMed results and cannot be sorted by citations there.",
                "Preprints and non-peer-reviewed records appear in Europe PMC and OpenAlex; citation counts and journal names are not evidence of peer review, quality or correctness.",
                "Author name searches are ambiguous (homonyms, name variants, ORCID gaps); OpenAlex author ids are needed for precision and author-level citation counts are not comparable across fields or careers.",
                "Abstracts are capped at 2000 characters with truncation disclosed; missing abstracts are null. Metadata can be incomplete or wrong upstream.",
                "No paywall bypass: the plugin returns metadata and links (DOI, PubMed, Europe PMC, open-access URLs) exposed by upstream APIs; it never downloads paywalled full text.",
            ],
            "notes": [
                "Live probe 2027-01-02: GET https://api.openalex.org/works?search=large+language+models&per-page=2&filter=from_publication_date:2024-01-01,to_publication_date:2026-12-31,type:article&sort=cited_by_count:desc returned HTTP 200 {meta: {count, per_page, page}, results: [...]} with id, doi, title, display_name, publication_year, cited_by_count, authorships[].author.display_name, primary_location.source.display_name, open_access{is_oa, oa_url}, type.",
                "Live probe 2027-01-02: GET https://api.openalex.org/works/doi:10.1038/s41586-024-07487-w returned HTTP 200 with abstract_inverted_index, topics, concepts and 48 authorships; authors search https://api.openalex.org/authors?search=Yoshua+Bengio and /authors/A5086198262 returned last_known_institutions and works_count/cited_by_count; /works?filter=author.id:A5086198262&sort=cited_by_count:desc returned that author's works.",
                "Live probe 2027-01-02: PubMed esearch/esummary/efetch (retmode=json / retmode=xml) returned esearchresult.count/idlist, esummary result[pmid] with authors, source, fulljournalname, pubdate and articleids (doi, pmc), and efetch PubmedArticle XML with labelled AbstractText and MeshHeadingList.",
                "Live probe 2027-01-02: Europe PMC search?query=large+language+models&format=json&pageSize=2&resultType=core returned hitCount and resultList.result with abstractText, authorList, journalInfo, pubYear, citedByCount, isOpenAccess and fullTextUrlList.",
                "No API key, account, telemetry, subprocesses or local files; requests contact only api.openalex.org, eutils.ncbi.nlm.nih.gov and www.ebi.ac.uk over HTTPS.",
            ],
        }

    # -- search ---------------------------------------------------------------

    def _search_openalex(
        self, query: str, limit: int, from_year: int | None, to_year: int | None, sort: str
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[str] = []
        if from_year is not None:
            filters.append(f"from_publication_date:{from_year}-01-01")
        if to_year is not None:
            filters.append(f"to_publication_date:{to_year}-12-31")
        filters.append("type:article")
        params: dict[str, Any] = {
            "search": query,
            "per-page": limit,
            "filter": ",".join(filters),
            "sort": "cited_by_count:desc" if sort == "cited" else "relevance_score:desc",
            "select": OPENALEX_SEARCH_SELECT,
        }
        self._with_mailto(params)
        url = f"{OPENALEX_WORKS_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("openalex search", url)
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise ScholarError(
                "openalex search: unexpected response format", reason="bad_upstream_response"
            )
        results = [normalize_openalex_search(row) for row in payload["results"] if isinstance(row, dict)]
        total = _int_or_none(_as_dict(payload.get("meta")).get("count"))
        return results[:limit], total if total is not None else len(results)

    def _pubmed_summaries(self, ids: list[str]) -> list[dict[str, Any]]:
        if not ids:
            return []
        params = {"db": "pubmed", "id": ",".join(ids), "retmode": "json", "tool": "EvaScholarDesk"}
        url = f"{PUBMED_ESUMMARY_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("pubmed esummary", url)
        result = _as_dict(payload.get("result")) if isinstance(payload, dict) else {}
        if not isinstance(payload, dict) or not isinstance(result, dict):
            raise ScholarError(
                "pubmed esummary: unexpected response format", reason="bad_upstream_response"
            )
        rows: list[dict[str, Any]] = []
        for pmid in ids:
            item = result.get(pmid)
            if not isinstance(item, dict) or item.get("error"):
                continue
            rows.append(normalize_pubmed_summary(pmid, item))
        return rows

    def _search_pubmed(
        self, query: str, limit: int, from_year: int | None, to_year: int | None
    ) -> tuple[list[dict[str, Any]], int]:
        params: dict[str, Any] = {
            "db": "pubmed",
            "term": query,
            "retmax": limit,
            "retmode": "json",
            "tool": "EvaScholarDesk",
        }
        if from_year is not None:
            params["mindate"] = from_year
        if to_year is not None:
            params["maxdate"] = to_year
        if from_year is not None or to_year is not None:
            params["datetype"] = "pdat"
        url = f"{PUBMED_ESEARCH_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("pubmed esearch", url)
        esearch = _as_dict(payload.get("esearchresult")) if isinstance(payload, dict) else {}
        if not isinstance(payload, dict) or not isinstance(esearch.get("idlist"), list):
            raise ScholarError(
                "pubmed esearch: unexpected response format", reason="bad_upstream_response"
            )
        ids = [_clean(value) for value in esearch["idlist"]]
        ids = [value for value in ids if value and PMID_RE.match(value)][:limit]
        total = _int_or_none(esearch.get("count"))
        results = self._pubmed_summaries(ids)
        return results[:limit], total if total is not None else len(results)

    def _search_europepmc(
        self, query: str, limit: int, from_year: int | None, to_year: int | None, sort: str
    ) -> tuple[list[dict[str, Any]], int]:
        epmc_query = query
        if from_year is not None or to_year is not None:
            start = f"{from_year}-01-01" if from_year is not None else "1800-01-01"
            end = f"{to_year}-12-31" if to_year is not None else "2100-12-31"
            epmc_query = f"({query}) AND (FIRST_PDATE:[{start} TO {end}])"
        params: dict[str, Any] = {
            "query": epmc_query,
            "format": "json",
            "pageSize": limit,
            "resultType": "core",
        }
        if sort == "cited":
            params["sort"] = "CITED desc"
        url = f"{EPMC_SEARCH_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("europepmc search", url)
        if not isinstance(payload, dict):
            raise ScholarError(
                "europepmc search: unexpected response format", reason="bad_upstream_response"
            )
        rows = _as_dict(payload.get("resultList")).get("result")
        if not isinstance(rows, list):
            raise ScholarError(
                "europepmc search: response did not include results", reason="bad_upstream_response"
            )
        results = [normalize_epmc_search(row) for row in rows if isinstance(row, dict)]
        total = _int_or_none(payload.get("hitCount"))
        return results[:limit], total if total is not None else len(results)

    def _merge_results(
        self, per_source: dict[str, list[dict[str, Any]]], limit: int, sort: str
    ) -> list[dict[str, Any]]:
        if sort == "cited":
            pool: list[dict[str, Any]] = []
            for name in SOURCE_ORDER:
                pool.extend(per_source.get(name, []))
            merged = self._dedupe(pool)
            merged.sort(
                key=lambda row: (
                    row.get("cited_by") is None,
                    -(row.get("cited_by") or 0),
                    -(row.get("year") or 0),
                )
            )
            return merged[:limit]

        positions = {name: 0 for name in SOURCE_ORDER}
        merged: list[dict[str, Any]] = []
        seen: dict[str, dict[str, Any]] = {}
        while len(merged) < limit:
            progressed = False
            for name in SOURCE_ORDER:
                rows = per_source.get(name, [])
                index = positions[name]
                if index >= len(rows):
                    continue
                positions[name] = index + 1
                progressed = True
                row = rows[index]
                existing = self._find_duplicate(seen, row)
                if existing is not None:
                    self._fill_missing(existing, row)
                    continue
                row = dict(row)
                merged.append(row)
                for key in self._dedupe_keys(row):
                    seen[key] = row
                if len(merged) >= limit:
                    break
            if not progressed:
                break
        return merged[:limit]

    def _dedupe(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        merged: list[dict[str, Any]] = []
        seen: dict[str, dict[str, Any]] = {}
        for row in rows:
            existing = self._find_duplicate(seen, row)
            if existing is not None:
                self._fill_missing(existing, row)
                continue
            row = dict(row)
            merged.append(row)
            for key in self._dedupe_keys(row):
                seen[key] = row
        return merged

    def _dedupe_keys(self, row: Mapping[str, Any]) -> list[str]:
        keys: list[str] = []
        doi = _normalize_doi(row.get("doi"))
        if doi:
            keys.append("doi:" + doi.lower())
        pmid = _clean(row.get("pmid"))
        if pmid:
            keys.append("pmid:" + pmid)
        return keys

    def _find_duplicate(self, seen: Mapping[str, dict[str, Any]], row: Mapping[str, Any]) -> dict[str, Any] | None:
        for key in self._dedupe_keys(row):
            if key in seen:
                return seen[key]
        return None

    def _fill_missing(self, existing: dict[str, Any], incoming: Mapping[str, Any]) -> None:
        for key, value in incoming.items():
            if existing.get(key) is None and value is not None:
                existing[key] = value

    def search(
        self,
        query: Any,
        *,
        source: str = "all",
        from_year: int | None = None,
        to_year: int | None = None,
        sort: str = "relevance",
        limit: int | None = None,
    ) -> dict[str, Any]:
        text = _clean(query)
        if not text:
            raise ScholarError("query must not be empty.", reason="invalid_query")
        if len(text) > MAX_QUERY_CHARS:
            raise ScholarError(
                f"query must be at most {MAX_QUERY_CHARS} characters.", reason="invalid_query"
            )
        if source not in SOURCES:
            raise ScholarError(
                f"source must be one of: {', '.join(SOURCES)}.", reason="invalid_source"
            )
        if sort not in SORTS:
            raise ScholarError(
                f"sort must be one of: {', '.join(SORTS)}.", reason="invalid_sort"
            )
        fy = None if from_year is None else _int_or_none(from_year)
        ty = None if to_year is None else _int_or_none(to_year)
        if (from_year is not None and fy is None) or (to_year is not None and ty is None):
            raise ScholarError("from_year and to_year must be integers.", reason="invalid_year")
        for year in (fy, ty):
            if year is not None and not (MIN_YEAR <= year <= MAX_YEAR):
                raise ScholarError(
                    f"years must be between {MIN_YEAR} and {MAX_YEAR}.", reason="invalid_year"
                )
        if fy is not None and ty is not None and fy > ty:
            raise ScholarError("from_year must not be greater than to_year.", reason="invalid_year")
        cap = self._limit(limit)

        chosen = list(SOURCE_ORDER) if source == "all" else [source]
        per_source: dict[str, list[dict[str, Any]]] = {}
        counts: dict[str, int] = {}
        errors: list[dict[str, Any]] = []
        notes: list[str] = []
        if sort == "cited" and source == "pubmed":
            notes.append(
                "PubMed exposes no keyless citation count; results remain in PubMed relevance order with cited_by=null."
            )
        if sort == "cited" and source == "all":
            notes.append(
                "PubMed results carry no citation count and sort after cited OpenAlex/Europe PMC results."
            )
        first_error: ScholarError | None = None
        for name in chosen:
            try:
                if name == "openalex":
                    rows, total = self._search_openalex(text, cap, fy, ty, sort)
                elif name == "pubmed":
                    rows, total = self._search_pubmed(text, cap, fy, ty)
                else:
                    rows, total = self._search_europepmc(text, cap, fy, ty, sort)
            except ScholarError as exc:
                if first_error is None:
                    first_error = exc
                errors.append({"source": name, "reason": exc.reason, "message": str(exc)})
                continue
            per_source[name] = rows
            counts[name] = total

        if chosen and len(per_source) == 0:
            raise first_error or ScholarError("all sources failed", reason="upstream")

        if source == "all":
            results = self._merge_results(per_source, cap, sort)
        else:
            results = list(per_source.get(source, []))[:cap]

        partial = bool(errors) and bool(per_source)
        total_count = sum(counts.values())
        return {
            "ok": True,
            "plugin": "scholar-desk",
            "query": text,
            "source": source,
            "from_year": fy,
            "to_year": ty,
            "sort": sort,
            "sort_applied": not (sort == "cited" and source == "pubmed"),
            "limit": cap,
            "count": total_count,
            "counts": counts,
            "returned": len(results),
            "results": results,
            "partial": partial,
            "errors": errors,
            "notes": notes,
            "verified_on": VERIFIED_ON,
        }

    # -- detail ---------------------------------------------------------------

    def _openalex_ref(self, raw: str) -> str:
        doi = _normalize_doi(raw)
        if doi:
            return f"doi:{doi}"
        work_id = _extract_openalex_work_id(raw)
        if work_id:
            return work_id
        raise ScholarError(
            "id must be an OpenAlex work id (W...), a DOI (10.xxxx/...), or a doi.org URL.",
            reason="invalid_id",
        )

    def _detail_openalex(self, raw_id: str) -> dict[str, Any]:
        ref = self._openalex_ref(raw_id)
        params: dict[str, Any] = {"select": OPENALEX_WORK_SELECT}
        self._with_mailto(params)
        url = f"{OPENALEX_WORKS_URL}/{urllib.parse.quote(ref, safe=':/')}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("openalex work", url)
        if not isinstance(payload, dict) or not payload.get("id"):
            raise ScholarError(
                "openalex work: unexpected response format", reason="bad_upstream_response"
            )
        return normalize_openalex_detail(payload)

    def _pubmed_summary(self, pmid: str) -> dict[str, Any]:
        params = {"db": "pubmed", "id": pmid, "retmode": "json", "tool": "EvaScholarDesk"}
        url = f"{PUBMED_ESUMMARY_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("pubmed esummary", url)
        result = _as_dict(payload.get("result")) if isinstance(payload, dict) else {}
        item = result.get(pmid)
        if not isinstance(payload, dict) or not isinstance(result, dict):
            raise ScholarError(
                "pubmed esummary: unexpected response format", reason="bad_upstream_response"
            )
        if not isinstance(item, dict) or item.get("error"):
            raise ScholarError(f"pubmed: no article found for PMID {pmid}", reason="not_found")
        return item

    def _detail_pubmed(self, pmid: str) -> dict[str, Any]:
        summary = self._pubmed_summary(pmid)
        xml_meta: dict[str, Any] = {}
        abstract_note: str | None = None
        params = {"db": "pubmed", "id": pmid, "rettype": "abstract", "retmode": "xml", "tool": "EvaScholarDesk"}
        url = f"{PUBMED_EFETCH_URL}?{urllib.parse.urlencode(params)}"
        try:
            xml_text = self._fetch_text("pubmed efetch", url)
            xml_meta = parse_pubmed_efetch(xml_text)
        except ScholarError as exc:
            abstract_note = f"Abstract unavailable ({exc})."
        detail = normalize_pubmed_detail(pmid, summary, xml_meta)
        if abstract_note:
            detail["abstract_note"] = abstract_note
        return detail

    def _detail_europepmc(self, raw_id: str) -> dict[str, Any]:
        doi = _normalize_doi(raw_id)
        if doi:
            query = f'DOI:"{doi}"'
        else:
            identifier = _clean(raw_id) or ""
            if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", identifier):
                raise ScholarError(
                    "id must be a Europe PMC id (e.g. PPR123, PMC123, 25516281) or DOI.",
                    reason="invalid_id",
                )
            query = f"EXT_ID:{identifier}"
        params = {"query": query, "format": "json", "pageSize": 5, "resultType": "core"}
        url = f"{EPMC_SEARCH_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("europepmc work", url)
        rows = _as_dict(payload.get("resultList")).get("result") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ScholarError(
                "europepmc work: unexpected response format", reason="bad_upstream_response"
            )
        if not rows:
            raise ScholarError(f"europepmc: no article found for id {raw_id!r}", reason="not_found")
        return normalize_epmc_detail(rows[0])

    def detail(self, raw_id: Any, *, source: str | None = None) -> dict[str, Any]:
        identifier = _clean(raw_id)
        if not identifier:
            raise ScholarError("id must not be empty.", reason="invalid_id")
        if len(identifier) > MAX_ID_CHARS:
            raise ScholarError(
                f"id must be at most {MAX_ID_CHARS} characters.", reason="invalid_id"
            )
        if source is not None and source not in DETAIL_SOURCES:
            raise ScholarError(
                f"source must be one of: {', '.join(DETAIL_SOURCES)}.", reason="invalid_source"
            )
        inferred = source
        if inferred is None:
            if DOI_RE.match(identifier) or identifier.lower().startswith(("doi:", "https://doi.org/", "http://doi.org/")):
                inferred = "openalex"
            elif _extract_openalex_work_id(identifier) or identifier.lower().startswith(("https://openalex.org/", "http://openalex.org/")):
                inferred = "openalex"
            elif PMID_RE.match(identifier):
                inferred = "pubmed"
            elif EPMC_ID_RE.match(identifier):
                inferred = "europepmc"
            else:
                raise ScholarError(
                    "id must be an OpenAlex work id (W...), a DOI, a numeric PubMed PMID, "
                    "a Europe PMC id (e.g. PPR123, PMC123) or you must pass source explicitly.",
                    reason="invalid_id",
                )
        if inferred == "openalex":
            result = self._detail_openalex(identifier)
        elif inferred == "pubmed":
            if not PMID_RE.match(identifier):
                raise ScholarError("PubMed id must be a numeric PMID.", reason="invalid_id")
            result = self._detail_pubmed(identifier)
        else:
            result = self._detail_europepmc(identifier)
        result["ok"] = True
        result["plugin"] = "scholar-desk"
        result["verified_on"] = VERIFIED_ON
        return result

    # -- author ---------------------------------------------------------------

    def _author_works(self, author_id: str, limit: int) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "filter": f"author.id:{author_id}",
            "sort": "cited_by_count:desc",
            "per-page": limit,
            "select": OPENALEX_AUTHOR_WORK_SELECT,
        }
        self._with_mailto(params)
        url = f"{OPENALEX_WORKS_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("openalex author works", url)
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise ScholarError(
                "openalex author works: unexpected response format",
                reason="bad_upstream_response",
            )
        return [
            normalize_openalex_author_work(row)
            for row in payload["results"]
            if isinstance(row, dict)
        ][:limit]

    def author(
        self,
        author_id: Any = None,
        *,
        query: Any = None,
        limit: int | None = None,
        include_works: bool = True,
    ) -> dict[str, Any]:
        has_id = _clean(author_id) is not None
        has_query = _clean(query) is not None
        if has_id == has_query:
            raise ScholarError(
                "Provide exactly one of author_id or query.", reason="invalid_request"
            )
        cap = self._limit(limit)
        if has_query:
            text = _clean(query) or ""
            if len(text) > MAX_QUERY_CHARS:
                raise ScholarError(
                    f"query must be at most {MAX_QUERY_CHARS} characters.", reason="invalid_query"
                )
            params: dict[str, Any] = {"search": text, "per-page": cap}
            self._with_mailto(params)
            url = f"{OPENALEX_AUTHORS_URL}?{urllib.parse.urlencode(params)}"
            payload = self._fetch_json("openalex authors search", url)
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise ScholarError(
                    "openalex authors search: unexpected response format",
                    reason="bad_upstream_response",
                )
            results = [
                _extract_author_summary(row)
                for row in payload["results"]
                if isinstance(row, dict)
            ][:cap]
            total = _int_or_none(_as_dict(payload.get("meta")).get("count"))
            return {
                "ok": True,
                "plugin": "scholar-desk",
                "source": "openalex",
                "query": text,
                "limit": cap,
                "count": total if total is not None else len(results),
                "returned": len(results),
                "results": results,
                "verified_on": VERIFIED_ON,
            }

        raw = _clean(author_id) or ""
        normalized_id = _extract_openalex_author_id(raw)
        if not normalized_id:
            raise ScholarError(
                "author_id must be an OpenAlex author id like A5086198262 or its openalex.org URL.",
                reason="invalid_id",
            )
        params = {}
        self._with_mailto(params)
        url = f"{OPENALEX_AUTHORS_URL}/{normalized_id}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        payload = self._fetch_json("openalex author", url)
        if not isinstance(payload, dict) or not payload.get("id"):
            raise ScholarError(
                "openalex author: unexpected response format", reason="bad_upstream_response"
            )
        result = _extract_author_summary(payload)
        if include_works:
            result["top_works"] = self._author_works(normalized_id, cap)
        result.update(
            {
                "ok": True,
                "plugin": "scholar-desk",
                "limit": cap,
                "verified_on": VERIFIED_ON,
            }
        )
        return result


__all__ = [
    "ScholarError",
    "ScholarStore",
    "SOURCE_ORDER",
    "SOURCES",
    "SORTS",
    "USER_AGENT",
    "VERIFIED_ON",
    "VERSION",
    "normalize_epmc_detail",
    "normalize_epmc_search",
    "normalize_openalex_author_work",
    "normalize_openalex_detail",
    "normalize_openalex_search",
    "normalize_pubmed_detail",
    "normalize_pubmed_summary",
    "parse_pubmed_efetch",
]
