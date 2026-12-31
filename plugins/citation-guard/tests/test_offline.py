"""Offline tests: extraction, BibTeX, verdict logic against a fake registry, hook, tool and
command through the SDK TestHost, transport block pages/back-off, and docx extraction.

No network: every HTTP call goes to a FakeHttp responder stub passed as ``services.http``.
Run from the Eva checkout:
    uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/citation-guard/tests -q
(on NetBSD use the Eva venv site-packages via PYTHONPATH; see README)
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_sdk import HttpError, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from conftest import (
    PLUGIN_ID,
    FakeHttp,
    atom_response,
    json_response,
    text_response,
)

HERE = Path(__file__).parent


# ------------------------------------------------------------------ fake registry
REAL_WORK = {
    "DOI": "10.1234/real",
    "title": ["Sleep duration and mortality in older adults"],
    "author": [{"given": "A", "family": "Kim"}],
    "issued": {"date-parts": [[2019]]},
    "container-title": ["J"],
    "type": "journal-article",
}
RETRACTED_WORK = {
    "DOI": "10.1234/retracted",
    "title": ["Vitamin X cures everything"],
    "author": [{"given": "A", "family": "Fraud"}],
    "issued": {"date-parts": [[2015]]},
    "container-title": ["J"],
    "type": "journal-article",
    "updated-by": [
        {
            "type": "retraction",
            "DOI": "10.1234/notice",
            "updated": {"date-parts": [[2017]]},
            "source": "retraction-watch",
        }
    ],
}
EMPTY_ATOM = '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
NOT_FOUND_JSON = json_response({"error": "not found"}, status=404)


def registry_routes(empty_search: bool = False) -> list[tuple[str, str, object]]:
    """Routes for the fake registries; first matching URL fragment wins."""
    return [
        ("GET", "api.crossref.org/works/10.1234/real", json_response({"message": REAL_WORK})),
        ("GET", "api.crossref.org/works/10.1234/retracted", json_response({"message": RETRACTED_WORK})),
        ("GET", "api.crossref.org/works/10.1234/nope", NOT_FOUND_JSON),
        ("GET", "api.crossref.org/works/10.", NOT_FOUND_JSON),
        ("GET", "doi.org/10.1234/", NOT_FOUND_JSON),
        ("GET", "doi.org/10.", NOT_FOUND_JSON),
        (
            "GET",
            "api.crossref.org/works?",
            json_response({"message": {"items": [] if empty_search else [REAL_WORK]}}),
        ),
        (
            "GET",
            "eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
            json_response({"result": {"26346497": {"error": "cannot get document summary"}}}),
        ),
        (
            "GET",
            "eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
            json_response({"esearchresult": {"idlist": []}}),
        ),
        ("GET", "export.arxiv.org/api/query", atom_response(EMPTY_ATOM)),
    ]


CLEAN_REPLY = (
    "Key paper:\n\n1. Kim A, Lee B. Sleep duration and mortality in older adults. J. 2019;1:1-2. "
    "doi:10.1234/real"
)
BAD_REPLY = CLEAN_REPLY + "\n2. Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.1234/nope"


def _payload(response_text: str = CLEAN_REPLY) -> dict:
    return {
        "response_text": response_text,
        "session_id": "it",
        "model": "none",
        "platform": "cli",
        "turn_id": "it-1",
    }


# ------------------------------------------------------------------ extraction
def test_extract_fixture(plugin_module):
    ex = plugin_module.extract
    cits = ex.extract_citations((HERE / "fixtures_mixed.md").read_text())
    assert len(cits) == 10, len(cits)
    expect_titles = {
        "[1]": "Highly accurate protein structure prediction with AlphaFold",
        "[2]": "Attention is all you need",
        "[3]": "Joining a conversation: the problem/gap/hook heuristic",
        "[5]": "Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children",
        "[8]": "Quantum-enhanced transformer models reduce hospital readmissions: a multicenter randomized trial",
    }
    by = {c["label"]: c for c in cits}
    for lab, title in expect_titles.items():
        assert by.get(lab, {}).get("title") == title, by.get(lab, {}).get("title")
    assert by["[10]"].get("doi") == "10.1016/S0140-6736(20)31180-6"
    assert by["[4]"].get("year") == 2004
    assert by["[3]"].get("pmid") == "26346497"
    assert by["[2]"].get("arxiv") == "1706.03762"


def test_extract_ids_and_markdown(plugin_module):
    ex = plugin_module.extract
    md = "See [the paper](https://doi.org/10.1016/S0140-6736(20)31180-6)."
    assert ex.find_ids(md).get("doi") == "10.1016/S0140-6736(20)31180-6", ex.find_ids(md)
    md2 = "DOI: [10.1126/scitranslmed.aab3719](https://doi.org/10.1126/scitranslmed.aab3719)"
    assert ex.find_ids(md2).get("doi") == "10.1126/scitranslmed.aab3719", ex.find_ids(md2)
    md3 = "DOI: [10.1016/S0140-6736(20)31180-6](https://doi.org/10.1016/S0140-6736(20)31180-6)."
    assert ex.find_ids(md3).get("doi") == "10.1016/S0140-6736(20)31180-6", ex.find_ids(md3)


def test_extract_styles(plugin_module):
    ex = plugin_module.extract
    bold_auth = ("3. **Rajkomar A, Oren E, Chen K, et al.** Scalable and accurate deep learning with electronic "
                 "health records. *NPJ Digital Medicine*. 2018;1:18.")
    assert ex.guess_first_author(bold_auth) == "Rajkomar", ex.guess_first_author(bold_auth)

    vn_styles = [  # reference styles common in Vietnamese journals
        ("B. I. Alzghoul, N. A. Abdullah (2015), Pain Management Practices by Nurses. Glob J Health Sci, 8, (6), 154-60.",
         "Alzghoul", "Pain Management Practices by Nurses"),
        ("Pan, Y., et al., Proposing re-classification of bile duct cancer and intrahepatic cholangiocarcinoma. "
         "Eur J Surg Oncol, 2025. 51(10): p. 110380.", "Pan",
         "Proposing re-classification of bile duct cancer and intrahepatic cholangiocarcinoma"),
        ("Ken Hayashi Shin-ichi Manabe, Koichi Yoshimura, Hiroyuki Kondo. Corneal endothelial damage after cataract "
         "surgery in eyes with pseudoexfoliation syndrome. Cataract Refract Surg 2013;39:881-7.", "Ken",
         "Corneal endothelial damage after cataract surgery in eyes with pseudoexfoliation syndrome"),
        # found on the pilot: initials and quoted words inside titles, titles ending in a capital
        ("McCarthy EF. The toxins of William B. Coley and the treatment of bone and soft-tissue sarcomas. "
         "Iowa Orthop J. 2006;26:154-8.", "McCarthy",
         "The toxins of William B. Coley and the treatment of bone and soft-tissue sarcomas"),
        ("Kroupa J. Definition of “polytrauma” and “polytraumatism”. Acta Chir Orthop Traumatol Cech. 1990;57(4):347-60.",
         "Kroupa", "Definition of “polytrauma” and “polytraumatism”"),
        ("Lee A, Kim B. Effects of vitamin D. Am J Clin Nutr. 2010;91(5):1-9.", "Lee", "Effects of vitamin D"),
        ("Ingram J, Cabral C, Hay AD and et al. Parents' information needs, self-efficacy and influences on "
         "consulting for childhood respiratory tract infections: a qualitative study. BMC Fam Pract. 2013;14:106.",
         "Ingram", "Parents' information needs, self-efficacy and influences on consulting for childhood "
                   "respiratory tract infections: a qualitative study"),
    ]
    for ref, fa, ti in vn_styles:
        assert ex.guess_first_author(ref) == fa, ex.guess_first_author(ref)
        assert ex.guess_title(ref) == ti, ex.guess_title(ref)


def test_extract_misc(plugin_module):
    ex = plugin_module.extract
    vf = plugin_module.verify
    sims = {vf.title_similarity("Growth of colour tumours in mice", "Growth of color tumours colours in mice")}
    assert round(sims.pop(), 4) == 0.8889

    _art = "A systematic review of primary care outcomes. Journal of Family Medicine. 2020;10:1-2. doi:10.1000/example"
    assert ex.guess_first_author(_art) is None, ex.guess_first_author(_art)

    swap = ("If you want the list strictly on prediction, I can swap #4 for the prospective multi-site validation "
            "of the TREWS early-warning system: Adams, Henry, Sridharan et al. (2022), *Nature Medicine* 28, "
            "1455-1460, DOI [10.1038/s41591-022-01894-0](https://doi.org/10.1038/s41591-022-01894-0).")
    assert ex.guess_first_author(swap) == "Adams", ex.guess_first_author(swap)
    assert ex.guess_first_author("See doi:10.1234/abc for details.") is None, \
        ex.guess_first_author("See doi:10.1234/abc for details.")

    for prose in ["Smith et al. (2020) showed that sleep improves memory in 300 older adults living alone.",
                  "In 2019 the team released version 3, which cut latency by 40% across all regions we tested."]:
        assert not ex.looks_like_reference(prose), prose[:40]

    agent_list = """Here are key papers:

- **Attention Is All You Need** (Vaswani et al., 2017), NeurIPS — introduced the Transformer.
- **Language Models are Few-Shot Learners** — Brown et al., 2020.
- “Deep residual learning for image recognition” by He, Zhang, Ren & Sun (2016).
- Transformers changed NLP in 2017 and are now everywhere in industry and research.
"""
    al = ex.extract_citations(agent_list)
    assert len(al) == 3, [c.get("title") for c in al]
    assert al and al[0].get("title") == "Attention Is All You Need", al and al[0].get("title")
    assert al and al[0].get("first_author") in (None, "Vaswani"), al and al[0]
    assert ex.guess_title(
        "Smith, J., & Lee, K. (2019). Sleep and memory in older adults. *Journal of Aging Research*, 12(3), 45-67."
    ) == "Sleep and memory in older adults"

    for no_vol in ["Rizwan MS, Ahmad G, Ashraf D. Systemic risk: The impact of COVID-19. Finance Research Letters. 2020.",
                   "Turner J, Zeniou A. Technique and outcome of post-mastectomy chest wall radiotherapy. Br J Radiol. 2016:20160060.",
                   "Rizwan, M. S., & Ahmad, G. (2020). Systemic risk: The impact of COVID-19. Finance Research Letters."]:
        assert ex.looks_like_reference(no_vol), no_vol[:40]
    for prose in ["Smith J said we should meet again in 2021 to discuss the results with everyone.",
                  "Lee K, our analyst, reviewed it. The 2024 numbers look fine overall for the quarter."]:
        assert not ex.looks_like_reference(prose), prose[:40]

    assert ex.tokens("LEUKÆMIA IN BENZENE WORKERS") == ["leukaemia", "in", "benzene", "workers"]
    yt = ex.extract_citations(
        "1. Denniston M, Jiles R. Chronic hepatitis C virus infection in the United States, "
        "National Health and Nutrition Examination Survey 2003 to 2010. Ann Intern Med. 2014;160:293-300."
    )
    assert vf.title_similarity("Leukemia in benzene workers", "LEUKÆMIA IN BENZENE WORKERS") >= 0.85
    assert yt and yt[0].get("year") == 2014, yt and yt[0].get("year")
    assert ex.extract_citations("The meeting is on 12 May 2026. Bring the 2025 budget.") == []


def test_bibtex(plugin_module):
    ex = plugin_module.extract
    bib = """@article{jumper2021,
  title = {Highly accurate protein structure prediction with {AlphaFold}},
  author = {Jumper, John and Evans, Richard},
  journal = {Nature}, year = {2021}, doi = {10.1038/s41586-021-03819-2}}
@inproceedings{vaswani2017, title="Attention is all you need", author="Ashish Vaswani and Noam Shazeer",
  booktitle={NeurIPS}, year=2017, eprint={1706.03762}, archivePrefix={arXiv}}"""
    b = ex.parse_bibtex(bib)
    assert len(b) == 2, len(b)
    assert b[0].get("title") == "Highly accurate protein structure prediction with AlphaFold"
    assert b[0].get("first_author") == "Jumper"
    assert b[1].get("first_author") == "Vaswani"
    assert b[1].get("arxiv") == "1706.03762"


# ------------------------------------------------------------------ verdicts (fake registry)
def rec(title, fam, year, doi=None, notices=None, **kw):
    r = {"source": "crossref", "doi": doi, "title": title, "authors": [{"family": fam, "full": f"{fam} A"}],
         "years": [year], "journal": "J", "type": "journal-article", "notices": notices or []}
    r.update(kw)
    return r


class FakeClientBound:
    """FakeClient whose exceptions and cache come from the loaded plugin's sources module."""

    def __init__(self, plugin_module, down: bool = False):
        self.src = plugin_module.sources
        self.down = down
        self.cache = self.src.Cache(None)
        self.by_doi = {
            "10.1234/real": rec("Sleep duration and mortality in older adults", "Kim", 2019, "10.1234/real"),
            "10.1234/retracted": rec("Vitamin X cures everything", "Fraud", 2015, "10.1234/retracted",
                                     notices=[{"type": "retraction", "notice_doi": "10.1234/notice", "year": 2017,
                                               "source": "retraction-watch"}]),
        }
        self.search_pool = list(self.by_doi.values())

    def doi(self, d):
        if self.down:
            raise self.src.NetError("timeout")
        if d.lower() in self.by_doi:
            return dict(self.by_doi[d.lower()])
        raise self.src.NotFound(d)

    crossref_work = doi

    def pubmed(self, p):
        raise self.src.NotFound(p)

    def arxiv(self, a):
        raise self.src.NotFound(a)

    def crossref_search(self, q, rows=5):
        if self.down:
            raise self.src.NetError("timeout")
        return [dict(r) for r in self.search_pool]

    def pubmed_title_search(self, t, limit=3):
        return []

    def arxiv_title_search(self, t, limit=3):
        return []


def test_verdicts_against_fake_registry(plugin_module):
    ex = plugin_module.extract
    vf = plugin_module.verify
    fc = FakeClientBound(plugin_module)

    def status_of(line, client=fc):
        c = ex.extract_citations(line)
        assert c, line
        return vf.check_one(c[0], client)

    cases = [
        ("verified (DOI)", "1. Kim A, Lee B. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.1234/real", "verified"),
        ("verified (search, no id)", "1. Kim A, Lee B. Sleep duration and mortality in older adults. J. 2019;1:1-2.", "verified"),
        ("id_not_found", "1. Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.1234/nope", "id_not_found"),
        ("wrong_id", "1. Doe J. Gut microbiome shifts after antibiotic exposure in infants. J. 2019;1:1-2. doi:10.1234/real", "wrong_id"),
        ("metadata_mismatch (year)", "1. Kim A. Sleep duration and mortality in older adults. J. 2012;1:1-2. doi:10.1234/real", "metadata_mismatch"),
        ("metadata_mismatch (author)", "1. Park Q. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.1234/real", "metadata_mismatch"),
        ("retracted", "1. Fraud A. Vitamin X cures everything. J. 2015;1:1-2. doi:10.1234/retracted", "retracted"),
        ("not_found", "1. Roe Z. Quantum cats reduce readmissions in a randomized trial. J. 2023;5:e1-e9.", "not_found"),
    ]
    for name, line, want in cases:
        got = status_of(line)
        assert got["status"] == want, f"{name}: {got['status']} {got['issues']}"

    r = status_of("If useful, I can also add Kim, Lee et al. (2019), DOI 10.1234/real.")
    assert r["status"] == "verified", f"{r['status']} {r['issues']}"
    r = status_of("If useful, I can also add Doe, Roe et al. (2012), DOI 10.1234/real.")
    assert r["status"] == "wrong_id", f"{r['status']} {r['issues']}"

    r = status_of("1. Roe Z. Quantum cats. J. 2023;5:e1-e9.")
    assert r["status"] == "unchecked", f"{r['status']} {r['issues']}"
    assert "title too short" in r["issues"][-1]

    r = status_of("1. Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.1234/nope")
    assert (r.get("suggestion") or {}).get("doi") == "10.1234/real", r.get("suggestion")

    down = FakeClientBound(plugin_module, down=True)
    r = status_of("1. Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.1234/real", down)
    assert r["status"] == "unchecked", r["status"]
    r = status_of("1. Roe Z. Quantum cats reduce readmissions in a randomized trial. J. 2023;5:e1-e9.", down)
    assert r["status"] == "unchecked", r["status"]

    # regressions found by the benchmark (bench/RESULTS.md, first run)
    special = FakeClientBound(plugin_module)
    special.crossref_search = lambda q, rows=5: [
        rec("Sleep duration and mortality in older adults", "Kendall-Tackett", 2000,
            authors=[{"family": "Kendall-Tackett", "full": "Kathleen A Kendall-Tackett"}])
    ]
    r = vf.check_one({"raw": "Kendall-Tackett K. X. J. 2000.", "first_author": "Kendall-Tackett", "year": 2000,
                      "title": "Sleep duration and mortality in older adults"}, special)
    assert r["status"] == "verified", r
    assert vf._name_match("Eniko", "E.T. Enikov") == "spelling" and vf._name_match("Smith", "John Jones") == ""

    sici = "French D. Longitudinal tracking. J Strength Cond Res. 2004;18:101-7. doi:10.1519/1533-4287(2004)018<0101:LTOMPC>2.0.CO;2"
    assert ex.find_ids(sici).get("doi") == "10.1519/1533-4287(2004)018<0101:LTOMPC>2.0.CO;2", ex.find_ids(sici)
    assert ex.find_ids("<a href=x>10.1234/abc.5</a>").get("doi") == "10.1234/abc.5"
    assert vf.title_similarity(
        "The pathology of dry eye",
        "The pathology of dry eye: the interaction between the ocular surface and lacrimal glands",
    ) >= 0.85
    assert vf.title_similarity(
        "Short-chain fatty acid inhibitors of in lung development and tumorigenesis", "Short Chain Fatty Acid"
    ) < 0.85
    assert vf.title_similarity(
        "Genetic aspects pediatric B-cell acute lymphoblastic leukemia",
        "Genetic Alterations of Pediatric Acute Lymphoblastic Leukemia",
    ) < 0.85

    summary = vf.check_all(ex.extract_citations("\n".join(c[1] for c in cases)), fc)
    assert summary["problems"] == 6, summary["counts"]


# ------------------------------------------------------------------ hook (SDK model.output)
def test_hook_with_testhost(plugin_module):
    http = FakeHttp(registry_routes())
    services = FakeServices(http=http)
    with TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID) as host:
        assert host.fire_hook("transform_llm_output", _payload("Sure, the meeting is at 3pm.")) == [None]
        assert host.fire_hook("transform_llm_output", _payload(CLEAN_REPLY)) == [None]
        out = host.fire_hook("transform_llm_output", _payload(BAD_REPLY))[0]
        assert isinstance(out, str) and out.startswith(BAD_REPLY) and "**Citation Guard**" in out
        assert host.fire_hook("transform_llm_output", _payload(out)) == [None]
        assert http.requests, "the hook must use services.http, not a direct transport"


def test_hook_settings(plugin_module):
    http = FakeHttp(registry_routes())
    with TestHost(plugin_module.plugin, services=FakeServices(http=http, settings={"guard_replies": False}),
                  plugin_id=PLUGIN_ID) as host:
        assert host.fire_hook("transform_llm_output", _payload(BAD_REPLY)) == [None]

    with TestHost(plugin_module.plugin, services=FakeServices(http=http, settings={"announce_clean": True}),
                  plugin_id=PLUGIN_ID) as host:
        out = host.fire_hook("transform_llm_output", _payload(CLEAN_REPLY))[0]
        assert out == CLEAN_REPLY.rstrip() + (
            "\n\n**Citation Guard**: all 1 reference(s) verified against Crossref/PubMed/arXiv."
        ), out


# ------------------------------------------------------------------ tool (SDK)
def test_tool_verify_citations(plugin_module):
    http = FakeHttp(registry_routes())
    with TestHost(plugin_module.plugin, services=FakeServices(http=http), plugin_id=PLUGIN_ID) as host:
        data = host.call_tool("verify_citations", {"text": CLEAN_REPLY})
        assert data["success"] is True
        assert data["checked"] == 1
        assert data["counts"] == {"verified": 1}
        assert data["results"][0]["status"] == "verified"
        assert data["legend"]["verified"] == "verified"
        assert data["legend"]["unchecked"] == "could not be checked"
        # registry cache persisted under the plugin data dir
        assert (Path(host.services.data_dir) / "registry_cache.json").is_file()

        empty = host.call_tool("verify_citations", {"text": "The meeting is at 3pm."})
        assert empty["success"] is True and empty["checked"] == 0
        assert "No checkable references found" in empty["note"]

        retracted = host.call_tool(
            "verify_citations",
            {"text": "1. Fraud A. Vitamin X cures everything. J. 2015;1:1-2. doi:10.1234/retracted"},
        )
        assert retracted["results"][0]["status"] == "retracted"
        assert "retraction notice 10.1234/notice (2017) via Retraction Watch" in retracted["results"][0]["issues"]

        missing = host.call_tool(
            "verify_citations",
            {"text": "1. Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.1234/nope"},
        )
        item = missing["results"][0]
        assert item["status"] == "id_not_found"
        assert item["suggestion"]["doi"] == "10.1234/real"
        assert "a work with this title exists under a different identifier" in item["issues"]


def test_tool_validation(plugin_module):
    http = FakeHttp(registry_routes())
    with TestHost(plugin_module.plugin, services=FakeServices(http=http), plugin_id=PLUGIN_ID) as host:
        r = host.call_tool("verify_citations", {"text": ""})
        assert isinstance(r, ToolError) and r.message == "text must be a non-empty string"
        big = host.call_tool("verify_citations", {"text": "x" * 200_001})
        assert isinstance(big, ToolError) and big.message == "text exceeds the 200,000 character limit"
        assert big.details["max_chars"] == 200_000
        with pytest.raises(ArgumentError):
            host.call_tool("verify_citations", {})
        with pytest.raises(ArgumentError):
            host.call_tool("verify_citations", {"text": "x", "max_items": 201})
        with pytest.raises(ArgumentError):
            host.call_tool("verify_citations", {"text": "x", "max_items": 0})


# ------------------------------------------------------------------ transport: block pages, back-off
BLOCK_PAGE = "<!DOCTYPE html><html><title>NCBI - WWW Error Blocked Diagnostic</title>Access Denied</html>"


def test_transport_block_page(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "eutils.ncbi.nlm.nih.gov", text_response(BLOCK_PAGE))])
    tc = src.Client(cache=src.Cache(None), http=http)
    with pytest.raises(src.NetError) as excinfo:
        tc.pubmed("26346497")
    assert "refused" in str(excinfo.value), str(excinfo.value)
    assert not tc.cache.data, list(tc.cache.data)[:1]
    n = len(http.requests)
    with pytest.raises(src.NetError):
        tc.pubmed_title_search("deep learning for early detection of sepsis")
    assert len(http.requests) == n, len(http.requests) - n


def test_transport_stale_cached_error_page_refetched(plugin_module):
    src = plugin_module.sources
    stale = src.Cache(None)
    stale.put("application/json https://eutils.ncbi.nlm.nih.gov/x", BLOCK_PAGE)
    http = FakeHttp([("GET", "eutils.ncbi.nlm.nih.gov/x", json_response({"ok": 1}))])
    assert src.Client(cache=stale, http=http)._get("https://eutils.ncbi.nlm.nih.gov/x") == '{"ok": 1}'


def test_transport_arxiv_error_pages(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "export.arxiv.org", text_response("<!DOCTYPE html><html><body>arXiv is down</body></html>"))])
    ac = src.Client(cache=src.Cache(None), http=http)
    with pytest.raises(src.NetError):
        ac.arxiv("2101.00001")
    assert not ac.cache.data, list(ac.cache.data)[:1]

    http = FakeHttp([("GET", "export.arxiv.org", atom_response(
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/api/errors#bad_query</id>'
        "<title>Error</title></entry></feed>"
    ))])
    ec = src.Client(cache=src.Cache(None), http=http)
    with pytest.raises(src.NetError):
        ec.arxiv_title_search("attention is all you need transformer")
    assert not ec.cache.data, list(ec.cache.data)[:1]


def test_transport_http_failure_is_unchecked(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "api.crossref.org", HttpError("The request failed (ConnectError)", "failed"))])
    client = src.Client(cache=src.Cache(None), http=http)
    with pytest.raises(src.NetError):
        client.crossref_work("10.1234/real")
    # and through the verdict layer: never reported as fake
    ex, vf = plugin_module.extract, plugin_module.verify
    cits = ex.extract_citations("1. Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.1234/real")
    result = vf.check_one(cits[0], client)
    assert result["status"] == "unchecked", result
    assert plugin_module.render.LABEL["unchecked"] == "could not be checked"


def test_user_agent_version_matches_plugin_yaml(plugin_module):
    src = plugin_module.sources
    version = re.search(r'^version:\s*"?([^"\s]+)"?', (HERE.parent / "plugin.yaml").read_text(), re.M)
    assert version and version.group(1) == src.VERSION, src.VERSION
    assert src.USER_AGENT.startswith(f"citation-guard/{src.VERSION}")
    assert "Eva plugin" in src.USER_AGENT


# ------------------------------------------------------------------ /citecheck path
def test_command_paths(plugin_module):
    cg = plugin_module
    ctx = SimpleNamespace(session=SimpleNamespace(cwd=str(HERE)))
    assert cg._resolve_user_path(ctx, "fixtures_mixed.md") == HERE / "fixtures_mixed.md"
    assert cg._resolve_user_path(ctx, "/tmp/x.md") == Path("/tmp/x.md")
    assert cg._resolve_user_path(None, "a.md") == Path.cwd() / "a.md"

    http = FakeHttp(registry_routes(empty_search=True))
    services = FakeServices(cwd=HERE, http=http)
    with TestHost(cg.plugin, services=services, plugin_id=PLUGIN_ID) as host:
        report = host.run_command("citecheck", "fixtures_mixed.md")
        assert isinstance(report, str)
        assert "Citation check: fixtures_mixed.md" in report, report[:120]
        missing = host.run_command("citecheck", "no_such_file.md")
        assert missing.startswith("File not found:"), missing
        usage = host.run_command("citecheck", "")
        assert usage.startswith("Usage: /citecheck"), usage
        assert http.requests, "the command must use services.http"


def test_command_docx(plugin_module, tmp_path):
    cg = plugin_module
    simple = tmp_path / "simple.docx"
    with zipfile.ZipFile(simple, "w") as z:
        z.writestr(
            "word/document.xml",
            "<w:document><w:body><w:p><w:r><w:t>Hello &amp; world</w:t></w:r></w:p></w:body></w:document>",
        )
    assert "Hello & world" in cg._read_docx(simple)

    refs = tmp_path / "refs.docx"
    with zipfile.ZipFile(refs, "w") as z:
        z.writestr(
            "word/document.xml",
            "<w:document><w:body><w:p><w:r><w:t>1. Kim A. Sleep duration and mortality in older adults. "
            "J. 2019;1:1-2. doi:10.1234/nope</w:t></w:r></w:p></w:body></w:document>",
        )
    http = FakeHttp(registry_routes(empty_search=True))
    with TestHost(cg.plugin, services=FakeServices(cwd=tmp_path, http=http), plugin_id=PLUGIN_ID) as host:
        report = host.run_command("citecheck", "refs.docx")
        assert "Citation check: refs.docx" in report, report[:120]
