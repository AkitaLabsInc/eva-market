# scholar-desk

Eva plugin `scholar-desk` — keyless scholarly literature search across OpenAlex, PubMed E-utilities and Europe PMC, with merged/deduplicated results, single-work detail (short abstract) and OpenAlex author lookup. See `plugin.yaml`. Tests: `uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/scholar-desk/tests -q`.

## Tools

- `scholar_status` — endpoints, limits, polite-pool notes, attribution and caveats (no network).
- `scholar_search` — search `source=all` (default), `openalex`, `pubmed` or `europepmc`; optional `from_year`/`to_year`, `sort=relevance|cited`, `limit<=25`. Under `all`, results merge and dedupe by DOI/PMID; a failing source is disclosed with `partial=true`.
- `scholar_detail` — OpenAlex work by id or DOI, PubMed PMID (esummary + efetch XML abstract), or Europe PMC id; returns normalized metadata with `abstract_short` capped at 2000 chars.
- `scholar_author` — OpenAlex author search by name or author profile by id with most-cited top works.

## CLI

```text
eva scholar status [--json]
eva scholar search QUERY [--source all|openalex|pubmed|europepmc] [--from-year N] [--to-year N] [--sort relevance|cited] [--limit N] [--json]
eva scholar detail ID [--source openalex|pubmed|europepmc] [--json]
eva scholar author [AUTHOR_ID] [--query NAME] [--limit N] [--no-works] [--json]
```

CLI failures exit `1` with `✗ …`; success exits `0`. If the `eva scholar` root ever clashes with another command, the plugin's command group can be exposed as `scholar-desk` (no conflict was present in the static CLI inventory when built).

## API notes (verified live 2027-01-02)

- **OpenAlex** `GET https://api.openalex.org/works?search=&per-page=&filter=from_publication_date:,to_publication_date:,type:article&sort=relevance_score:desc|cited_by_count:desc&select=` returns `{meta, results}` with `id, doi, title, display_name, publication_year, cited_by_count, authorships, primary_location, open_access, type`. Single work `/works/doi:{doi}` or `/works/{W...}` returns `abstract_inverted_index`, `topics`, `concepts`. Author search `/authors?search=` and `/authors/{A...}` return `last_known_institutions`, `works_count`, `cited_by_count`, `orcid`. Keyless requests share a free daily budget per IP; the live notice says `mailto` does not raise it, and HTTP 429 is mapped to `rate_limit`.
- **PubMed E-utilities** `esearch.fcgi` (`retmode=json`) → `esearchresult.count/idlist`; `esummary.fcgi` (`retmode=json`) → `result[pmid]` with `authors`, `source`, `fulljournalname`, `pubdate`, `articleids`; `efetch.fcgi` (`rettype=abstract&retmode=xml`) → `PubmedArticle` XML with `AbstractText` and `MeshHeadingList`. PubMed exposes no keyless citation count.
- **Europe PMC** `GET https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=&format=json&pageSize=&resultType=core` → `{hitCount, resultList.result}` with `abstractText`, `authorList`, `journalInfo`, `pubYear`, `citedByCount`, `isOpenAccess`, `fullTextUrlList`.

## Transport, limits and caveats

- Stdlib `urllib` only: HTTPS to `api.openalex.org`, `eutils.ncbi.nlm.nih.gov` and `www.ebi.ac.uk`; descriptive User-Agent; per-request timeout (default 15 s, 1–120); 8 MiB body cap; gzip handled. No API key, telemetry, subprocesses, extra dependencies or local files.
- Practical search caps: 25 results (`default_search_limit` setting 1–25, default 10); query 256 chars; abstract 2000 chars with `abstract_truncated`/`abstract_chars`.
- **Not all literature**: OpenAlex is multidisciplinary (search filtered to `type:article`), PubMed is biomedical, Europe PMC is life-sciences oriented and includes preprints. Totals differ by source and are not deduplicated in `counts`.
- **Citation counts vary** by source, indexing and date; PubMed `cited_by` is null; OpenAlex author-level totals are not comparable across fields/careers.
- **No paywall bypass**: metadata and links exposed by upstream APIs only; the plugin never downloads full text and does not verify that third-party URLs resolve.
- Preprints and non-peer-reviewed records appear upstream; not evidence of quality or correctness.
- Missing abstracts are `null`; a failed PubMed efetch degrades to `abstract_note` with metadata intact.
- Author-name search is ambiguous; use OpenAlex author ids for precision.
