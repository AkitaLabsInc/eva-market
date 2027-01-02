"""Scholar Desk: OpenAlex, PubMed, Europe PMC, detail, author and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from scholar_desk_test_support import ROOT, load_package, submodule

FIXTURES = ROOT / "tests" / "fixtures"
USER_AGENT = "Eva Scholar Desk/0.1 (contact@example.invalid)"

SEARCH_KEYS = {
    "source",
    "id",
    "title",
    "authors",
    "authors_total",
    "year",
    "venue",
    "doi",
    "pmid",
    "cited_by",
    "open_access",
    "open_access_url",
    "url",
}


def _fixture(name: str):
    path = FIXTURES / name
    if name.endswith(".xml"):
        return path.read_text(encoding="utf-8")
    return json.loads(path.read_text(encoding="utf-8"))


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="scholar-desk",
    )


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None):
        self._body = raw if raw is not None else json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["scholar_author", "scholar_detail", "scholar_search", "scholar_status"]
    assert all(tool.toolset == "scholar-desk" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: scholar-desk" in text
    assert "label: Scholar Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "  default_search_limit:" in text
    assert "  openalex_mailto:" in text
    for host in ("api.openalex.org", "eutils.ncbi.nlm.nih.gov", "www.ebi.ac.uk"):
        assert host in text
    assert "api key" in text.lower()
    assert "telemetry" in text.lower()
    assert "paywall" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "scholar",
        "scholar author",
        "scholar detail",
        "scholar search",
        "scholar status",
    ]
    assert not any(name.startswith("scholar-desk") for name in cli_names)


def test_status_reports_sources_limits_and_caveats_without_network(tmp_path):
    store_mod = submodule("store")
    calls = []
    services = _services(tmp_path, request_timeout_seconds=7, default_search_limit=5)
    store = store_mod.ScholarStore(services, fetcher=lambda url, headers: calls.append(url))
    result = store.status()
    assert calls == []

    assert result["ok"] is True
    assert result["plugin"] == "scholar-desk"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["verified_on"] == "2027-01-02"
    assert result["timeout_seconds"] == 7.0
    assert result["settings"] == {
        "request_timeout_seconds": 7.0,
        "default_search_limit": 5,
        "openalex_mailto": "",
    }
    assert result["sources"]["openalex_search"]["endpoint"] == "https://api.openalex.org/works"
    assert result["sources"]["openalex_work"]["endpoint"] == "https://api.openalex.org/works/{id_or_doi}"
    assert result["sources"]["openalex_author_search"]["endpoint"] == "https://api.openalex.org/authors"
    assert result["sources"]["pubmed_esearch"]["endpoint"].endswith("/esearch.fcgi")
    assert result["sources"]["pubmed_esummary"]["endpoint"].endswith("/esummary.fcgi")
    assert result["sources"]["pubmed_efetch"]["endpoint"].endswith("/efetch.fcgi")
    assert result["sources"]["europepmc_search"]["endpoint"] == (
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
    )
    limits = result["limits"]
    assert limits["search_limit_max"] == 25
    assert limits["default_search_limit"] == 5
    assert limits["abstract_max_chars"] == 2000
    assert limits["response_bytes_max"] == 8 * 1024 * 1024
    assert "mailto" in result["polite_pool"]["openalex"].lower()
    assert "429" in result["polite_pool"]["openalex"]
    caveats = " ".join(result["caveats"]).lower()
    assert "not" in caveats and "all" in caveats and "literature" in caveats
    assert "citation counts" in caveats
    assert "paywall" in caveats
    assert "preprints" in caveats
    notes = " ".join(result["notes"]).lower()
    assert "no api key" in notes
    assert "2027-01-02" in notes
    assert "abstract_inverted_index" in notes


def test_settings_clamp_to_documented_ranges(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=999, default_search_limit=99)
    status = store_mod.ScholarStore(services).status()
    assert status["timeout_seconds"] == 120.0
    assert status["settings"]["default_search_limit"] == 25
    assert status["settings"]["openalex_mailto"] == ""

    services = _services(tmp_path, request_timeout_seconds=0, default_search_limit=0)
    status = store_mod.ScholarStore(services).status()
    assert status["timeout_seconds"] == 1.0
    assert status["settings"]["default_search_limit"] == 1

    services = _services(tmp_path, openalex_mailto="not-an-email")
    assert store_mod.ScholarStore(services).status()["settings"]["openalex_mailto"] == ""
    services = _services(tmp_path, openalex_mailto="research@example.org")
    assert store_mod.ScholarStore(services).status()["settings"]["openalex_mailto"] == (
        "research@example.org"
    )


def test_openalex_search_normalizes_live_shape_and_params(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.openalex.org/works?": _fixture("openalex_search.json")})
    services = _services(tmp_path)
    result = store_mod.ScholarStore(services, fetcher=fetch).search(
        "  large language models ",
        source="openalex",
        from_year=2024,
        to_year=2026,
        sort="cited",
        limit=2,
    )

    assert result["ok"] is True
    assert result["query"] == "large language models"
    assert result["source"] == "openalex"
    assert result["count"] == 1424070
    assert result["counts"] == {"openalex": 1424070}
    assert result["sort"] == "cited" and result["sort_applied"] is True
    assert result["partial"] is False and result["errors"] == []
    assert result["returned"] == 2
    for row in result["results"]:
        assert set(row) == SEARCH_KEYS

    first = result["results"][0]
    assert first["source"] == "openalex"
    assert first["id"] == "W4396721167"
    assert first["title"].startswith("Accurate structure prediction")
    assert first["authors"][0] == "Josh Abramson"
    assert len(first["authors"]) == 5
    assert first["authors_total"] == 48
    assert first["year"] == 2024
    assert first["venue"] == "Nature"
    assert first["doi"] == "10.1038/s41586-024-07487-w"
    assert first["pmid"] == "38718835"
    assert first["cited_by"] == 21670
    assert first["open_access"] is True
    assert first["open_access_url"] == (
        "https://www.nature.com/articles/s41586-024-07487-w_reference.pdf"
    )
    assert first["url"] == "https://doi.org/10.1038/s41586-024-07487-w"

    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.scheme == "https" and parsed.netloc == "api.openalex.org"
    assert parsed.path == "/works"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["search"] == ["large language models"]
    assert query["per-page"] == ["2"]
    assert query["sort"] == ["cited_by_count:desc"]
    assert query["filter"] == [
        "from_publication_date:2024-01-01,to_publication_date:2026-12-31,type:article"
    ]
    assert "select" in query and "mailto" not in query
    assert headers["User-Agent"] == USER_AGENT
    assert "application/json" in headers["Accept"]


def test_openalex_relevance_mailto_and_year_omission(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.openalex.org/works?": _fixture("openalex_search.json")})
    services = _services(tmp_path, openalex_mailto="research@example.org")
    result = store_mod.ScholarStore(services, fetcher=fetch).search(
        "large language models", source="openalex", limit=1
    )
    assert result["returned"] == 1
    assert result["results"][0]["id"] == "W4396721167"
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert query["sort"] == ["relevance_score:desc"]
    assert query["filter"] == ["type:article"]
    assert query["mailto"] == ["research@example.org"]


def test_openalex_limit_is_clamped(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.openalex.org/works?": _fixture("openalex_search.json")})
    services = _services(tmp_path)
    store = store_mod.ScholarStore(services, fetcher=fetch)
    assert store.search("x", source="openalex", limit=99)["limit"] == 25
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert query["per-page"] == ["25"]
    assert store.search("x", source="openalex", limit=0)["limit"] == 1


def test_pubmed_search_normalizes_esearch_esummary(tmp_path):
    store_mod = submodule("store")
    routes = {
        "esearch.fcgi": _fixture("pubmed_esearch.json"),
        "esummary.fcgi": _fixture("pubmed_esummary.json"),
    }
    fetch, calls = _fetcher(routes)
    services = _services(tmp_path)
    result = store_mod.ScholarStore(services, fetcher=fetch).search(
        "large language models",
        source="pubmed",
        from_year=2026,
        to_year=2026,
        sort="cited",
        limit=2,
    )

    assert result["source"] == "pubmed"
    assert result["count"] == 25105
    assert result["counts"] == {"pubmed": 25105}
    assert result["sort_applied"] is False
    assert any("citation" in note for note in result["notes"])
    # One requested PMID is absent from the fixture's esummary payload and is skipped.
    assert result["returned"] == 1
    row = result["results"][0]
    assert set(row) == SEARCH_KEYS
    assert row["source"] == "pubmed"
    assert row["id"] == "43266477"
    assert row["title"].startswith("ADHD message features")
    assert row["authors"] == ["Zeng Y", "Cui T", "Zeng S", "Li Z"]
    assert row["authors_total"] == 4
    assert row["year"] == 2026
    assert row["venue"] == "Frontiers in psychiatry"
    assert row["doi"] == "10.3389/fpsyt.2026.2011556"
    assert row["pmid"] == "43266477"
    assert row["cited_by"] is None
    assert row["open_access"] is None
    assert row["open_access_url"] == "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC13933156/"
    assert row["url"] == "https://pubmed.ncbi.nlm.nih.gov/43266477/"

    esearch = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert esearch["db"] == ["pubmed"]
    assert esearch["term"] == ["large language models"]
    assert esearch["retmax"] == ["2"]
    assert esearch["retmode"] == ["json"]
    assert esearch["mindate"] == ["2026"] and esearch["maxdate"] == ["2026"]
    assert esearch["datetype"] == ["pdat"]
    esummary = urllib.parse.parse_qs(urllib.parse.urlparse(calls[1][0]).query)
    assert esummary["id"] == ["43266477,43266330"]
    assert len(calls) == 2


def test_pubmed_empty_search_skips_esummary(tmp_path):
    store_mod = submodule("store")
    payload = {"header": {}, "esearchresult": {"count": "0", "idlist": []}}
    fetch, calls = _fetcher({"esearch.fcgi": payload})
    services = _services(tmp_path)
    result = store_mod.ScholarStore(services, fetcher=fetch).search("zzzz", source="pubmed")
    assert result["results"] == [] and result["count"] == 0
    assert len(calls) == 1


def test_europepmc_search_normalizes_live_shape_and_params(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"rest/search": _fixture("epmc_search.json")})
    services = _services(tmp_path)
    result = store_mod.ScholarStore(services, fetcher=fetch).search(
        "large language models",
        source="europepmc",
        from_year=2024,
        to_year=2026,
        sort="cited",
        limit=2,
    )

    assert result["source"] == "europepmc"
    assert result["count"] == 528313
    assert result["returned"] == 2
    row = result["results"][0]
    assert set(row) == SEARCH_KEYS
    assert row["source"] == "europepmc"
    assert row["id"] == "PPR1396414"
    assert row["title"] == "Latent Agency in Large Language Models"
    assert row["authors"] == ["Witkowski O", "Doctor T", "Colognese P", "Ishihara Y", "Levin M"]
    assert row["authors_total"] >= 5
    assert row["year"] == 2026
    assert row["venue"] is None
    assert row["doi"] == "10.20944/preprints202612.1776.v1"
    assert row["pmid"] is None
    assert row["cited_by"] == 0
    assert row["open_access"] is False
    assert row["open_access_url"] is None
    assert row["url"] == "https://europepmc.org/article/PPR/PPR1396414"

    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert query["format"] == ["json"]
    assert query["resultType"] == ["core"]
    assert query["pageSize"] == ["2"]
    assert query["sort"] == ["CITED desc"]
    assert "FIRST_PDATE:[2024-01-01 TO 2026-12-31]" in query["query"][0]


def test_search_all_merges_dedupes_and_degrades(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)

    oa_payload = {
        "meta": {"count": 2},
        "results": [
            {
                "id": "https://openalex.org/W1",
                "doi": "https://doi.org/10.1000/DUP",
                "title": "Duplicate work",
                "publication_year": 2024,
                "cited_by_count": 10,
                "authorships": [{"author": {"display_name": "A One"}}],
                "primary_location": {"source": {"display_name": "Journal X"}},
                "open_access": {"is_oa": True, "oa_url": "https://example.org/oa"},
                "type": "article",
                "ids": {},
            },
            {
                "id": "https://openalex.org/W2",
                "doi": "https://doi.org/10.1000/only-oa",
                "title": "Only OpenAlex",
                "publication_year": 2023,
                "cited_by_count": 5,
                "authorships": [],
                "type": "article",
            },
        ],
    }
    pm_esearch = {"esearchresult": {"count": "2", "idlist": ["111", "222"]}}
    pm_esummary = {
        "result": {
            "uids": ["111", "222"],
            "111": {
                "uid": "111",
                "title": "Duplicate from PubMed",
                "pubdate": "2024",
                "authors": [{"name": "B Two"}],
                "source": "J",
                "fulljournalname": "Journal X",
                "articleids": [{"idtype": "doi", "value": "10.1000/dup"}],
            },
            "222": {
                "uid": "222",
                "title": "Only PubMed",
                "pubdate": "2022",
                "authors": [],
                "source": "J",
                "articleids": [],
            },
        }
    }
    epmc_payload = {
        "hitCount": 2,
        "resultList": {
            "result": [
                {
                    "id": "P1",
                    "source": "PPR",
                    "doi": "10.1000/dup",
                    "title": "Duplicate from EPMC",
                    "authorString": "C Three.",
                    "pubYear": "2024",
                    "citedByCount": 12,
                    "isOpenAccess": "Y",
                    "fullTextUrlList": {
                        "fullTextUrl": [
                            {"availabilityCode": "OA", "url": "https://example.org/epmc"}
                        ]
                    },
                },
                {
                    "id": "P2",
                    "source": "MED",
                    "doi": "10.1000/only-epmc",
                    "title": "Only EPMC",
                    "authorString": "D Four.",
                    "pubYear": "2021",
                    "citedByCount": 7,
                    "isOpenAccess": "N",
                },
            ]
        },
    }
    routes = {
        "api.openalex.org/works?": oa_payload,
        "esearch.fcgi": pm_esearch,
        "esummary.fcgi": pm_esummary,
        "rest/search": epmc_payload,
    }
    fetch, calls = _fetcher(routes)
    result = store_mod.ScholarStore(services, fetcher=fetch).search(
        "merge", source="all", limit=10
    )
    assert result["partial"] is False and result["errors"] == []
    assert result["counts"] == {"openalex": 2, "pubmed": 2, "europepmc": 2}
    assert result["count"] == 6
    assert [row["id"] for row in result["results"]] == ["W1", "W2", "222", "P2"]
    merged = result["results"][0]
    assert merged["source"] == "openalex"
    assert merged["pmid"] == "111"  # filled from the PubMed duplicate
    assert merged["cited_by"] == 10
    assert result["results"][2]["source"] == "pubmed"
    assert result["results"][3]["source"] == "europepmc"
    assert len(calls) == 4

    # Cited sort merges all rows, dedupes, then sorts by cited_by (null last).
    fetch, _ = _fetcher(routes)
    cited = store_mod.ScholarStore(services, fetcher=fetch).search(
        "merge", source="all", sort="cited", limit=10
    )
    assert [row["id"] for row in cited["results"]] == ["W1", "P2", "W2", "222"]
    assert cited["results"][0]["cited_by"] == 10
    assert cited["results"][-1]["source"] == "pubmed"
    assert cited["results"][-1]["cited_by"] is None

    # One failing source under 'all' yields partial results + disclosed error.
    broken = dict(routes)
    broken["rest/search"] = RuntimeError("boom")
    fetch, _ = _fetcher(broken)
    partial = store_mod.ScholarStore(services, fetcher=fetch).search(
        "merge", source="all", limit=10
    )
    assert partial["partial"] is True
    assert partial["counts"] == {"openalex": 2, "pubmed": 2}
    assert partial["errors"] == [
        {
            "source": "europepmc",
            "reason": "network",
            "message": "europepmc search: request failed (RuntimeError)",
        }
    ]
    assert {row["source"] for row in partial["results"]} == {"openalex", "pubmed"}

    # All sources failing raises the first error from the store.
    fetch, _ = _fetcher(
        {
            "api.openalex.org/works?": RuntimeError("x"),
            "esearch.fcgi": RuntimeError("x"),
            "rest/search": RuntimeError("x"),
        }
    )
    with pytest.raises(store_mod.ScholarError) as excinfo:
        store_mod.ScholarStore(services, fetcher=fetch).search("merge")
    assert excinfo.value.reason == "network"


def test_openalex_detail_rebuilds_abstract_and_topics(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.openalex.org/works/": _fixture("openalex_work.json")})
    services = _services(tmp_path)
    result = store_mod.ScholarStore(services, fetcher=fetch).detail(
        "10.1038/s41586-024-07487-w"
    )

    assert result["ok"] is True
    assert result["source"] == "openalex"
    assert result["id"] == "W4396721167"
    assert result["title"].startswith("Accurate structure prediction")
    assert len(result["authors"]) == 48
    assert result["authors_total"] == 48
    assert result["authors"][0] == "Josh Abramson"
    assert result["year"] == 2024
    assert result["venue"] == "Nature"
    assert result["doi"] == "10.1038/s41586-024-07487-w"
    assert result["pmid"] == "38718835"
    assert result["cited_by"] == 21670
    assert result["abstract_short"].startswith("The introduction of AlphaFold")
    assert result["abstract_truncated"] is False
    assert result["abstract_chars"] == len(result["abstract_short"]) == 996
    assert result["topics"] == [
        "Protein Structure and Dynamics",
        "Machine Learning in Bioinformatics",
        "Computational Drug Discovery Methods",
    ]
    assert result["concepts"] == ["Computational biology", "Computer science", "Biology"]
    assert result["open_access"] is True
    assert result["open_access_url"] == (
        "https://www.nature.com/articles/s41586-024-07487-w_reference.pdf"
    )
    assert result["url"] == "https://doi.org/10.1038/s41586-024-07487-w"
    assert result["type"] == "article"

    url = calls[0][0]
    assert "/works/doi:10.1038/s41586-024-07487-w" in url
    assert "select=" in urllib.parse.urlparse(url).query

    # W id and openalex URL forms resolve to the same endpoint.
    fetch, calls = _fetcher({"api.openalex.org/works/": _fixture("openalex_work.json")})
    store = store_mod.ScholarStore(services, fetcher=fetch)
    assert store.detail("W4396721167")["id"] == "W4396721167"
    assert "/works/W4396721167" in calls[0][0]
    assert store.detail("https://openalex.org/W4396721167")["id"] == "W4396721167"


def test_openalex_abstract_cap_and_missing_abstract():
    store_mod = submodule("store")
    long_words = {"word": list(range(600))}
    detail = store_mod.normalize_openalex_detail(
        {
            "id": "https://openalex.org/W9",
            "title": "Long abstract",
            "abstract_inverted_index": long_words,
        }
    )
    assert detail["abstract_truncated"] is True
    assert len(detail["abstract_short"]) <= 2000
    assert detail["abstract_short"].endswith("…")
    assert detail["abstract_chars"] > 2000

    missing = store_mod.normalize_openalex_detail({"id": "https://openalex.org/W10", "title": "No abstract"})
    assert missing["abstract_short"] is None
    assert missing["abstract_truncated"] is False
    assert missing["abstract_chars"] == 0


def test_pubmed_detail_reads_esummary_and_efetch_xml(tmp_path):
    store_mod = submodule("store")
    routes = {
        "esummary.fcgi": _fixture("pubmed_esummary.json"),
        "efetch.fcgi": _fixture("pubmed_efetch.xml"),
    }
    fetch, calls = _fetcher(routes)
    services = _services(tmp_path)
    result = store_mod.ScholarStore(services, fetcher=fetch).detail("43266477")

    assert result["source"] == "pubmed"
    assert result["id"] == "43266477"
    assert result["title"].startswith("ADHD message features")
    assert result["authors"] == ["Yifan Zeng", "Tianqin Cui", "Siquan Zeng", "Zhangyan Li"]
    assert result["authors_total"] == 4
    assert result["year"] == 2026
    assert result["venue"] == "Frontiers in psychiatry"
    assert result["doi"] == "10.3389/fpsyt.2026.2011556"
    assert result["pmid"] == "43266477"
    assert result["abstract_short"].startswith("BACKGROUND: Social media")
    assert "METHODS:" in result["abstract_short"]
    assert result["abstract_truncated"] is True
    assert result["abstract_chars"] > 2000
    assert len(result["abstract_short"]) == 2000
    assert result["topics"] == []  # fixture article carries no MeSH headings
    assert result["concepts"] == []
    assert result["cited_by"] is None
    assert result["open_access"] is None
    assert result["open_access_url"] == "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC13933156/"
    assert result["url"] == "https://pubmed.ncbi.nlm.nih.gov/43266477/"
    assert result["volume"] == "17"
    assert result["pages"] == "2011556"

    assert "esummary.fcgi" in calls[0][0]
    assert "efetch.fcgi" in calls[1][0]
    efetch_query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[1][0]).query)
    assert efetch_query["rettype"] == ["abstract"] and efetch_query["retmode"] == ["xml"]


def test_pubmed_detail_mesh_parsing_and_degrades_on_efetch_failure(tmp_path):
    store_mod = submodule("store")
    xml = """<?xml version="1.0"?>
<PubmedArticleSet><PubmedArticle><MedlineCitation>
<Article><Journal><Title>Test Journal</Title><JournalIssue><PubDate><Year>2025</Year></PubDate></JournalIssue></Journal>
<ArticleTitle>Mesh paper</ArticleTitle>
<Abstract><AbstractText Label="A">First part.</AbstractText></Abstract>
<AuthorList><Author><ForeName>Ada</ForeName><LastName>Lovelace</LastName></Author></AuthorList>
<MeshHeadingList><MeshHeading><DescriptorName>Machine Learning</DescriptorName></MeshHeading></MeshHeadingList>
<ELocationID EIdType="doi">10.1000/mesh</ELocationID>
</Article>
<ArticleIdList><ArticleId IdType="doi">10.1000/mesh</ArticleId></ArticleIdList>
</MedlineCitation></PubmedArticle></PubmedArticleSet>"""
    summary = {
        "result": {
            "uids": ["555"],
            "555": {
                "uid": "555",
                "title": "Mesh paper",
                "pubdate": "2025",
                "authors": [],
                "source": "Test J",
                "articleids": [{"idtype": "doi", "value": "10.1000/mesh"}],
            },
        }
    }
    fetch, _ = _fetcher({"esummary.fcgi": summary, "efetch.fcgi": xml})
    services = _services(tmp_path)
    result = store_mod.ScholarStore(services, fetcher=fetch).detail("555")
    assert result["authors"] == ["Ada Lovelace"]
    assert result["topics"] == ["Machine Learning"]
    assert result["doi"] == "10.1000/mesh"
    assert result["abstract_short"] == "A: First part."
    assert result["open_access_url"] is None

    # efetch failure leaves metadata intact with a disclosed note and null abstract.
    fetch, _ = _fetcher({"esummary.fcgi": summary, "efetch.fcgi": RuntimeError("down")})
    degraded = store_mod.ScholarStore(services, fetcher=fetch).detail("555")
    assert degraded["title"] == "Mesh paper"
    assert degraded["abstract_short"] is None
    assert "Abstract unavailable" in degraded["abstract_note"]
    assert degraded["abstract_chars"] == 0

    # Unknown PMID (esummary error) is not_found.
    missing = {"result": {"uids": ["999"], "999": {"uid": "999", "error": "cannot get document summary"}}}
    fetch, _ = _fetcher({"esummary.fcgi": missing})
    with pytest.raises(store_mod.ScholarError) as excinfo:
        store_mod.ScholarStore(services, fetcher=fetch).detail("999")
    assert excinfo.value.reason == "not_found"


def test_europepmc_detail_supports_ext_id_and_doi(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"rest/search": _fixture("epmc_detail.json")})
    services = _services(tmp_path)
    result = store_mod.ScholarStore(services, fetcher=fetch).detail(
        "25516281", source="europepmc"
    )
    assert result["source"] == "europepmc"
    assert result["id"] == "25516281"
    assert result["pmid"] == "25516281"
    assert result["pmcid"] == "PMC4302049"
    assert result["doi"] == "10.1186/s13059-014-0550-8"
    assert result["title"].startswith("Moderated estimation of fold change")
    assert result["authors"] == ["Love MI", "Huber W", "Anders S"]
    assert result["year"] == 2014
    assert result["venue"] == "Genome biology"
    assert result["cited_by"] == 87825
    assert result["open_access"] is True
    assert result["open_access_url"] == "https://europepmc.org/articles/PMC4302049"
    assert result["abstract_short"].startswith("In comparative high-throughput")
    assert len(result["topics"]) == 5
    assert result["url"] == "https://europepmc.org/article/MED/25516281"
    assert urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)["query"] == [
        "EXT_ID:25516281"
    ]

    fetch, calls = _fetcher({"rest/search": _fixture("epmc_detail.json")})
    store_mod.ScholarStore(services, fetcher=fetch).detail(
        "10.1186/s13059-014-0550-8", source="europepmc"
    )
    assert urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)["query"] == [
        'DOI:"10.1186/s13059-014-0550-8"'
    ]

    empty = {"hitCount": 0, "resultList": {"result": []}}
    fetch, _ = _fetcher({"rest/search": empty})
    with pytest.raises(store_mod.ScholarError) as excinfo:
        store_mod.ScholarStore(services, fetcher=fetch).detail("PPR999", source="europepmc")
    assert excinfo.value.reason == "not_found"


def test_author_search_and_profile_with_top_works(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    fetch, calls = _fetcher({"api.openalex.org/authors?": _fixture("openalex_author_search.json")})
    result = store_mod.ScholarStore(services, fetcher=fetch).author(
        query="Yoshua Bengio", limit=2
    )
    assert result["query"] == "Yoshua Bengio"
    assert result["count"] == 3
    assert result["returned"] == 2
    first = result["results"][0]
    assert first["id"] == "A5086198262"
    assert first["name"] == "Yoshua Bengio"
    assert first["institution"] == "Université de Montréal"
    assert len(first["institutions"]) >= 1
    assert first["works_count"] == 1384
    assert first["cited_by_count"] == 798651
    assert first["orcid"] == "https://orcid.org/0000-0002-9322-3515"
    assert first["top_works"] == []
    assert first["url"] == "https://openalex.org/A5086198262"
    assert result["results"][1]["orcid"] is None
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert query["search"] == ["Yoshua Bengio"] and query["per-page"] == ["2"]

    routes = {
        "api.openalex.org/authors/A5086198262": _fixture("openalex_author.json"),
        "filter=author.id": _fixture("openalex_author_works.json"),
    }
    fetch, calls = _fetcher(routes)
    profile = store_mod.ScholarStore(services, fetcher=fetch).author(
        author_id="https://openalex.org/A5086198262", limit=2
    )
    assert profile["name"] == "Yoshua Bengio"
    assert profile["institution"] == "Université de Montréal"
    assert profile["works_count"] == 1384
    assert profile["cited_by_count"] == 798651
    assert len(profile["top_works"]) == 2
    assert profile["top_works"][0]["id"] == "W2919115771"
    assert profile["top_works"][0]["title"] == "Deep learning"
    assert profile["top_works"][0]["cited_by"] == 118450
    assert profile["top_works"][1]["cited_by"] == 77668
    works_query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[1][0]).query)
    assert works_query["filter"] == ["author.id:A5086198262"]
    assert works_query["sort"] == ["cited_by_count:desc"]
    assert works_query["per-page"] == ["2"]

    fetch, calls = _fetcher(routes)
    no_works = store_mod.ScholarStore(services, fetcher=fetch).author(
        author_id="A5086198262", include_works=False
    )
    assert no_works["top_works"] == []
    assert len(calls) == 1


def test_author_validation_errors(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    store = store_mod.ScholarStore(services, fetcher=lambda url, headers: None)
    with pytest.raises(store_mod.ScholarError) as excinfo:
        store.author()
    assert excinfo.value.reason == "invalid_request"
    with pytest.raises(store_mod.ScholarError) as excinfo:
        store.author("A5086198262", query="x")
    assert excinfo.value.reason == "invalid_request"
    with pytest.raises(store_mod.ScholarError) as excinfo:
        store.author("not-an-id")
    assert excinfo.value.reason == "invalid_id"
    with pytest.raises(store_mod.ScholarError) as excinfo:
        store.author(query="x" * 257)
    assert excinfo.value.reason == "invalid_query"


def test_search_and_detail_validation(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    store = store_mod.ScholarStore(services, fetcher=lambda url, headers: None)
    cases = [
        (lambda: store.search("   "), "invalid_query"),
        (lambda: store.search("x" * 257), "invalid_query"),
        (lambda: store.search("x", source="bogus"), "invalid_source"),
        (lambda: store.search("x", sort="bogus"), "invalid_sort"),
        (lambda: store.search("x", from_year=2025, to_year=2020), "invalid_year"),
        (lambda: store.search("x", from_year=1700), "invalid_year"),
        (lambda: store.detail(""), "invalid_id"),
        (lambda: store.detail("W1", source="bogus"), "invalid_source"),
        (lambda: store.detail("abc", source="pubmed"), "invalid_id"),
        (lambda: store.detail("not-an-id", source="openalex"), "invalid_id"),
    ]
    for call, reason in cases:
        with pytest.raises(store_mod.ScholarError) as excinfo:
            call()
        assert excinfo.value.reason == reason


def test_default_urllib_path_offline_and_gzip(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(_fixture("openalex_work.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=7)
    result = store_mod.ScholarStore(services).detail("W4396721167")
    assert result["id"] == "W4396721167"
    assert captured["url"].startswith("https://api.openalex.org/works/W4396721167?")
    assert captured["headers"]["user-agent"] == USER_AGENT
    assert "application/json" in captured["headers"]["accept"]
    assert captured["timeout"] == 7.0
    assert captured["method"] == "GET"

    body = gzip.compress(json.dumps(_fixture("openalex_work.json")).encode("utf-8"))

    def gzip_urlopen(request, timeout=None):
        return _FakeResponse(raw=body)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", gzip_urlopen)
    assert store_mod.ScholarStore(services).detail("W4396721167")["title"].startswith(
        "Accurate structure"
    )


def test_urllib_error_mapping_including_rate_limit(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def raise_exc(exc):
        def fake_urlopen(request, timeout=None):
            raise exc

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)

    # 429 rate limit on OpenAlex search.
    raise_exc(urllib.error.HTTPError("https://x", 429, "Too Many Requests", {}, None))
    result = tools_mod.search(
        services, tools_mod.ScholarSearchParams(query="x", source="openalex")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rate_limit"
    assert "429" in result.message

    # 429 on PubMed is also rate_limit.
    result = tools_mod.search(services, tools_mod.ScholarSearchParams(query="x", source="pubmed"))
    assert isinstance(result, ToolError) and result.details["reason"] == "rate_limit"

    raise_exc(urllib.error.HTTPError("https://x", 404, "Not Found", {}, None))
    result = tools_mod.detail(services, tools_mod.ScholarDetailParams(id="W999"))
    assert isinstance(result, ToolError) and result.details["reason"] == "not_found"

    raise_exc(urllib.error.HTTPError("https://x", 500, "Server Error", {}, None))
    result = tools_mod.search(services, tools_mod.ScholarSearchParams(query="x"))
    assert isinstance(result, ToolError) and result.details["reason"] == "http"
    assert "500" in result.message

    raise_exc(urllib.error.URLError("offline"))
    result = tools_mod.search(services, tools_mod.ScholarSearchParams(query="x"))
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    raise_exc(TimeoutError("slow"))
    result = tools_mod.author(services, tools_mod.ScholarAuthorParams(query="x"))
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"<html>not json</html>"),
    )
    result = tools_mod.detail(services, tools_mod.ScholarDetailParams(id="W1"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"x" * 64),
    )
    result = tools_mod.detail(services, tools_mod.ScholarDetailParams(id="W1"))
    assert isinstance(result, ToolError) and result.details["reason"] == "too_large"

    # Malformed efetch XML becomes a disclosed abstract_note rather than a hard error.
    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 8 * 1024 * 1024)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(_fixture("pubmed_esummary.json")),
    )
    result = tools_mod.detail(services, tools_mod.ScholarDetailParams(id="43266477"))
    assert not isinstance(result, ToolError)
    assert result["source"] == "pubmed"
    assert result["abstract_short"] is None
    assert "not valid XML" in result["abstract_note"]


def test_tools_through_testhost_and_toolerror_boundaries(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "filter=author.id" in url:
            return _FakeResponse(_fixture("openalex_author_works.json"))
        if "/authors/A5086198262" in url:
            return _FakeResponse(_fixture("openalex_author.json"))
        if "/authors?" in url:
            return _FakeResponse(_fixture("openalex_author_search.json"))
        if "esearch.fcgi" in url:
            return _FakeResponse(_fixture("pubmed_esearch.json"))
        if "esummary.fcgi" in url:
            return _FakeResponse(_fixture("pubmed_esummary.json"))
        if "efetch.fcgi" in url:
            return _FakeResponse(raw=_fixture("pubmed_efetch.xml").encode("utf-8"))
        if "rest/search" in url:
            return _FakeResponse(_fixture("epmc_search.json"))
        if "api.openalex.org/works?" in url:
            return _FakeResponse(_fixture("openalex_search.json"))
        return _FakeResponse(_fixture("openalex_work.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    home = _host(tmp_path)
    with home:
        status = home.call_tool("scholar_status", {})
        assert status["ok"] is True and status["keyless"] is True

        search = home.call_tool(
            "scholar_search", {"query": "large language models", "source": "openalex", "limit": 2}
        )
        assert search["source"] == "openalex"
        assert search["results"][0]["id"] == "W4396721167"

        detail = home.call_tool("scholar_detail", {"id": "W4396721167"})
        assert detail["id"] == "W4396721167" and detail["abstract_chars"] == 996

        pubmed = home.call_tool("scholar_detail", {"id": "43266477"})
        assert pubmed["source"] == "pubmed" and pubmed["volume"] == "17"

        author = home.call_tool("scholar_author", {"query": "Yoshua Bengio", "limit": 2})
        assert author["results"][0]["id"] == "A5086198262"

        profile = home.call_tool("scholar_author", {"author_id": "A5086198262", "limit": 2})
        assert profile["top_works"][0]["title"] == "Deep learning"

        bad_id = home.call_tool("scholar_detail", {"id": "nope"})
        assert isinstance(bad_id, ToolError) and bad_id.details["reason"] == "invalid_id"

        bad_author = home.call_tool("scholar_author", {})
        assert isinstance(bad_author, ToolError) and bad_author.details["reason"] == "invalid_request"

        empty = home.call_tool("scholar_search", {"query": "   "})
        assert isinstance(empty, ToolError) and empty.details["reason"] == "invalid_query"

        with pytest.raises(ArgumentError):
            home.call_tool("scholar_search", {})
        with pytest.raises(ArgumentError):
            home.call_tool("scholar_search", {"query": "x", "limit": 26})
        with pytest.raises(ArgumentError):
            home.call_tool("scholar_search", {"query": "x", "source": "bogus"})
        with pytest.raises(ArgumentError):
            home.call_tool("scholar_search", {"query": "x", "from_year": 1700})
        with pytest.raises(ArgumentError):
            home.call_tool("scholar_detail", {})
        with pytest.raises(ArgumentError):
            home.call_tool("scholar_search", {"query": "x", "bogus": 1})


def test_internal_errors_are_returned_not_raised(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("kaboom")

    for name in ("status", "search", "detail", "author"):
        monkeypatch.setattr(store_mod.ScholarStore, name, boom)
    assert isinstance(tools_mod.status(services), ToolError)
    assert tools_mod.status(services).details["reason"] == "internal"
    assert tools_mod.search(services, tools_mod.ScholarSearchParams(query="x")).details[
        "reason"
    ] == "internal"
    assert tools_mod.detail(services, tools_mod.ScholarDetailParams(id="W1")).details[
        "reason"
    ] == "internal"
    assert tools_mod.author(services, tools_mod.ScholarAuthorParams(query="x")).details[
        "reason"
    ] == "internal"


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "filter=author.id" in url:
            return _FakeResponse(_fixture("openalex_author_works.json"))
        if "/authors/A5086198262" in url:
            return _FakeResponse(_fixture("openalex_author.json"))
        if "/authors?" in url:
            return _FakeResponse(_fixture("openalex_author_search.json"))
        if "esearch.fcgi" in url:
            return _FakeResponse(_fixture("pubmed_esearch.json"))
        if "esummary.fcgi" in url:
            return _FakeResponse(_fixture("pubmed_esummary.json"))
        if "efetch.fcgi" in url:
            return _FakeResponse(raw=_fixture("pubmed_efetch.xml").encode("utf-8"))
        if "rest/search" in url:
            return _FakeResponse(_fixture("epmc_search.json"))
        if "api.openalex.org/works?" in url:
            return _FakeResponse(_fixture("openalex_search.json"))
        return _FakeResponse(_fixture("openalex_work.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        root = host.run_command("scholar", [])
        assert root.status == 0 and "eva scholar search" in root.text

        status_text = host.run_command("scholar status", [])
        assert status_text.status == 0
        assert "OpenAlex" in status_text.text and "Europe PMC" in status_text.text

        status_json = host.run_command("scholar status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["keyless"] is True and payload["timeout_seconds"] == 15.0

        search_json = host.run_command(
            "scholar search",
            ["large language models", "--source", "openalex", "--limit", "2", "--json"],
        )
        assert search_json.status == 0
        search = json.loads(search_json.text)
        assert search["source"] == "openalex"
        assert search["results"][0]["id"] == "W4396721167"

        search_text = host.run_command(
            "scholar search", ["large language models", "--source", "europepmc"]
        )
        assert search_text.status == 0
        assert "Latent Agency in Large Language Models" in search_text.text
        assert "europepmc" in search_text.text.lower()

        clamped = host.run_command(
            "scholar search", ["x", "--source", "openalex", "--limit", "99", "--json"]
        )
        assert clamped.status == 0 and json.loads(clamped.text)["limit"] == 25

        detail_json = host.run_command(
            "scholar detail", ["10.1038/s41586-024-07487-w", "--json"]
        )
        assert detail_json.status == 0
        detail = json.loads(detail_json.text)
        assert detail["title"].startswith("Accurate structure")
        assert detail["abstract_chars"] == 996

        pubmed_text = host.run_command("scholar detail", ["43266477"])
        assert pubmed_text.status == 0
        assert "ADHD message features" in pubmed_text.text

        author_json = host.run_command("scholar author", ["A5086198262", "--json"])
        assert author_json.status == 0
        author = json.loads(author_json.text)
        assert author["name"] == "Yoshua Bengio"
        assert author["top_works"][0]["title"] == "Deep learning"

        author_text = host.run_command("scholar author", ["--query", "Yoshua Bengio"])
        assert author_text.status == 0 and "Yoshua Bengio" in author_text.text

        bad_detail = host.run_command("scholar detail", ["nope"])
        assert bad_detail.status == 1 and bad_detail.text.startswith("✗")

        empty_query = host.run_command("scholar search", ["   "])
        assert empty_query.status == 1 and empty_query.text.startswith("✗")

        def offline(request, timeout=None):
            raise urllib.error.URLError("no route")

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
        failed = host.run_command("scholar search", ["x", "--source", "openalex"])
        assert failed.status == 1 and failed.text.startswith("✗")
        assert "network" in failed.text.lower()


def test_readme_and_licence_files_present():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for marker in (
        "OpenAlex",
        "PubMed",
        "Europe PMC",
        "api.openalex.org",
        "eutils.ncbi.nlm.nih.gov",
        "www.ebi.ac.uk",
        "scholar_search",
        "scholar_detail",
        "scholar_author",
        "paywall",
    ):
        assert marker in readme
    assert "LICENSE" in {p.name for p in ROOT.iterdir()}
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in licence and "Akita Labs" in licence
