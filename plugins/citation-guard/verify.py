"""Verdict engine: one citation in, one status out.

For each citation (see ``extract``) the engine either resolves its identifier
at the issuing registry or searches registries by title, then applies plain
deterministic comparisons:

``id_not_found``   identifier unknown to its registry
``wrong_id``       identifier exists but its record is a different work
``retracted``      a retraction/withdrawal/removal notice exists
``not_found``      no identifier, and no title match anywhere searched
``metadata_mismatch`` work found, but cited year/first author/title differ
``concern``        an expression of concern is attached to the work
``unchecked``      a registry could not be reached (or time ran out) —
                   reported as *unknown*, never as fabricated
``verified``       title, year and first author all agree (±1 year)

Title agreement is word-based: a cited title that is the registry title minus
its subtitle counts as agreeing; a short registry title that merely occurs
inside a much longer invented title does not.
"""

from __future__ import annotations

import concurrent.futures as cf
import time
from difflib import SequenceMatcher
from typing import Optional

from .extract import content_tokens, tokens
from .sources import Client, NetError, NotFound

TITLE_ACCEPT = 0.85     # minimum title score to accept a search candidate
TITLE_SUGGEST = 0.9     # stricter bar for offering a "closest real record"

STATUS_ORDER = [
    "id_not_found", "wrong_id", "retracted", "not_found",
    "metadata_mismatch", "concern", "unchecked", "verified",
]
PROBLEM_STATUSES = {"id_not_found", "wrong_id", "retracted", "not_found", "metadata_mismatch", "concern"}
_SEVERE_NOTICES = ("retraction", "withdrawal", "removal", "partial_retraction")
_ID_LABELS = {"doi": "DOI", "pmid": "PMID", "arxiv": "arXiv"}


# --------------------------------------------------------------- title scoring
def _spelling_align(cited_words: list[str], registry_words: list[str]) -> list[str]:
    """Map cited words onto close registry spellings (leukemia/leukaemia).

    Registry words are tried in title order, not set order, so the result is
    deterministic across runs (set iteration order follows the hash seed).
    """
    registry_set = set(registry_words)
    registry_order = list(dict.fromkeys(registry_words))
    aligned = []
    for word in cited_words:
        if word in registry_set or len(word) < 5:
            aligned.append(word)
            continue
        aligned.append(next(
            (r for r in registry_order if len(r) >= 5 and SequenceMatcher(None, word, r).ratio() >= 0.85),
            word,
        ))
    return aligned


def title_similarity(cited: str, registry: str) -> float:
    """Word-level agreement between a cited title and a registry title."""
    cited_words = content_tokens(cited or "")
    registry_words = content_tokens(registry or "")
    if not cited_words or not registry_words:
        return 0.0
    aligned = _spelling_align(cited_words, registry_words)
    cited_set, registry_set = set(aligned), set(registry_words)
    jaccard = len(cited_set & registry_set) / len(cited_set | registry_set)
    sequence = SequenceMatcher(None, aligned, registry_words, autojunk=False).ratio()
    prefix = 0.0
    if len(aligned) >= 3 and registry_words[:len(aligned)] == aligned:
        prefix = 0.9                       # cited drops the registry subtitle
    elif len(registry_words) >= 4 and aligned[:len(registry_words)] == registry_words \
            and len(registry_words) >= 0.7 * len(aligned):
        prefix = 0.9                       # registry lacks a short cited tail
    return max(jaccard, sequence, prefix)


def containment(registry_title: str, raw_text: str) -> float:
    """Fraction of the registry title's content words found in the raw entry."""
    wanted = set(content_tokens(registry_title or ""))
    if len(wanted) < 3:
        return 0.0
    return len(wanted & set(tokens(raw_text or ""))) / len(wanted)


def title_score(cit: dict, rec: dict) -> float:
    """Title agreement, with a containment rescue for badly-cut cited titles.

    The rescue only applies when the registry title is not much shorter than
    the cited one, so a 4-word record cannot "match" a long invented title
    that happens to contain its words.
    """
    cited, registry = cit.get("title") or "", rec.get("title") or ""
    score = title_similarity(cited, registry)
    n_registry = len(set(content_tokens(registry)))
    n_cited = len(set(content_tokens(cited)))
    if n_registry >= 4 and (not n_cited or n_registry >= 0.6 * n_cited):
        score = max(score, containment(registry, cit.get("raw", "")))
    return score


# --------------------------------------------------------------- author / year
def _name_match(cited: str, full_name: str) -> str:
    """'exact' when every cited token appears in the name, 'spelling' for a
    one-letter-ish variant (Eniko/Enikov), otherwise ''."""
    cited_tokens = tokens(cited or "")
    name_tokens = tokens(full_name or "")
    if cited_tokens and all(tok in name_tokens for tok in cited_tokens):
        return "exact"
    joined = "".join(cited_tokens)
    candidates = list(name_tokens) + ["".join(name_tokens[i:i + 2]) for i in range(len(name_tokens) - 1)]
    for cand in candidates:
        if len(cand) >= 4 and SequenceMatcher(None, joined, cand).ratio() >= 0.85:
            return "spelling"
    return ""


def _author_issue(cit: dict, rec: dict) -> Optional[str]:
    cited = cit.get("first_author")
    authors = rec.get("authors") or []
    if not cited or not authors or _name_match(cited, authors[0]["full"]):
        return None
    if any(_name_match(cited, a["full"]) for a in authors[1:6]):
        return f"first author: cited '{cited}', registry lists '{authors[0]['full']}' first"
    return f"authors: cited '{cited}' et al., registry has '{authors[0]['full']}' et al."


def _author_spelling_note(cit: dict, rec: dict) -> Optional[str]:
    cited, authors = cit.get("first_author"), rec.get("authors") or []
    if cited and authors and _name_match(cited, authors[0]["full"]) == "spelling":
        return f"author spelling: cited '{cited}', registry '{authors[0]['full']}'"
    return None


def _year_issue(cit: dict, rec: dict) -> Optional[str]:
    cited_year, years = cit.get("year"), rec.get("years") or []
    if not cited_year or not years:
        return None
    if any(abs(cited_year - y) <= 1 for y in years):
        return None                       # online-first vs print year is fine
    shown = str(years[0]) if len(years) == 1 else "/".join(map(str, years))
    return f"year: cited {cited_year}, registry {shown}"


def _known_and_agreeing(cit: dict, rec: dict) -> tuple[int, int]:
    """Of (first author, year): how many are known both sides, how many agree."""
    known = agree = 0
    if cit.get("first_author") and rec.get("authors"):
        known += 1
        agree += _author_issue(cit, rec) is None
    if cit.get("year") and rec.get("years"):
        known += 1
        agree += _year_issue(cit, rec) is None
    return known, agree


def _agreement_score(cit: dict, rec: dict) -> int:
    """How many of (first author, year) agree; unknown counts as agreeing."""
    return (_author_issue(cit, rec) is None) + (_year_issue(cit, rec) is None)


# --------------------------------------------------------------- registry brief
def _brief(rec: dict) -> dict:
    """Compact, JSON-friendly summary of a registry record for the report."""
    authors = rec.get("authors") or []
    brief = {
        "title": rec.get("title"),
        "first_author_family": authors[0]["family"] if authors else None,
        "n_authors": len(authors) or None,
        "first_authors": [a["full"] for a in authors[:3]],
        "year": (rec.get("years") or [None])[0],
        "journal": rec.get("journal") or None,
        "doi": rec.get("doi"),
    }
    if rec.get("pmid"):
        brief["pmid"] = rec["pmid"]
    if rec.get("arxiv"):
        brief["arxiv"] = rec["arxiv"]
    if rec.get("doi"):
        brief["url"] = "https://doi.org/" + rec["doi"]
    elif rec.get("pmid"):
        brief["url"] = f"https://pubmed.ncbi.nlm.nih.gov/{rec['pmid']}/"
    elif rec.get("arxiv"):
        brief["url"] = f"https://arxiv.org/abs/{rec['arxiv']}"
    return {k: v for k, v in brief.items() if v}


# --------------------------------------------------------------- search by title
def _find_by_title(cit: dict, client: Client) -> Optional[dict]:
    """Best registry record for a citation with no usable identifier.

    Candidates must clear TITLE_ACCEPT on title score; among those, records
    agreeing on first author and year beat higher-scoring partial matches,
    and the search stops early once a fully-agreeing record is in hand.
    """
    title = cit.get("title") or ""
    query = title if len(content_tokens(title)) >= 3 else cit.get("raw", "")
    best: Optional[dict] = None
    best_key = (-1, 0.0)

    def consider(rec: dict) -> None:
        nonlocal best, best_key
        score = title_score(cit, rec)
        if score < TITLE_ACCEPT:
            return
        key = (_agreement_score(cit, rec), score)
        if key > best_key:
            best, best_key = rec, key

    for rec in client.crossref_search(query, rows=8):
        consider(rec)
    if best_key[0] == 2:
        return best

    # Generic titles are shared by several papers; a second Crossref pass
    # with the cited author/year attached disambiguates most of them.
    extra = " ".join(str(x) for x in (cit.get("first_author"), cit.get("year")) if x)
    if extra and query != cit.get("raw", ""):
        for rec in client.crossref_search(f"{query} {extra}", rows=5):
            consider(rec)
        if best_key[0] == 2:
            return best

    # Very short titles cannot be searched in PubMed reliably; remember that
    # so the caller reports "unchecked" instead of claiming "not found"
    # everywhere.
    cit["_pubmed_skipped"] = len(content_tokens(title)) < 4
    if not cit["_pubmed_skipped"]:
        for pmid in client.pubmed_title_search(title, limit=3):
            try:
                consider(client.pubmed(pmid))
            except NotFound:
                continue
        if best_key[0] < 2:
            for rec in client.arxiv_title_search(title, limit=3):
                consider(rec)
    return best


# --------------------------------------------------------------- retractions
def _apply_notices(rec: dict, client: Client, result: dict) -> None:
    notices = rec.get("notices")
    lookup_failed = False
    if notices is None and rec.get("doi"):
        # PubMed / doi.org records carry no notices; one Crossref lookup
        # (which merges Retraction Watch) fills the gap.
        try:
            notices = client.crossref_work(rec["doi"]).get("notices")
        except NotFound:
            notices = []
        except (NetError, ValueError):
            lookup_failed = True
    notices = notices or []
    severe = [n for n in notices if n.get("type") in _SEVERE_NOTICES]
    concerns = [n for n in notices if "concern" in (n.get("type") or "")]
    heading = (rec.get("title") or "").strip().upper()

    if severe:
        notice = severe[0]
        result["status"] = "retracted"
        text = f"{notice['type'].replace('_', ' ')} notice {notice.get('notice_doi')}"
        if notice.get("year"):
            text += f" ({notice['year']})"
        if notice.get("source") == "retraction-watch":
            text += " via Retraction Watch"
        result["issues"].append(text)
    elif rec.get("retracted") or heading.startswith(("RETRACTED", "WITHDRAWN", "RETRACTION:")):
        result["status"] = "retracted"
        result["issues"].append(
            "PubMed lists it as a Retracted Publication" if rec.get("retracted")
            else "the registry title marks it as retracted"
        )
    elif lookup_failed:
        result["issues"].append("retraction status could not be checked")
    elif concerns and result["status"] in ("verified", "metadata_mismatch"):
        result["status"] = "concern"
        result["issues"].append(f"expression of concern {concerns[0].get('notice_doi')}")


# Backwards-compatible private names (used by the older test module).
_author_check = _author_issue
_author_note = _author_spelling_note
_year_check = _year_issue
_known_agreement = _known_and_agreeing
_agrees = _agreement_score
_search = _find_by_title
_retraction = _apply_notices


# --------------------------------------------------------------- checking
def check_one(cit: dict, client: Client, check_retraction: bool = True, suggest: bool = True) -> dict:
    """Check one citation.  ``suggest=False`` skips the closest-record search
    (used by the reply guard, which must stay fast)."""
    result = {
        "label": cit.get("label"),
        "cited": (cit.get("raw") or "")[:240],
        "status": "unchecked",
        "issues": [],
    }
    try:
        rec: Optional[dict] = None
        via: Optional[str] = None
        missing: list[str] = []
        for kind, fetch in (("doi", client.doi), ("pmid", client.pubmed), ("arxiv", client.arxiv)):
            ident = cit.get(kind)
            if not ident or rec is not None:
                continue
            try:
                rec = dict(fetch(ident))
                via = kind
                rec["_via"] = kind
            except NotFound:
                missing.append(f"{_ID_LABELS[kind]} {ident} does not exist")

        if rec is None and missing:
            result["status"] = "id_not_found"
            result["issues"].extend(missing)
            if suggest and cit.get("title"):
                real = _find_by_title(cit, client)
                if real and _agreement_score(cit, real) >= 1 and title_score(cit, real) >= TITLE_SUGGEST:
                    result["suggestion"] = _brief(real)
                    result["issues"].append("a work with this title exists under a different identifier")
            return result

        if rec is not None:
            has_text = len(content_tokens(cit.get("title") or "")) >= 4 \
                or len(content_tokens(cit.get("raw") or "")) >= 8
            score = title_score(cit, rec)
            known, agree = _known_and_agreeing(cit, rec)
            # A genuinely different work scores near zero on title — unless
            # author and year both agree, which points instead to a variant
            # registry title for the same paper.  A half-matching title with
            # neither author nor year agreeing is also a different work.
            different = (score < 0.5 and not (known == 2 and agree == 2)) or \
                        (score < TITLE_ACCEPT and known >= 1 and agree == 0)
            if has_text and different:
                result["status"] = "wrong_id"
                result["issues"].append(
                    f"{_ID_LABELS[via]} {cit[via]} resolves to a different work")
                result["registry"] = _brief(rec)
                if suggest and cit.get("title"):
                    real = _find_by_title(cit, client)
                    if (
                        real
                        and real.get("doi") != rec.get("doi")
                        and _agreement_score(cit, real) >= 1
                        and title_score(cit, real) >= TITLE_SUGGEST
                    ):
                        result["suggestion"] = _brief(real)
                return result
            if not has_text:
                result["issues"].append("identifier exists; no title given to compare")
            elif score < TITLE_ACCEPT and not cit.get("title") and known == 2 and agree == 2:
                result["issues"].append(
                    "identifier, first author and year agree; no title given to compare")
            elif score < TITLE_ACCEPT:
                result["issues"].append(f"title differs from registry: '{rec.get('title')}'")
        else:
            rec = _find_by_title(cit, client)
            if rec is None and cit.get("_pubmed_skipped"):
                result["status"] = "unchecked"
                result["issues"].append("not in Crossref; title too short to search PubMed reliably")
                return result
            if rec is None:
                result["status"] = "not_found"
                result["issues"].append(
                    "no matching record in Crossref, PubMed or arXiv "
                    "(fabricated, or not indexed: book, local journal, report)")
                return result

        result["registry"] = _brief(rec)
        for issue in (_year_issue(cit, rec), _author_issue(cit, rec), _author_spelling_note(cit, rec)):
            if issue:
                result["issues"].append(issue)
        hard = [i for i in result["issues"]
                if i.startswith(("year", "authors", "first author", "title differs"))]
        result["status"] = "metadata_mismatch" if hard else "verified"
        if check_retraction:
            _apply_notices(rec, client, result)
        return result
    except NetError as exc:
        result["status"] = "unchecked"
        result["issues"].append(f"registry unreachable: {exc}")
        return result
    except Exception as exc:  # one malformed record must not sink the batch
        result["status"] = "unchecked"
        result["issues"].append(f"internal error: {type(exc).__name__}: {exc}")
        return result


def check_all(citations: list[dict], client: Client, check_retraction: bool = True,
              time_budget: Optional[float] = None, workers: int = 4, suggest: bool = True) -> dict:
    """Check many citations concurrently; stragglers past ``time_budget``
    come back ``unchecked`` while their lookups finish in the background
    (warming the cache for the next call)."""
    started = time.monotonic()
    results: list[Optional[dict]] = [None] * len(citations)
    pool = cf.ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="citation-guard")
    futures = {
        pool.submit(check_one, cit, client, check_retraction, suggest): idx
        for idx, cit in enumerate(citations)
    }
    done, pending = cf.wait(futures, timeout=time_budget)
    for fut in done:
        results[futures[fut]] = fut.result()
    for fut in pending:
        idx = futures[fut]
        results[idx] = {
            "label": citations[idx].get("label"),
            "cited": (citations[idx].get("raw") or "")[:240],
            "status": "unchecked",
            "issues": ["time budget exceeded"],
        }
    pool.shutdown(wait=False, cancel_futures=True)
    cache = getattr(client, "cache", None)
    if cache is not None:
        cache.flush()

    counts: dict = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {
        "checked": len(results),
        "seconds": round(time.monotonic() - started, 1),
        "counts": {k: counts[k] for k in STATUS_ORDER if k in counts},
        "problems": sum(counts.get(k, 0) for k in PROBLEM_STATUSES),
        "results": results,
    }
