"""Talk to the scholarly registries: Crossref, doi.org, PubMed and arXiv.

Design rules baked into this module:

* All traffic goes through Eva's ``services.http`` (the object handed to
  :class:`Client` as ``http``), so host network policy applies and tests can
  substitute a fake transport.  Nothing here opens a socket itself.
* Answers are cached on disk (see :class:`Cache`) keyed by accept-type + URL;
  a repeat check of the same bibliography is network-free.  Error pages are
  never cached, and a cached *missing* marker replays as "not found" with no
  request at all.
* A registry gets either a usable answer, a definitive "does not exist"
  (:class:`NotFound`), or "we could not tell"
  (:class:`NetError`) — never a guess dressed up as an answer.  Hosts answer
  in their own formats, so a 200 with the wrong shape counts as an error page.
* Requests are paced per host (the registries publish etiquette limits), and
  a host that refuses us (403/429/access-denied page) is left alone for ten
  minutes rather than hammered.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from hermes_sdk import HttpError

from .extract import content_tokens

VERSION = "0.2.1"
USER_AGENT = (
    "citation-guard/" + VERSION +
    " (Eva plugin; +https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/citation-guard)"
)

CACHE_TTL_S = 7 * 24 * 3600
CACHE_MAX = 20000
REFUSAL_COOLDOWN_S = 600
_MISSING = "__404__"


class NotFound(Exception):
    """The registry answered: this identifier does not exist there."""


class NetError(Exception):
    """No trustworthy answer was obtained (timeout, refusal, error page...)."""


# --------------------------------------------------------------- pacing
class Pacer:
    """Per-host request pacer: a minimum gap between starts plus a cap on
    how many requests to that host may be in flight at once."""

    def __init__(self, min_gap_s: float, max_in_flight: int):
        self.min_gap_s = min_gap_s
        self._slots = threading.Semaphore(max_in_flight)
        self._lock = threading.Lock()
        self.next_free_at = 0.0

    def __enter__(self):
        self._slots.acquire()
        with self._lock:
            now = time.monotonic()
            wait = self.next_free_at - now
            self.next_free_at = max(now, self.next_free_at) + self.min_gap_s
        if wait > 0:
            time.sleep(wait)
        return self

    def __exit__(self, *exc):
        self._slots.release()


# Gaps follow the registries' published etiquette: Crossref public pool is
# 1 search/s and 5 lookups/s, its polite pool (mailto present) 3 searches/s
# with concurrency; NCBI allows 3 requests/s per IP without a key; arXiv
# asks for one call every three seconds.
_PACERS = {
    "crossref-search": Pacer(1.05, 1),
    "crossref-lookup": Pacer(0.22, 1),
    "doi.org": Pacer(0.1, 4),
    "eutils.ncbi.nlm.nih.gov": Pacer(0.4, 1),
    "export.arxiv.org": Pacer(3.0, 1),
}
_POLITE_PACERS = {
    "crossref-search": Pacer(0.35, 3),
    "crossref-lookup": Pacer(0.12, 3),
}
_FALLBACK_PACER = Pacer(0.2, 2)


def _pacer_for(url: str, polite: bool) -> Pacer:
    parsed = urllib.parse.urlparse(url)
    if (parsed.hostname or "") == "api.crossref.org":
        pool = _POLITE_PACERS if polite else _PACERS
        kind = "crossref-search" if parsed.path.rstrip("/") == "/works" else "crossref-lookup"
        return pool[kind]
    return _PACERS.get(parsed.hostname or "", _FALLBACK_PACER)


# --------------------------------------------------------------- host refusals
_REFUSED_UNTIL: dict = {}


def _host_refused(host: str) -> bool:
    return _REFUSED_UNTIL.get(host, 0.0) > time.monotonic()


def _refuse_host(host: str) -> None:
    _REFUSED_UNTIL[host] = time.monotonic() + REFUSAL_COOLDOWN_S


# --------------------------------------------------------------- payload shape
def _looks_like_json(body: str) -> bool:
    try:
        json.loads(body)
        return True
    except ValueError:
        return False


def _shape_ok(body: str, accept: str) -> bool:
    """Does this body have the shape the caller asked the registry for?"""
    if "json" in accept:
        return _looks_like_json(body)
    if "atom" in accept:
        return "<feed" in body[:4000] and "arxiv.org/api/errors" not in body
    return True


def _retry_delay(headers) -> float:
    raw = None
    for key, value in (headers or {}).items():
        if str(key).lower() == "retry-after":
            raw = value
            break
    try:
        return max(0.0, min(5.0, float(raw or 2)))
    except (TypeError, ValueError):
        return 2.0


# --------------------------------------------------------------- disk cache
class Cache:
    """JSON file cache of ``[timestamp, body]`` pairs, newest ``CACHE_MAX``
    entries kept.  Writes go through a sibling temp file + ``os.replace`` so
    a crash mid-flush cannot corrupt the previous cache."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else None
        self.lock = threading.Lock()
        self.data: dict = {}
        self.dirty = False
        if self.path and self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data = loaded
            except (OSError, ValueError):
                self.data = {}

    def get(self, key: str):
        with self.lock:
            entry = self.data.get(key)
        if isinstance(entry, (list, tuple)) and len(entry) == 2:
            stamp, value = entry
            try:
                fresh = time.time() - float(stamp) < CACHE_TTL_S
            except (TypeError, ValueError):
                return None
            if fresh:
                return value
        return None

    def put(self, key: str, value) -> None:
        with self.lock:
            self.data[key] = [time.time(), value]
            self.dirty = True

    def flush(self) -> None:
        if not (self.path and self.dirty):
            return
        with self.lock:
            def _stamp(item):
                value = item[1]
                return value[0] if isinstance(value, (list, tuple)) and value else 0

            newest = sorted(self.data.items(), key=_stamp)[-CACHE_MAX:]
            self.data = dict(newest)
            snapshot = json.dumps(self.data, ensure_ascii=False)
        tmp = self.path.with_suffix(".tmp")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(snapshot, encoding="utf-8")
        os.replace(tmp, self.path)
        with self.lock:
            self.dirty = False


# --------------------------------------------------------------- registry client
SEVERE_NOTICE_TYPES = ("retraction", "withdrawal", "removal", "partial_retraction")


class Client:
    """Read-only metadata client for the four registries, over ``services.http``."""

    def __init__(self, cache: Optional[Cache] = None, mailto: str = "", timeout: float = 8.0,
                 ncbi_api_key: str = "", http=None):
        self.cache = cache or Cache(None)
        self.mailto = (mailto or "").strip()
        self.timeout = timeout
        self.ncbi_api_key = (ncbi_api_key or "").strip()
        self.http = http

    # -- transport ------------------------------------------------------
    def _get(self, url: str, accept: str = "application/json") -> str:
        """Fetch ``url`` (cached) or raise NotFound / NetError."""
        key = f"{accept} {url}"
        cached = self.cache.get(key)
        if cached is not None:
            if cached == _MISSING:
                raise NotFound(url)
            if _shape_ok(cached, accept):
                return cached
            # An error page cached by an older version: fetch it again.

        host = urllib.parse.urlparse(url).hostname or ""
        if _host_refused(host):
            raise NetError(f"{host} rate-limited or refused an earlier request; not retried for now")
        if self.http is None:
            raise NetError("no HTTP service is available to check registries")

        pacer = _pacer_for(url, polite=bool(self.mailto))
        failure: Exception = NetError(url)
        for attempt in (0, 1):
            try:
                with pacer:
                    resp = self.http.request(
                        "GET", url,
                        headers={"User-Agent": USER_AGENT, "Accept": accept},
                        timeout=self.timeout,
                    )
                status = int(resp.status)
                if status in (404, 410):
                    self.cache.put(key, _MISSING)
                    raise NotFound(url)
                if status >= 400:
                    failure = NetError(f"HTTP {status} from {host}")
                    if status == 403:
                        _refuse_host(host)
                        raise failure from None
                    if status == 429 and attempt == 1:
                        _refuse_host(host)
                        raise failure from None
                    if status in (429, 500, 502, 503, 504) and attempt == 0:
                        time.sleep(_retry_delay(resp.headers))
                        continue
                    raise failure from None
                body = resp.text
                if not _shape_ok(body, accept):
                    if re.search(r"access denied|blocked|too many requests|rate limit", body[:4000], re.I):
                        _refuse_host(host)
                        raise NetError(f"{host} refused the request (rate-limited or blocked)")
                    failure = NetError(f"{host} returned an error page instead of {accept}")
                    if attempt == 0:
                        time.sleep(1.0)
                        continue
                    raise failure
                self.cache.put(key, body)
                return body
            except (NotFound, NetError):
                raise
            except (HttpError, OSError, TimeoutError) as exc:
                failure = NetError(f"{type(exc).__name__}: {exc}")
                if attempt == 0:
                    time.sleep(0.5)
                    continue
        raise failure

    def _crossref_url(self, path: str, params: Optional[dict] = None) -> str:
        params = dict(params or {})
        if self.mailto:
            params["mailto"] = self.mailto
        query = "?" + urllib.parse.urlencode(params) if params else ""
        return "https://api.crossref.org" + path + query

    # -- Crossref / doi.org record shape --------------------------------
    @staticmethod
    def _years(obj: dict, *fields: str) -> list[int]:
        years = set()
        for field in fields:
            parts = ((obj.get(field) or {}).get("date-parts") or [[None]])[0]
            if parts and parts[0]:
                try:
                    years.add(int(parts[0]))
                except (TypeError, ValueError):
                    pass
        return sorted(years)

    @classmethod
    def _from_csl(cls, doc: dict, source: str) -> dict:
        """Normalize CSL-JSON-ish metadata (Crossref work or doi.org reply)."""
        if not isinstance(doc, dict):
            doc = {}
        title = doc.get("title")
        if isinstance(title, list):
            title = title[0] if title else ""
        subtitle = doc.get("subtitle")
        if isinstance(subtitle, list):
            subtitle = subtitle[0] if subtitle else ""
        if subtitle and title and str(subtitle).lower() not in str(title).lower():
            title = f"{str(title).rstrip(' :')}: {subtitle}"
        container = doc.get("container-title")
        if isinstance(container, list):
            container = container[0] if container else ""

        authors = []
        for person in doc.get("author") or []:
            if not isinstance(person, dict):
                continue
            full = " ".join(x for x in (person.get("given"), person.get("family")) if x) \
                or person.get("literal") or person.get("name") or ""
            if full:
                authors.append({"family": person.get("family") or full.split()[-1], "full": full})

        rec = {
            "source": source,
            "doi": (doc.get("DOI") or "").lower() or None,
            "title": re.sub(r"<[^>]+>", "", title or "").strip(),
            "authors": authors,
            # "created"/"deposited" are registration dates, often years after
            # publication; only genuine publication dates count.
            "years": cls._years(doc, "issued", "published-print", "published-online", "published"),
            "journal": container or "",
            "type": doc.get("type") or "",
        }
        if source == "crossref":
            notices = []
            for upd in doc.get("updated-by") or []:
                if not isinstance(upd, dict):
                    continue
                when = (((upd.get("updated") or {}).get("date-parts") or [[None]])[0] or [None])[0]
                notices.append({
                    "type": (upd.get("type") or "").lower().replace("-", "_"),
                    "notice_doi": upd.get("DOI"),
                    "year": when,
                    "source": upd.get("source"),
                })
            rec["notices"] = notices
        return rec

    # Keep the descriptive alias used by older call sites in tests/bench.
    _norm_csl = _from_csl

    # -- lookups ----------------------------------------------------------
    def crossref_work(self, doi: str) -> dict:
        url = self._crossref_url("/works/" + urllib.parse.quote(doi, safe="/:;()<>[]"))
        body = self._get(url)
        try:
            message = json.loads(body).get("message")
        except (ValueError, AttributeError) as exc:
            raise NetError(f"Crossref returned an unexpected body for {doi}") from exc
        if not isinstance(message, dict):
            raise NetError(f"Crossref returned an unexpected body for {doi}")
        return self._from_csl(message, "crossref")

    def doi(self, doi: str) -> dict:
        """Resolve a DOI: Crossref first (it carries retraction notices),
        then doi.org content negotiation for other registration agencies
        (DataCite, mEDRA, JaLC...)."""
        try:
            rec = self.crossref_work(doi)
            if rec.get("title") or rec.get("authors"):
                return rec
        except NotFound:
            pass
        url = "https://doi.org/" + urllib.parse.quote(doi, safe="/:;()<>[]")
        body = self._get(url, accept="application/vnd.citationstyles.csl+json")
        try:
            data = json.loads(body)
        except ValueError as exc:
            raise NetError(f"doi.org returned non-JSON for {doi}") from exc
        if not isinstance(data, dict):
            raise NetError(f"doi.org returned non-JSON for {doi}")
        rec = self._from_csl(data, "doi.org")
        rec["doi"] = rec["doi"] or doi.lower()
        return rec

    def crossref_search(self, query: str, rows: int = 5) -> list[dict]:
        url = self._crossref_url("/works", {
            "query.bibliographic": query[:400],
            "rows": str(rows),
            "select": "DOI,title,author,issued,published-print,"
                      "published-online,container-title,type,score,updated-by,subtitle",
        })
        data = json.loads(self._get(url))
        message = data.get("message") if isinstance(data, dict) else None
        if not isinstance(message, dict):
            raise NetError("Crossref returned an unexpected body for search")
        items = message.get("items")
        if items is None:
            return []
        if not isinstance(items, list) or not all(isinstance(it, dict) for it in items):
            raise NetError("Crossref returned an unexpected body for search")
        out = []
        for item in items:
            rec = self._from_csl(item, "crossref")
            rec["score"] = item.get("score")
            out.append(rec)
        return out

    # -- PubMed -----------------------------------------------------------
    def _eutils(self, tool: str, params: dict) -> str:
        params = dict(params)
        params.setdefault("retmode", "json")
        params.update({"tool": "citation-guard"})
        if self.ncbi_api_key:
            params["api_key"] = self.ncbi_api_key
        if self.mailto:
            params["email"] = self.mailto
        base = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/{tool}.fcgi?"
        return self._get(base + urllib.parse.urlencode(params))

    def pubmed(self, pmid: str) -> dict:
        data = json.loads(self._eutils("esummary", {"db": "pubmed", "id": pmid}))
        entry = None
        if isinstance(data, dict):
            entry = (data.get("result") or {}).get(str(pmid))
        if not isinstance(entry, dict) or entry.get("error"):
            raise NotFound(f"PMID {pmid}")
        doi = next(
            (a.get("value") for a in (entry.get("articleids") or [])
             if isinstance(a, dict) and a.get("idtype") == "doi"),
            None,
        )
        years = sorted({
            int(y) for y in re.findall(
                r"\b((?:19|20)\d{2})\b", f"{entry.get('pubdate') or ''} {entry.get('epubdate') or ''}")
        })
        authors = []
        for person in entry.get("authors") or []:
            name = (person.get("name") or "") if isinstance(person, dict) else ""
            if name and person.get("authtype", "Author") == "Author":
                authors.append({"family": name.split()[0], "full": name})
        pubtypes = entry.get("pubtype") or []
        return {
            "source": "pubmed",
            "pmid": str(pmid),
            "doi": (doi or "").lower() or None,
            "title": (entry.get("title") or "").strip(),
            "authors": authors,
            "years": years,
            "journal": entry.get("fulljournalname") or entry.get("source") or "",
            "type": ", ".join(pubtypes),
            "retracted": "Retracted Publication" in pubtypes,
        }

    def pubmed_title_search(self, title: str, limit: int = 3) -> list[str]:
        words = [w for w in content_tokens(title or "") if len(w) > 2][:10]
        if len(words) < 3:
            return []
        term = " AND ".join(f"{w}[ti]" for w in words)
        data = json.loads(self._eutils("esearch", {
            "db": "pubmed", "term": term, "retmax": str(limit), "sort": "relevance"}))
        result = data.get("esearchresult") if isinstance(data, dict) else None
        ids = (result or {}).get("idlist") if isinstance(result, dict) else None
        return list(ids) if isinstance(ids, list) else []

    # -- arXiv ------------------------------------------------------------
    _ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}

    @classmethod
    def _from_atom_entry(cls, entry) -> Optional[dict]:
        title = re.sub(r"\s+", " ", entry.findtext("a:title", default="", namespaces=cls._ATOM_NS)).strip()
        entry_id = entry.findtext("a:id", default="", namespaces=cls._ATOM_NS)
        if not title or title.lower() == "error" or "api/errors" in entry_id:
            return None
        authors = []
        for person in entry.findall("a:author", cls._ATOM_NS):
            name = (person.findtext("a:name", default="", namespaces=cls._ATOM_NS) or "").strip()
            if name:
                authors.append({"family": name.split()[-1], "full": name})
        published = entry.findtext("a:published", default="", namespaces=cls._ATOM_NS)
        m = re.search(r"arxiv\.org/abs/(.+?)(?:v\d+)?$", entry_id.strip())
        return {
            "source": "arxiv",
            "arxiv": m.group(1) if m else entry_id,
            "doi": None,
            "title": title,
            "authors": authors,
            "years": [int(published[:4])] if published[:4].isdigit() else [],
            "journal": "arXiv",
            "type": "preprint",
        }

    _norm_arxiv_entry = _from_atom_entry

    def _arxiv_query(self, params: dict) -> list[dict]:
        url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode(params)
        body = self._get(url, accept="application/atom+xml")
        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            raise NetError("arXiv returned malformed XML") from exc
        return [rec for rec in (self._from_atom_entry(e) for e in root.findall("a:entry", self._ATOM_NS)) if rec]

    def arxiv(self, arxiv_id: str) -> dict:
        found = self._arxiv_query({"id_list": arxiv_id})
        if not found:
            raise NotFound(f"arXiv {arxiv_id}")
        return found[0]

    def arxiv_title_search(self, title: str, limit: int = 3) -> list[dict]:
        words = [w for w in content_tokens(title or "") if len(w) > 2][:10]
        if len(words) < 3:
            return []
        return self._arxiv_query({
            "search_query": " AND ".join(f"ti:{w}" for w in words),
            "max_results": str(limit),
        })
