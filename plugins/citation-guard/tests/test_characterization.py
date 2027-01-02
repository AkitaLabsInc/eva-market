"""Characterization tests pinning citation-guard's public contract.

These were written against the pre-rewrite (0.2.0) plugin and describe the
behaviour promised by README.md: tool/hook/command surfaces, identifier
recognition rules, registry lookups through a fake HTTP layer, verdict and
footer logic, and error shapes. Everything runs offline through ``FakeHttp``
(bytes bodies) — no network.

Two tests pin bugs found while characterizing (both fixed by the rewrite):
  * a bare identifier line ("PMID: 1234", "doi:10....") was given that label
    as its "first author";
  * a malformed Crossref search payload (``items`` not a list) escaped as
    ``AttributeError`` instead of the transport's ``NetError``.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from conftest import PLUGIN_ID, FakeHttp, atom_response, json_response, text_response

# ---------------------------------------------------------------- fake data
WORK = {
    "DOI": "10.0000/sleep.1",
    "title": ["Sleep duration and mortality in older adults"],
    "author": [{"given": "A", "family": "Kim"}, {"given": "B", "family": "Lee"}],
    "issued": {"date-parts": [[2019]]},
    "container-title": ["Journal of Sleep"],
    "type": "journal-article",
}
RETRACTED_WORK = {
    "DOI": "10.0000/retracted.1",
    "title": ["Vitamin X cures everything"],
    "author": [{"given": "A", "family": "Fraud"}],
    "issued": {"date-parts": [[2015]]},
    "container-title": ["Journal of Sleep"],
    "type": "journal-article",
    "updated-by": [
        {"type": "retraction", "DOI": "10.0000/notice.1",
         "updated": {"date-parts": [[2017]]}, "source": "retraction-watch"}
    ],
}
CONCERN_WORK = {
    "DOI": "10.0000/concern.1",
    "title": ["Sleep duration and mortality in older adults"],
    "author": [{"given": "A", "family": "Kim"}],
    "issued": {"date-parts": [[2019]]},
    "container-title": ["Journal of Sleep"],
    "type": "journal-article",
    "updated-by": [
        {"type": "expression-of-concern", "DOI": "10.0000/coe.1",
         "updated": {"date-parts": [[2020]]}, "source": "publisher"}
    ],
}
EMPTY_ATOM = '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
NOT_FOUND = json_response({"error": "not found"}, status=404)


def pubmed_summary(**over):
    rec = {
        "title": "Sleep duration and mortality in older adults",
        "authors": [{"name": "Kim A", "authtype": "Author"}],
        "articleids": [{"idtype": "doi", "value": "10.0000/SLEEP.1"}],
        "pubdate": "2019 Jan", "epubdate": "2018 Dec",
        "fulljournalname": "Journal of Sleep", "source": "J Sleep",
        "pubtype": ["Journal Article"],
    }
    rec.update(over)
    return {"result": {"777001": rec}}


def atom_with(title, arxiv_id="1706.03762"):
    return (
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        f"<id>http://arxiv.org/abs/{arxiv_id}v2</id><title> {title} </title>"
        "<published>2017-06-12T00:00:00Z</published>"
        "<author><name>Ashish Vaswani</name></author></entry></feed>"
    )


def char_routes(search_items=None, esummary=None, arxiv_atom=None, single=None):
    """Fake-registry routes; most specific fragments first (first match wins)."""
    routes = list(single or [])
    routes += [
        ("GET", "api.crossref.org/works/10.0000/sleep.1", json_response({"message": WORK})),
        ("GET", "api.crossref.org/works/10.0000/retracted.1", json_response({"message": RETRACTED_WORK})),
        ("GET", "api.crossref.org/works/10.0000/concern.1", json_response({"message": CONCERN_WORK})),
        ("GET", "api.crossref.org/works/10.", NOT_FOUND),
        ("GET", "doi.org/10.", NOT_FOUND),
        ("GET", "api.crossref.org/works?",
         json_response({"message": {"items": [WORK] if search_items is None else search_items}})),
        ("GET", "eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
         json_response({"esearchresult": {"idlist": []}})),
        ("GET", "eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
         json_response(esummary if esummary is not None else {"result": {}})),
        ("GET", "export.arxiv.org/api/query",
         atom_response(arxiv_atom if arxiv_atom is not None else EMPTY_ATOM)),
    ]
    return routes


def make_client(plugin_module, routes, **kw):
    src = plugin_module.sources
    return src.Client(cache=src.Cache(None), http=FakeHttp(routes), **kw)


def payload(text):
    return {"response_text": text, "session_id": "it", "model": "none",
            "platform": "cli", "turn_id": "it-1"}


SLEEP_LINE = ("1. Kim A, Lee B. Sleep duration and mortality in older adults. "
              "Journal of Sleep. 2019;1:1-2. doi:10.0000/sleep.1")


# ---------------------------------------------------------------- identifiers
@pytest.mark.parametrize("text,want", [
    ("10.123/abc", None),                 # registrant prefix needs 4-9 digits
    ("10.1234/abc", "10.1234/abc"),
    ("10.123456789/abc", "10.123456789/abc"),
    ("10.1234567890/abc", None),          # 10 digits: not a DOI prefix
])
def test_char_doi_prefix_digit_bounds(plugin_module, text, want):
    assert plugin_module.extract.find_ids(text).get("doi") == want


def test_char_doi_trailing_punctuation_and_brackets(plugin_module):
    ex = plugin_module.extract
    assert ex.find_ids("doi:10.0000/example.1. Next sentence.").get("doi") == "10.0000/example.1"
    assert ex.find_ids("doi:10.0000/example.1,").get("doi") == "10.0000/example.1"
    assert ex.find_ids("(doi:10.0000/example.1)").get("doi") == "10.0000/example.1"
    # balanced parentheses are part of the DOI and survive
    assert ex.find_ids("doi:10.1016/S0140-6736(20)31180-6").get("doi") == "10.1016/S0140-6736(20)31180-6"
    assert ex.find_ids("(10.1016/S0140-6736(20)31180-6)").get("doi") == "10.1016/S0140-6736(20)31180-6"
    # markdown link text wins over the link target wrapper
    assert ex.find_ids("[10.0000/example.1](https://doi.org/10.0000/example.1)").get("doi") == "10.0000/example.1"
    assert ex.find_ids("<a href='x'>10.0000/example.1</a>").get("doi") == "10.0000/example.1"


def test_char_doi_in_doi_org_url_keeps_case(plugin_module):
    assert plugin_module.extract.find_ids("https://doi.org/10.0000/AbC").get("doi") == "10.0000/AbC"
    assert plugin_module.extract.find_ids("10.1519/1533-4287(2004)018<0101:X>2.0.CO;2").get("doi") == \
        "10.1519/1533-4287(2004)018<0101:X>2.0.CO;2"


def test_char_pmid_forms(plugin_module):
    ex = plugin_module.extract
    assert ex.find_ids("PMID: 1234").get("pmid") == "1234"
    assert ex.find_ids("PMID 123456789").get("pmid") == "123456789"
    assert ex.find_ids("PMID: 123") == {}
    assert ex.find_ids("PMID: 1234567890") == {}
    assert ex.find_ids("26346497") == {}                      # bare number is not a PMID
    assert ex.find_ids("https://pubmed.ncbi.nlm.nih.gov/26346497/").get("pmid") == "26346497"
    assert ex.find_ids("pubmed: 26346497") == {}              # needs the colonated label or URL


@pytest.mark.parametrize("text,want", [
    ("arXiv:1706.03762", "1706.03762"),
    ("arXiv:1706.03762v2", "1706.03762"),       # version suffix stripped
    ("arXiv:1706.0376", "1706.0376"),           # 4-digit suffix accepted
    ("arXiv:1706.037", None),                   # 3-digit suffix rejected
    ("arxiv.org/abs/1706.03762", "1706.03762"),
    ("arxiv.org/pdf/1706.03762.pdf", "1706.03762"),
    ("arXiv:cs.CL/0501001", "cs.CL/0501001"),   # old-style ids
    ("arXiv:hep-th/9901001", "hep-th/9901001"),
])
def test_char_arxiv_forms(plugin_module, text, want):
    assert plugin_module.extract.find_ids(text).get("arxiv") == want


def test_char_bare_id_lines_have_no_first_author(plugin_module):
    ex = plugin_module.extract
    assert ex.guess_first_author("doi:10.0000/example.1") is None
    assert ex.guess_first_author("PMID: 26346497") is None
    cits = ex.extract_citations("PMID: 26346497")
    assert cits and cits[0].get("pmid") == "26346497"
    assert "first_author" not in cits[0]


# ---------------------------------------------------------------- extraction
def test_char_year_guessing_rules(plugin_module):
    ex = plugin_module.extract
    assert ex.guess_year("Smith (2020a). Title of the paper.") == 2020
    assert ex.guess_year("Smith. Title thing. J. 2014;160:293-300.") == 2014
    survey = "Denniston M. Survey 2003 to 2010 of infection rates. Ann Intern Med. 2014;160:293-300."
    assert ex.guess_year(survey, "Survey 2003 to 2010 of infection rates") == 2014
    assert ex.guess_year("No year at all in this entry.") is None


def test_char_first_author_stopwords_and_initials(plugin_module):
    ex = plugin_module.extract
    assert ex.guess_first_author("The effects of sleep on memory. J. 2019;1:1-2.") is None
    assert ex.guess_first_author("A systematic review of outcomes. J. 2020;1:1-2.") is None
    assert ex.guess_first_author("J. Smith, Ageing well in old age. J. 2019;1:1-2.") == "Smith"
    assert ex.guess_first_author("See doi:10.0000/example.1 for details.") is None


def test_char_tokens_ligatures_and_stopwords(plugin_module):
    ex = plugin_module.extract
    assert ex.tokens("Æsop œuvre Straße LEUKÆMIA") == ["aesop", "oeuvre", "strasse", "leukaemia"]
    assert ex.content_tokens("Sleep and mortality in older adults") == \
        ["sleep", "mortality", "older", "adults"]


def test_char_extract_dedupes_identical_keeps_differing_year(plugin_module):
    ex = plugin_module.extract
    dup = ("1. Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.0000/sleep.1\n"
           "2. Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.0000/sleep.1")
    cits = ex.extract_citations(dup)
    assert len(cits) == 1 and cits[0]["label"] == "[1]"
    shifted = dup.replace("J. 2019", "J. 2020", 1)
    assert len(ex.extract_citations(shifted)) == 2


def test_char_extract_max_items_and_default_labels(plugin_module):
    ex = plugin_module.extract
    text = "\n".join(
        f"{i}. Kim A. Sleep duration and mortality in older adults study {i}. J. 2019;1:1-2. "
        f"doi:10.0000/s{i}" for i in range(1, 6))
    cits = ex.extract_citations(text, max_items=2)
    assert [c["label"] for c in cits] == ["[1]", "[2]"]
    loose = ex.extract_citations("Please cite doi:10.0000/loose.1 which supports this claim.")
    assert loose and loose[0]["label"] == "#1" and loose[0]["doi"] == "10.0000/loose.1"


def test_char_extract_reference_headings(plugin_module):
    ex = plugin_module.extract
    text = ("Intro prose here.\n\n## Bibliography\n"
            "1. Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2.\n"
            "2. Lee B. Deep learning for sepsis detection in emergency care. J. 2020;2:3-4.\n\n"
            "## Notes\nProse about 2021 results that should not become a citation entry today.\n")
    cits = ex.extract_citations(text)
    assert len(cits) == 2, cits
    assert cits[0].get("title") == "Sleep duration and mortality in older adults"
    bold = ex.extract_citations("**References**\n1. Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2.")
    assert len(bold) == 1


def test_char_bibtex_field_forms(plugin_module):
    ex = plugin_module.extract
    bib = ('@string{foo = "bar"}\n@comment{nothing here}\n'
           '@article{k1, title = {Sleep duration and mortality in older adults}, '
           'author = {Kim, A and Lee, B}, year = 2019, doi = {https://doi.org/10.0000/SLEEP.1}, '
           'pmid = {PMID: 777001}, eprint = {1706.03762v3}, archivePrefix = {arXiv}}\n')
    (cit,) = ex.parse_bibtex(bib)
    assert cit["label"] == "[k1]"
    assert cit["title"] == "Sleep duration and mortality in older adults"
    assert cit["first_author"] == "Kim"
    assert cit["year"] == 2019
    assert cit["doi"] == "10.0000/SLEEP.1"        # doi.org/ stripped, case kept here
    assert cit["pmid"] == "777001"               # non-digits stripped
    assert cit["arxiv"] == "1706.03762"          # version stripped


def test_char_bibtex_filtering_and_cap(plugin_module):
    ex = plugin_module.extract
    bib = ('@misc{drop, author = {Doe, J}, year = {2020}}\n'          # no title, no id -> dropped
           '@article{keep, title = {Only a title here}, eprint = {not-an-arxiv-id}}\n'
           '@article{k2, title = {Second title here}, author = {Roe, Z}}\n')
    out = ex.parse_bibtex(bib)
    assert [c["label"] for c in out] == ["[keep]", "[k2]"]
    assert "arxiv" not in out[0]                  # non-arXiv eprint ignored
    assert len(ex.parse_bibtex(bib, max_items=1)) == 1


# ---------------------------------------------------------------- Crossref / doi.org
def test_char_crossref_work_normalization(plugin_module):
    msg = {
        "DOI": "10.0000/SLEEP.1", "title": ["<i>Sleep</i> duration and mortality"],
        "subtitle": ["a cohort study"],
        "author": [{"given": "A", "family": "Kim"}, {"literal": "WHO Collaboration"}],
        "issued": {"date-parts": [[2019]]}, "created": {"date-parts": [[2025]]},
        "container-title": ["Journal of Sleep"], "type": "journal-article",
    }
    http = FakeHttp([("GET", "api.crossref.org/works/10.0000/SLEEP.1",
                      json_response({"message": msg}))])
    rec = make_client(plugin_module, http.routes).crossref_work("10.0000/SLEEP.1")
    assert rec["doi"] == "10.0000/sleep.1"                       # lowercased
    assert rec["title"] == "Sleep duration and mortality: a cohort study"
    assert rec["authors"] == [{"family": "Kim", "full": "A Kim"},
                              {"family": "Collaboration", "full": "WHO Collaboration"}]
    assert rec["years"] == [2019]                                # 'created' never used
    assert rec["source"] == "crossref" and rec["notices"] == []


def test_char_crossref_notices_normalization(plugin_module):
    msg = dict(WORK)
    msg["updated-by"] = [{"type": "Partial-Retraction", "DOI": "10.0000/pr.1",
                          "updated": {"date-parts": [[2021]]}, "source": "publisher"}]
    http = FakeHttp([("GET", "api.crossref.org/works/10.0000/sleep.1", json_response({"message": msg}))])
    rec = make_client(plugin_module, http.routes).crossref_work("10.0000/sleep.1")
    assert rec["notices"] == [{"type": "partial_retraction", "notice_doi": "10.0000/pr.1",
                               "year": 2021, "source": "publisher"}]


def test_char_doi_falls_back_to_doi_org(plugin_module):
    routes = [
        ("GET", "api.crossref.org/works/10.0000/dc.1", NOT_FOUND),
        ("GET", "doi.org/10.0000/dc.1", json_response({
            "DOI": "10.0000/DC.1", "title": ["DataCite registered title"],
            "author": [{"given": "D", "family": "Doe"}], "issued": {"date-parts": [[2021]]}})),
    ]
    client = make_client(plugin_module, routes)
    rec = client.doi("10.0000/dc.1")
    assert rec["source"] == "doi.org" and rec["doi"] == "10.0000/dc.1"
    assert rec["title"] == "DataCite registered title" and rec["years"] == [2021]
    assert client.http.urls() == [
        "https://api.crossref.org/works/10.0000/dc.1",
        "https://doi.org/10.0000/dc.1",
    ]


def test_char_doi_empty_crossref_message_falls_back(plugin_module):
    routes = [
        ("GET", "api.crossref.org/works/10.0000/e.1", json_response({"message": {}})),
        ("GET", "doi.org/10.0000/e.1", json_response(
            {"title": ["Fallback Title"], "author": [{"family": "Fallback"}]})),
    ]
    rec = make_client(plugin_module, routes).doi("10.0000/e.1")
    assert rec["source"] == "doi.org" and rec["doi"] == "10.0000/e.1"   # doi filled from the query
    assert rec["title"] == "Fallback Title"


def test_char_doi_both_agencies_404_is_notfound(plugin_module):
    src = plugin_module.sources
    client = make_client(plugin_module, char_routes())
    with pytest.raises(src.NotFound):
        client.doi("10.0000/nope.1")


def test_char_doi_org_html_error_page_is_neterror(plugin_module):
    src = plugin_module.sources
    routes = [
        ("GET", "api.crossref.org/works/10.0000/x.1", NOT_FOUND),
        ("GET", "doi.org/10.0000/x.1", text_response("<html>please wait</html>")),
    ]
    client = make_client(plugin_module, routes)
    with pytest.raises(src.NetError):
        client.doi("10.0000/x.1")
    # the html page itself is never cached (only the earlier Crossref 404 marker is)
    assert all(value[1] != "<html>please wait</html>" for value in client.cache.data.values())
    assert not any("doi.org" in key for key in client.cache.data)


def test_char_crossref_search_params_score_and_mailto(plugin_module):
    src = plugin_module.sources
    item = dict(WORK, score=9.5)
    http = FakeHttp([("GET", "api.crossref.org/works?", json_response({"message": {"items": [item]}}))])
    out = src.Client(cache=src.Cache(None), http=http).crossref_search("sleep duration", rows=3)
    assert out[0]["score"] == 9.5 and out[0]["doi"] == "10.0000/sleep.1"
    q = parse_qs(urlparse(http.urls()[0]).query)
    assert q["query.bibliographic"] == ["sleep duration"] and q["rows"] == ["3"]
    assert "DOI" in q["select"][0] and "updated-by" in q["select"][0]
    assert "mailto" not in q

    http2 = FakeHttp([("GET", "api.crossref.org/works?", json_response({"message": {"items": []}}))])
    src.Client(cache=src.Cache(None), http=http2, mailto="a@b.example").crossref_search("sleep duration")
    assert parse_qs(urlparse(http2.urls()[0]).query)["mailto"] == ["a@b.example"]


def test_char_crossref_search_malformed_items_is_neterror(plugin_module):
    src = plugin_module.sources
    for bad_items in ({"DOI": "10.0000/x.1"}, ["not-a-dict"]):
        http = FakeHttp([("GET", "api.crossref.org/works?",
                          json_response({"message": {"items": bad_items}}))])
        with pytest.raises(src.NetError):
            src.Client(cache=src.Cache(None), http=http).crossref_search("sleep duration mortality")


def test_char_crossref_search_missing_items_is_empty(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "api.crossref.org/works?", json_response({"message": {}}))])
    assert src.Client(cache=src.Cache(None), http=http).crossref_search("sleep duration mortality") == []


# ---------------------------------------------------------------- PubMed / arXiv
def test_char_pubmed_normalization(plugin_module):
    payload_ = pubmed_summary(authors=[{"name": "Kim A", "authtype": "Author"},
                                       {"name": "Editor E", "authtype": "Editor"},
                                       {"name": "Lee B", "authtype": "Author"}])
    rec = make_client(plugin_module, char_routes(esummary=payload_)).pubmed("777001")
    assert rec["source"] == "pubmed" and rec["pmid"] == "777001"
    assert rec["doi"] == "10.0000/sleep.1"                       # lowercased
    assert rec["title"] == "Sleep duration and mortality in older adults"
    assert rec["authors"] == [{"family": "Kim", "full": "Kim A"}, {"family": "Lee", "full": "Lee B"}]
    assert rec["years"] == [2018, 2019]                          # epub + print, sorted unique
    assert rec["journal"] == "Journal of Sleep" and rec["retracted"] is False


def test_char_pubmed_notfound_on_error_and_missing(plugin_module):
    src = plugin_module.sources
    for payload_ in ({"result": {"123": {"error": "cannot get document summary"}}}, {"result": {}}):
        http = FakeHttp([("GET", "eutils", json_response(payload_))])
        with pytest.raises(src.NotFound):
            src.Client(cache=src.Cache(None), http=http).pubmed("123")


def test_char_pubmed_title_search_terms_and_short_title(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "esearch", json_response({"esearchresult": {"idlist": ["1", "2"]}}))])
    client = src.Client(cache=src.Cache(None), http=http)
    assert client.pubmed_title_search("sleep and mortality") == []     # <3 long content words
    assert http.requests == []
    assert client.pubmed_title_search("Sleep duration and mortality in older adults") == ["1", "2"]
    term = parse_qs(urlparse(http.urls()[0]).query)["term"][0]
    assert term == "sleep[ti] AND duration[ti] AND mortality[ti] AND older[ti] AND adults[ti]"


def test_char_pubmed_retracted_flag(plugin_module):
    payload_ = pubmed_summary(pubtype=["Journal Article", "Retracted Publication"])
    rec = make_client(plugin_module, char_routes(esummary=payload_)).pubmed("777001")
    assert rec["retracted"] is True and "Retracted Publication" in rec["type"]


def test_char_arxiv_normalization(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "export.arxiv.org", atom_response(atom_with("Attention is all you need")))])
    rec = src.Client(cache=src.Cache(None), http=http).arxiv("1706.03762")
    assert rec == {"source": "arxiv", "arxiv": "1706.03762", "doi": None,
                   "title": "Attention is all you need",
                   "authors": [{"family": "Vaswani", "full": "Ashish Vaswani"}],
                   "years": [2017], "journal": "arXiv", "type": "preprint"}


def test_char_arxiv_empty_and_error_feeds_are_notfound(plugin_module):
    src = plugin_module.sources
    empty = FakeHttp([("GET", "export.arxiv.org", atom_response(EMPTY_ATOM))])
    with pytest.raises(src.NotFound):
        src.Client(cache=src.Cache(None), http=empty).arxiv("1706.03762")
    err = FakeHttp([("GET", "export.arxiv.org", atom_response(
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/api/errors#bad</id>'
        "<title>Error</title></entry></feed>"))])
    with pytest.raises(src.NetError):      # error feed is an error page at the transport layer
        src.Client(cache=src.Cache(None), http=err).arxiv_title_search("attention is all you need")


def test_char_arxiv_malformed_xml_is_neterror(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "export.arxiv.org",
                      atom_response('<feed xmlns="http://www.w3.org/2005/Atom"><entry>'))])
    with pytest.raises(src.NetError):
        src.Client(cache=src.Cache(None), http=http).arxiv("1706.03762")


def test_char_arxiv_title_search_query_and_short(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "export.arxiv.org", atom_response(EMPTY_ATOM))])
    client = src.Client(cache=src.Cache(None), http=http)
    assert client.arxiv_title_search("attention is all") == []
    assert http.requests == []
    assert client.arxiv_title_search("Attention is all you need") == []
    q = parse_qs(urlparse(http.urls()[0]).query)
    assert q["search_query"] == ["ti:attention AND ti:all AND ti:you AND ti:need"]
    assert q["max_results"] == ["3"]


# ---------------------------------------------------------------- transport
def test_char_transport_404_cached_marker_no_second_request(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "api.crossref.org/works/10.0000/g.1", NOT_FOUND)])
    client = src.Client(cache=src.Cache(None), http=http)
    for _ in range(2):
        with pytest.raises(src.NotFound):
            client.crossref_work("10.0000/g.1")
    assert len(http.requests) == 1
    assert list(client.cache.data.values())[0][1] == "__404__"


def test_char_transport_410_is_notfound(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "eutils", json_response({}, status=410))])
    with pytest.raises(src.NotFound):
        src.Client(cache=src.Cache(None), http=http).pubmed("123")


def test_char_transport_403_backs_off_host(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "api.crossref.org", json_response({}, status=403))])
    client = src.Client(cache=src.Cache(None), http=http)
    with pytest.raises(src.NetError, match="HTTP 403"):
        client.crossref_work("10.0000/a.1")
    with pytest.raises(src.NetError, match="not retried"):
        client.crossref_work("10.0000/b.1")
    assert len(http.requests) == 1


def test_char_transport_500_then_success_retries(plugin_module):
    src = plugin_module.sources
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        return json_response({}, status=500) if calls["n"] == 1 else json_response({"message": WORK})

    http = FakeHttp([("GET", "api.crossref.org/works/10.0000/sleep.1", flaky)])
    rec = src.Client(cache=src.Cache(None), http=http).crossref_work("10.0000/sleep.1")
    assert rec["doi"] == "10.0000/sleep.1" and calls["n"] == 2


def test_char_transport_429_exhaustion_backs_off(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "api.crossref.org", json_response({}, status=429))])
    client = src.Client(cache=src.Cache(None), http=http)
    with pytest.raises(src.NetError):
        client.crossref_work("10.0000/a.1")
    assert len(http.requests) == 2                       # one retry, then it gives up
    with pytest.raises(src.NetError, match="not retried"):
        client.crossref_work("10.0000/b.1")
    assert len(http.requests) == 2


def test_char_transport_invalid_json_200_not_cached(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "api.crossref.org", text_response("not json at all"))])
    client = src.Client(cache=src.Cache(None), http=http)
    with pytest.raises(src.NetError, match="error page"):
        client.crossref_work("10.0000/a.1")
    assert client.cache.data == {} and len(http.requests) == 2   # retried once, never cached


def test_char_transport_no_http_service_is_neterror(plugin_module):
    src = plugin_module.sources
    client = src.Client(cache=src.Cache(None), http=None)
    with pytest.raises(src.NetError, match="no HTTP service"):
        client.crossref_work("10.0000/a.1")


def test_char_request_headers_and_timeout_plumbing(plugin_module):
    src = plugin_module.sources
    http = FakeHttp([("GET", "api.crossref.org/works/10.0000/sleep.1", json_response({"message": WORK}))])
    src.Client(cache=src.Cache(None), http=http, timeout=3.25).crossref_work("10.0000/sleep.1")
    req = http.requests[0]
    assert req["timeout"] == 3.25
    assert req["headers"]["User-Agent"].startswith("citation-guard/")
    assert "Eva plugin" in req["headers"]["User-Agent"]
    assert req["headers"]["Accept"] == "application/json"


def test_char_ncbi_params_only_when_configured(plugin_module):
    src = plugin_module.sources
    plain = FakeHttp([("GET", "eutils", json_response(pubmed_summary()))])
    src.Client(cache=src.Cache(None), http=plain).pubmed("777001")
    q = parse_qs(urlparse(plain.urls()[0]).query)
    assert q["tool"] == ["citation-guard"] and "api_key" not in q and "email" not in q

    keyed = FakeHttp([("GET", "eutils", json_response(pubmed_summary()))])
    src.Client(cache=src.Cache(None), http=keyed, mailto="a@b.example",
               ncbi_api_key="deadbeef").pubmed("777001")
    q = parse_qs(urlparse(keyed.urls()[0]).query)
    assert q["api_key"] == ["deadbeef"] and q["email"] == ["a@b.example"]


def test_char_cache_roundtrip_expiry_and_corrupt_file(plugin_module, tmp_path):
    src = plugin_module.sources
    path = tmp_path / "sub" / "cache.json"
    cache = src.Cache(path)
    cache.put("k", {"a": 1})
    cache.flush()
    assert path.is_file()
    assert src.Cache(path).get("k") == {"a": 1}
    cache.data["k"] = [0, {"a": 1}]                  # backdate past the TTL
    assert cache.get("k") is None
    bad = tmp_path / "bad.json"
    bad.write_text("not json{{", encoding="utf-8")
    assert src.Cache(bad).data == {}


# ---------------------------------------------------------------- verdicts over HTTP
def test_char_verdict_pmid_rescues_missing_doi(plugin_module):
    vf = plugin_module.verify
    client = make_client(plugin_module, char_routes(esummary=pubmed_summary()))
    cit = {"raw": "Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. "
                  "doi:10.0000/nope.1 PMID: 777001",
           "doi": "10.0000/nope.1", "pmid": "777001", "label": "[1]",
           "title": "Sleep duration and mortality in older adults", "year": 2019, "first_author": "Kim"}
    r = vf.check_one(cit, client)
    assert r["status"] == "verified" and r["issues"] == []
    assert r["registry"]["pmid"] == "777001"
    assert r["registry"]["url"] == "https://doi.org/10.0000/sleep.1"   # doi URL wins in the brief


def test_char_verdict_wrong_id_via_pmid(plugin_module):
    vf = plugin_module.verify
    other = pubmed_summary(title="Deep learning for sepsis detection in emergency care",
                           authors=[{"name": "Roe Z", "authtype": "Author"}],
                           pubdate="2020 Jan", epubdate="",
                           articleids=[{"idtype": "doi", "value": "10.0000/other.1"}])
    client = make_client(plugin_module, char_routes(esummary=other))
    cit = {"raw": "Doe J. Gut microbiome shifts after antibiotic exposure. J. 2019;1:1-2. PMID: 777001",
           "pmid": "777001", "label": "[1]",
           "title": "Gut microbiome shifts after antibiotic exposure", "year": 2019, "first_author": "Doe"}
    r = vf.check_one(cit, client)
    assert r["status"] == "wrong_id"
    assert r["issues"] == ["PMID 777001 resolves to a different work"]
    assert r["registry"]["title"] == "Deep learning for sepsis detection in emergency care"


def test_char_verdict_wrong_id_via_arxiv(plugin_module):
    vf = plugin_module.verify
    client = make_client(plugin_module, char_routes(arxiv_atom=atom_with("Attention is all you need")))
    cit = {"raw": "Doe J. Gut microbiome shifts after antibiotic exposure. arXiv:1706.03762",
           "arxiv": "1706.03762", "label": "[1]",
           "title": "Gut microbiome shifts after antibiotic exposure", "year": 2019, "first_author": "Doe"}
    r = vf.check_one(cit, client)
    assert r["status"] == "wrong_id"
    assert r["issues"] == ["arXiv 1706.03762 resolves to a different work"]
    assert r["registry"]["url"] == "https://arxiv.org/abs/1706.03762"


def test_char_verdict_second_author_is_mismatch(plugin_module):
    vf = plugin_module.verify
    cit = {"raw": "Lee B. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.0000/sleep.1",
           "doi": "10.0000/sleep.1", "label": "[1]",
           "title": "Sleep duration and mortality in older adults", "year": 2019, "first_author": "Lee"}
    r = vf.check_one(cit, make_client(plugin_module, char_routes()))
    assert r["status"] == "metadata_mismatch"
    assert r["issues"] == ["first author: cited 'Lee', registry lists 'A Kim' first"]


def test_char_verdict_author_spelling_variant_still_verified(plugin_module):
    vf = plugin_module.verify
    msg = dict(WORK, author=[{"given": "E T", "family": "Enikov"}])
    routes = [("GET", "api.crossref.org/works/10.0000/sleep.1", json_response({"message": msg}))]
    cit = {"raw": "Eniko A. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.0000/sleep.1",
           "doi": "10.0000/sleep.1", "label": "[1]",
           "title": "Sleep duration and mortality in older adults", "year": 2019, "first_author": "Eniko"}
    r = vf.check_one(cit, make_client(plugin_module, routes))
    assert r["status"] == "verified"
    assert r["issues"] == ["author spelling: cited 'Eniko', registry 'E T Enikov'"]


def test_char_verdict_cited_title_is_registry_prefix(plugin_module):
    vf = plugin_module.verify
    cit = {"raw": "Kim A. Sleep duration and mortality. J. 2019;1:1-2. doi:10.0000/sleep.1",
           "doi": "10.0000/sleep.1", "label": "[1]",
           "title": "Sleep duration and mortality", "year": 2019, "first_author": "Kim"}
    r = vf.check_one(cit, make_client(plugin_module, char_routes()))
    assert r["status"] == "verified" and r["issues"] == []


def test_char_verdict_no_title_id_author_year_agree(plugin_module):
    vf = plugin_module.verify
    cit = {"raw": "Kim et al. (2019), DOI 10.0000/sleep.1", "doi": "10.0000/sleep.1",
           "label": "[1]", "year": 2019, "first_author": "Kim"}
    r = vf.check_one(cit, make_client(plugin_module, char_routes()))
    assert r["status"] == "verified"
    assert r["issues"] == ["identifier, first author and year agree; no title given to compare"]


def test_char_search_early_exit_on_full_agreement(plugin_module):
    vf = plugin_module.verify
    client = make_client(plugin_module, char_routes())
    cit = {"raw": "Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2.",
           "label": "[1]", "title": "Sleep duration and mortality in older adults",
           "year": 2019, "first_author": "Kim"}
    r = vf.check_one(cit, client)
    assert r["status"] == "verified"
    urls = client.http.urls()
    assert len(urls) == 1 and "query.bibliographic" in urls[0] and "rows=8" in urls[0]
    assert not any("eutils" in u or "arxiv" in u for u in urls)


def test_char_search_falls_through_registries_on_disagreement(plugin_module):
    vf = plugin_module.verify
    client = make_client(plugin_module, char_routes())
    cit = {"raw": "Kim A. Sleep duration and mortality in older adults. J. 2012;1:1-2.",
           "label": "[1]", "title": "Sleep duration and mortality in older adults",
           "year": 2012, "first_author": "Kim"}
    r = vf.check_one(cit, client)
    assert r["status"] == "metadata_mismatch"
    assert r["issues"] == ["year: cited 2012, registry 2019"]
    urls = client.http.urls()
    assert sum("query.bibliographic" in u for u in urls) == 2     # plain + author/year pass
    assert any("Kim+2012" in u for u in urls)
    assert any("esearch.fcgi" in u for u in urls)                  # then PubMed
    assert any("export.arxiv.org" in u for u in urls)              # then arXiv


def test_char_search_short_title_is_unchecked_single_registry(plugin_module):
    vf = plugin_module.verify
    client = make_client(plugin_module, char_routes())
    cit = {"raw": "Roe Z. Quantum cats. J. 2023;5:e1-e9.", "label": "[1]",
           "title": "Quantum cats", "year": 2023, "first_author": "Roe"}
    r = vf.check_one(cit, client)
    assert r["status"] == "unchecked"
    assert r["issues"] == ["not in Crossref; title too short to search PubMed reliably"]
    urls = client.http.urls()
    assert len(urls) == 1 and "api.crossref.org/works?" in urls[0]


def test_char_verdict_concern_downgrades_verified(plugin_module):
    vf = plugin_module.verify
    cit = {"raw": "Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.0000/concern.1",
           "doi": "10.0000/concern.1", "label": "[1]",
           "title": "Sleep duration and mortality in older adults", "year": 2019, "first_author": "Kim"}
    r = vf.check_one(cit, make_client(plugin_module, char_routes()))
    assert r["status"] == "concern"
    assert r["issues"] == ["expression of concern 10.0000/coe.1"]


def test_char_verdict_pubmed_retracted_publication(plugin_module):
    vf = plugin_module.verify
    payload_ = pubmed_summary(pubtype=["Retracted Publication"])
    client = make_client(plugin_module, char_routes(esummary=payload_))
    cit = {"raw": "Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. PMID: 777001",
           "pmid": "777001", "label": "[1]",
           "title": "Sleep duration and mortality in older adults", "year": 2019, "first_author": "Kim"}
    r = vf.check_one(cit, client)
    assert r["status"] == "retracted"
    assert r["issues"] == ["PubMed lists it as a Retracted Publication"]


def test_char_verdict_retraction_lookup_failure_is_noted_not_fatal(plugin_module):
    vf = plugin_module.verify
    routes = [("GET", "api.crossref.org/works/10.0000/sleep.1", json_response({}, status=500))]
    client = make_client(plugin_module, char_routes(esummary=pubmed_summary(), single=routes))
    cit = {"raw": "Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. PMID: 777001",
           "pmid": "777001", "label": "[1]",
           "title": "Sleep duration and mortality in older adults", "year": 2019, "first_author": "Kim"}
    r = vf.check_one(cit, client)
    assert r["status"] == "verified"
    assert r["issues"] == ["retraction status could not be checked"]


def test_char_check_all_envelope_counts_and_order(plugin_module):
    vf = plugin_module.verify
    client = make_client(plugin_module, char_routes())
    cits = [
        {"raw": SLEEP_LINE, "doi": "10.0000/sleep.1", "label": "[1]",
         "title": "Sleep duration and mortality in older adults", "year": 2019, "first_author": "Kim"},
        {"raw": "Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.0000/nope.1",
         "doi": "10.0000/nope.1", "label": "[2]",
         "title": "Sleep duration and mortality in older adults", "year": 2019, "first_author": "Kim"},
    ]
    summary = vf.check_all(cits, client)
    assert summary["checked"] == 2 and summary["problems"] == 1
    assert summary["counts"] == {"id_not_found": 1, "verified": 1}
    assert list(summary["counts"]) == ["id_not_found", "verified"]     # severity order
    assert isinstance(summary["seconds"], float)
    first = summary["results"][0]
    assert first["cited"] == SLEEP_LINE[:240] and first["label"] == "[1]"


def test_char_check_all_time_budget_marks_unchecked(plugin_module):
    import threading

    src, vf = plugin_module.sources, plugin_module.verify

    class SlowClient:
        cache = src.Cache(None)

        def doi(self, d):
            threading.Event().wait(0.8)          # not patchable by the sleep stub
            raise src.NotFound(d)

        crossref_work = doi

        def pubmed(self, p):
            raise src.NotFound(p)

        def arxiv(self, a):
            raise src.NotFound(a)

        def crossref_search(self, q, rows=5):
            return []

        def pubmed_title_search(self, t, limit=3):
            return []

        def arxiv_title_search(self, t, limit=3):
            return []

    cit = {"raw": "Kim A. Title here. J. 2019. doi:10.0000/slow.1", "doi": "10.0000/slow.1",
           "label": "[1]", "title": "Title here", "year": 2019, "first_author": "Kim"}
    summary = vf.check_all([cit], SlowClient(), time_budget=0.05)
    assert summary["results"][0]["status"] == "unchecked"
    assert summary["results"][0]["issues"] == ["time budget exceeded"]
    assert summary["problems"] == 0 and summary["counts"] == {"unchecked": 1}


# ---------------------------------------------------------------- rendering
def _summary_fixture():
    return {"checked": 3, "seconds": 1.5, "problems": 1,
            "counts": {"verified": 1, "unchecked": 1, "wrong_id": 1},
            "results": [
                {"label": "[1]", "cited": "x" * 150, "status": "verified", "issues": [],
                 "registry": {"title": "T", "first_author_family": "Kim", "n_authors": 2,
                              "year": 2019, "journal": "J", "url": "https://doi.org/10.0000/x.1"}},
                {"label": "[2]", "cited": "bad ref cited here", "status": "wrong_id",
                 "issues": ["DOI 10.0000/y.1 resolves to a different work", "extra1", "extra2"],
                 "registry": {"title": "Other", "first_author_family": "Doe", "n_authors": 1,
                              "year": 2020, "journal": "J2", "url": "https://doi.org/10.0000/y.1"},
                 "suggestion": {"title": "Right", "first_author_family": "Kim", "n_authors": 3,
                                "year": 2019, "journal": "J", "url": "https://doi.org/10.0000/x.1"}},
                {"label": "[3]", "cited": "slow ref", "status": "unchecked",
                 "issues": ["registry unreachable: timeout"]},
            ]}


def test_char_render_labels_and_icons_cover_all_statuses(plugin_module):
    rn = plugin_module.render
    want = {"id_not_found", "wrong_id", "retracted", "not_found",
            "metadata_mismatch", "concern", "unchecked", "verified"}
    assert set(rn.ICON) == want and set(rn.LABEL) == want
    assert rn.ICON["wrong_id"] == "✗" and rn.ICON["not_found"] == "?"
    assert rn.ICON["metadata_mismatch"] == "⚠" and rn.ICON["unchecked"] == "·"
    assert rn.LABEL["wrong_id"] == "identifier points to a different work"
    assert rn.LABEL["unchecked"] == "could not be checked"


def test_char_render_footer_structure(plugin_module):
    rn = plugin_module.render
    out = rn.footer(_summary_fixture())
    lines = out.splitlines()
    assert lines[0] == "" and lines[1] == "---"
    assert lines[2] == ("**Citation Guard** checked 3 reference(s) against Crossref, PubMed "
                        "and arXiv in 1.5 s: 1 problem(s), 1 verified, 1 not checked.")
    assert lines[3] == "- ✗ **identifier points to a different work**: bad ref cited here"
    assert lines[4] == "  - DOI 10.0000/y.1 resolves to a different work"
    assert lines[5] == "  - extra1"                                   # max 2 issues
    assert "extra2" not in out and "slow ref" not in out              # unchecked not listed
    assert "- closest real record: Kim et al., 2019, “Right”, J — https://doi.org/10.0000/x.1" in out
    assert out.endswith("_Do not rely on flagged references until you have checked them yourself._")
    # a long cited string is truncated to 110 chars in a problem line
    long = {"checked": 1, "seconds": 0.1, "problems": 1, "counts": {"not_found": 1},
            "results": [{"label": "[1]", "cited": "y" * 150, "status": "not_found", "issues": ["nope"]}]}
    item = [ln for ln in rn.footer(long).splitlines() if ln.startswith("- ?")][0]
    assert item.endswith("...") and len(item.split(": ", 1)[1]) == 110


def test_char_render_report_ordering_and_lines(plugin_module):
    rn = plugin_module.render
    out = rn.report(_summary_fixture(), title="Citation check: ms.md")
    assert out.startswith("## Citation check: ms.md\n3 reference(s) checked in 1.5 s · ")
    # severity order: wrong_id first, unchecked before verified
    assert out.index("✗ [2]") < out.index("· [3]") < out.index("✓ [1]")
    assert "    - that identifier is: Doe, 2020, “Other”, J2 — https://doi.org/10.0000/y.1" in out
    assert "    - closest real record: Kim et al., 2019, “Right”, J — https://doi.org/10.0000/x.1" in out
    assert "    - cited: bad ref cited here" in out
    assert "    - registry: Kim et al., 2019, “T”, J — https://doi.org/10.0000/x.1" in out
    assert out.endswith("“Not found” can also mean the work is not indexed (books, local journals, reports).")


# ---------------------------------------------------------------- tool / hook / command
def test_char_tool_whitespace_bibtex_and_max_items(plugin_module):
    http = FakeHttp(char_routes())
    with TestHost(plugin_module.plugin, services=FakeServices(http=http), plugin_id=PLUGIN_ID) as host:
        r = host.call_tool("verify_citations", {"text": "   \n  "})
        assert isinstance(r, ToolError) and r.message == "text must be a non-empty string"
        bib = ("@article{k, title={Sleep duration and mortality in older adults}, "
               "author={Kim, A}, year={2019}, doi={10.0000/sleep.1}}")
        data = host.call_tool("verify_citations", {"text": bib})
        assert data["results"][0]["status"] == "verified"
        two = SLEEP_LINE + "\n2. Kim A. Sleep duration and mortality in older adults. J. 2012;1:1-2. doi:10.0000/sleep.1"
        assert host.call_tool("verify_citations", {"text": two, "max_items": 1})["checked"] == 1


def test_char_tool_settings_timeout_and_invalid_max_items(plugin_module):
    http = FakeHttp(char_routes())
    services = FakeServices(http=http, settings={"request_timeout_s": 3.5, "max_items": "bogus"})
    with TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID) as host:
        data = host.call_tool("verify_citations", {"text": SLEEP_LINE})
        assert data["results"][0]["status"] == "verified"      # bogus setting falls back to 40
        assert http.requests[-1]["timeout"] == 3.5


def test_char_tool_check_retractions_false(plugin_module):
    http = FakeHttp(char_routes())
    text = "1. Fraud A. Vitamin X cures everything. J. 2015;1:1-2. doi:10.0000/retracted.1"
    with TestHost(plugin_module.plugin, services=FakeServices(http=http), plugin_id=PLUGIN_ID) as host:
        assert host.call_tool("verify_citations", {"text": text})["results"][0]["status"] == "retracted"
        data = host.call_tool("verify_citations", {"text": text, "check_retractions": False})
        assert data["results"][0]["status"] == "verified"


def test_char_hook_unchecked_only_leaves_reply(plugin_module):
    routes = [("GET", "api.crossref.org/works/10.0000/down.1", json_response({}, status=500))]
    http = FakeHttp(char_routes(single=routes))
    text = "1. Kim A. Sleep duration and mortality in older adults. J. 2019;1:1-2. doi:10.0000/down.1"
    services = FakeServices(http=http, settings={"announce_clean": True})
    with TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID) as host:
        assert host.fire_hook("transform_llm_output", payload(text)) == [None]


def test_char_hook_no_double_footer_and_empty(plugin_module):
    http = FakeHttp(char_routes())
    with TestHost(plugin_module.plugin, services=FakeServices(http=http), plugin_id=PLUGIN_ID) as host:
        already = SLEEP_LINE + "\n\n**Citation Guard** checked earlier."
        assert host.fire_hook("transform_llm_output", payload(already)) == [None]
        assert host.fire_hook("transform_llm_output", payload("")) == [None]
        assert http.requests == []          # neither case reaches a registry


def test_char_command_pasted_text_and_no_refs(plugin_module):
    http = FakeHttp(char_routes())
    with TestHost(plugin_module.plugin, services=FakeServices(http=http), plugin_id=PLUGIN_ID) as host:
        report = host.run_command("citecheck", SLEEP_LINE)
        assert report.startswith("## Citation check\n1 reference(s) checked"), report[:120]
        assert "✓ [1] verified" in report
        assert host.run_command("citecheck", "hello there friend") == (
            "No checkable references found (need a DOI, PMID, arXiv id, "
            "or a full entry with authors, year and title).")


def test_char_command_missing_uppercase_and_quoted(plugin_module):
    http = FakeHttp(char_routes())
    with TestHost(plugin_module.plugin, services=FakeServices(http=http), plugin_id=PLUGIN_ID) as host:
        missing = host.run_command("citecheck", "NOPE.MD")
        assert missing.startswith("File not found:") and "NOPE.MD" in missing
        quoted = host.run_command("citecheck", "'no_such_thing.md'")
        assert quoted.startswith("File not found:") and "no_such_thing.md" in quoted
        assert http.requests == []


def test_char_command_too_large_file(plugin_module, tmp_path):
    big = tmp_path / "big.md"
    with open(big, "wb") as fh:
        fh.truncate(10 * 1024 * 1024 + 1)
    http = FakeHttp(char_routes())
    with TestHost(plugin_module.plugin, services=FakeServices(cwd=tmp_path, http=http),
                  plugin_id=PLUGIN_ID) as host:
        assert host.run_command("citecheck", "big.md") == \
            "big.md is larger than 10 MB; paste the reference list instead."


def test_char_command_invalid_docx_reported(plugin_module, tmp_path):
    (tmp_path / "bad.docx").write_text("not a zip", encoding="utf-8")
    http = FakeHttp(char_routes())
    with TestHost(plugin_module.plugin, services=FakeServices(cwd=tmp_path, http=http),
                  plugin_id=PLUGIN_ID) as host:
        out = host.run_command("citecheck", "bad.docx")
        assert out.startswith("Could not read bad.docx:"), out


def test_char_resolve_user_path_tilde_and_session(plugin_module, tmp_path):
    ctx = SimpleNamespace(session=SimpleNamespace(cwd=str(tmp_path)))
    assert plugin_module._resolve_user_path(ctx, "sub/file.md") == tmp_path / "sub" / "file.md"
    assert plugin_module._resolve_user_path(ctx, "~/file.md") == Path("~").expanduser() / "file.md"
    no_session = SimpleNamespace(session=SimpleNamespace(cwd=None))
    assert plugin_module._resolve_user_path(no_session, "a.md") == Path.cwd() / "a.md"


def test_char_plugin_declares_expected_surfaces(plugin_module):
    plugin = plugin_module.plugin
    assert set(plugin._tools) == {"verify_citations"}
    tool = plugin._tools["verify_citations"]
    assert getattr(tool, "toolset", None) == "citation_guard"
    assert {name for (_cls, name) in plugin._extensions} == {"citecheck"}
    assert [getattr(s.hook, "name", None) for s in plugin._subscriptions] == ["transform_llm_output"]
