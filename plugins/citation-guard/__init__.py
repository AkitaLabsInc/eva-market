"""citation-guard for Eva: verify that cited papers are real, match what was
cited, and have not been retracted.

Three surfaces share one checking engine (``extract`` -> ``verify`` over
``sources``):

* the ``verify_citations`` tool, for checking a bibliography before it is
  presented;
* the ``model.output`` reply guard, which appends a short warning footer to
  a final answer whose references fail — the answer text itself is never
  rewritten, and clean answers pass through untouched;
* the ``/citecheck`` command, for a full report on a manuscript file
  (.md/.txt/.bib/.docx) or pasted references.

Lookups are deterministic registry queries (doi.org, Crossref, PubMed,
arXiv) through Eva's ``services.http``; there are no LLM calls and no API
keys.  Anything a registry cannot answer becomes "could not be checked",
never "fabricated".
"""

from __future__ import annotations

import logging
import os
import re
import zipfile
from pathlib import Path
from typing import Optional

from hermes_sdk import (
    CommandContext,
    HookContext,
    ModelOutput,
    Plugin,
    ToolCall,
    ToolError,
    ToolParams,
    model,
)
from pydantic import Field

from . import extract, render, sources, verify

logger = logging.getLogger(__name__)
plugin = Plugin()

PLUGIN_ID = "citation-guard"
MAX_TEXT_CHARS = 200_000
MAX_FILE_BYTES = 10 * 1024 * 1024
_FOOTER_MARK = "**Citation Guard**"

_client: Optional[sources.Client] = None
_client_key: Optional[tuple] = None


def _setting(services, key: str, default):
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _registry_client(services) -> sources.Client:
    """The process-wide registry client, rebuilt when settings change."""
    global _client, _client_key
    mailto = str(_setting(services, "contact_email", "") or "")
    timeout = float(_setting(services, "request_timeout_s", 8) or 8)
    ncbi_key = str(_setting(services, "ncbi_api_key", "") or "")
    cache_path = Path(services.data_dir) / "registry_cache.json"
    identity = (str(cache_path), mailto, timeout, ncbi_key)
    if _client is None or _client_key != identity:
        _client = sources.Client(
            sources.Cache(cache_path),
            mailto=mailto,
            timeout=timeout,
            ncbi_api_key=ncbi_key,
            http=services.http,
        )
        _client_key = identity
    else:
        _client.http = services.http
    return _client


def _get_client(services) -> sources.Client:
    return _registry_client(services)


def _collect_citations(text: str, max_items: int) -> list[dict]:
    if re.search(r"@\w+\s*\{", text):
        bibtex = extract.parse_bibtex(text, max_items=max_items)
        if bibtex:
            return bibtex
    return extract.extract_citations(text, max_items=max_items)


# --------------------------------------------------------------------- tool
class VerifyCitationsParams(ToolParams):
    """Inputs for verify_citations."""

    text: str = Field(
        description="Text containing the references (one per line or a References section), "
                    "or BibTeX entries. Up to 200,000 characters.",
    )
    check_retractions: bool = Field(
        default=True,
        description="Also look up retraction / withdrawal notices. Defaults to true.",
    )
    max_items: int | None = Field(
        default=None,
        ge=1,
        le=200,
        description="Maximum number of references to check (1-200). Defaults to 40.",
    )


@plugin.tool(
    toolset="citation_guard",
    emoji="📚",
    summary="Verify that cited papers exist, match the citation, and are not retracted.",
)
def verify_citations(ctx: ToolCall, args: VerifyCitationsParams) -> object:
    """Check references against scholarly registries (doi.org, Crossref, PubMed, arXiv).
    For each reference it reports whether the DOI/PMID/arXiv id exists, whether it points to
    the cited title, whether year and first author match, and whether the work was retracted.
    Call this BEFORE presenting any list of papers, citations or a bibliography to the user,
    and when the user asks whether references are real. Input is plain text: a reference list,
    a draft with a References section, or BibTeX. Deterministic; no LLM involved."""
    try:
        text = args.text
        if not isinstance(text, str) or not text.strip():
            return ToolError("text must be a non-empty string")
        if len(text) > MAX_TEXT_CHARS:
            return ToolError(
                "text exceeds the 200,000 character limit", {"max_chars": MAX_TEXT_CHARS})
        if args.max_items is None:
            try:
                limit = max(1, min(200, int(_setting(ctx.services, "max_items", 40))))
            except (TypeError, ValueError):
                limit = 40
        else:
            limit = max(1, min(200, int(args.max_items)))
        citations = _collect_citations(text, limit)
        if not citations:
            return {
                "success": True,
                "checked": 0,
                "note": "No checkable references found (need a DOI, PMID, arXiv id, "
                        "or a full entry with authors, year and title).",
            }
        summary = verify.check_all(
            citations,
            _registry_client(ctx.services),
            check_retraction=bool(args.check_retractions),
        )
        summary["success"] = True
        summary["legend"] = render.LABEL
        return summary
    except Exception as exc:  # a tool must report, never blow up the turn
        logger.warning("citation-guard: verify_citations failed", exc_info=True)
        return ToolError(f"{type(exc).__name__}: {exc}")


# --------------------------------------------------------------- reply guard
@plugin.on(model.output, hold_stream=True)
def append_citation_footer(ctx: HookContext, event: ModelOutput) -> str | None:
    """Append a warning footer when the reply's references fail the check.

    Returns None — leaving the reply exactly as written — when there is
    nothing checkable, when everything checks out (unless clean replies are
    meant to be announced), or when nothing could be checked at all.
    """
    return _on_llm_output(ctx.services, event.response_text)


def _on_llm_output(services, response_text: str = "") -> Optional[str]:
    try:
        if not response_text:
            return None
        if not bool(_setting(services, "guard_replies", True)):
            return None
        if _FOOTER_MARK in response_text:
            return None                       # already guarded; do not stack footers
        limit = int(_setting(services, "max_items", 40) or 40)
        citations = extract.extract_citations(response_text, max_items=limit)
        if not citations:
            return None
        summary = verify.check_all(
            citations,
            _registry_client(services),
            check_retraction=True,
            suggest=False,                    # closest-record search is too slow for a reply
            time_budget=float(_setting(services, "guard_timeout_s", 15) or 15),
        )
        if summary["problems"]:
            return response_text.rstrip() + "\n" + render.footer(summary)
        verified = summary["counts"].get("verified", 0)
        if verified and bool(_setting(services, "announce_clean", False)):
            return (
                response_text.rstrip()
                + f"\n\n{_FOOTER_MARK}: all {verified} reference(s) verified "
                  f"against Crossref/PubMed/arXiv."
            )
        return None
    except Exception:
        logger.warning("citation-guard: reply check failed", exc_info=True)
        return None


# --------------------------------------------------------------- /citecheck
def _docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml").decode("utf-8", "replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:tab/>", "\t", xml)
    text = re.sub(r"<[^>]+>", "", xml)
    for entity, char in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                         ("&quot;", '"'), ("&apos;", "'")):
        text = text.replace(entity, char)
    return text


def _read_docx(path: Path) -> str:
    return _docx_text(path)


def _resolve_user_path(ctx, arg: str) -> Path:
    """Relative paths belong to the caller's session directory, not to the
    gateway process that happens to execute the command."""
    candidate = Path(os.path.expanduser(arg))
    if candidate.is_absolute():
        return candidate
    base = ""
    try:
        if ctx is not None:
            base = ctx.session.cwd or ""
    except Exception:
        base = ""
    return Path(base or os.getcwd()) / candidate


@plugin.command(
    "citecheck",
    "Check every reference in a file or pasted text against doi.org, Crossref, PubMed and arXiv",
    args_hint="<file.md|.txt|.bib|.docx or pasted references>",
)
def citecheck(ctx: CommandContext, raw_args: str = "") -> str:
    return _handle_command(ctx, raw_args)


def _handle_command(ctx, raw_args: str = "") -> str:
    arg = (raw_args or "").strip()
    if not arg:
        return (
            "Usage: /citecheck <path to .md/.txt/.bib|.docx>  or  /citecheck <pasted references>\n"
            "Checks every reference against doi.org, Crossref, PubMed and arXiv."
        )
    services = ctx.services
    bare = arg.strip("'\"")
    candidate = _resolve_user_path(ctx, bare)
    try:
        is_file = len(arg) < 1024 and candidate.is_file()
    except OSError:
        is_file = False

    title = "Citation check"
    text = arg
    if is_file:
        if candidate.stat().st_size > MAX_FILE_BYTES:
            return f"{candidate.name} is larger than 10 MB; paste the reference list instead."
        try:
            text = _docx_text(candidate) if candidate.suffix.lower() == ".docx" \
                else candidate.read_text(encoding="utf-8", errors="replace")
        except (OSError, zipfile.BadZipFile, KeyError) as exc:
            return f"Could not read {candidate.name}: {exc}"
        title = f"Citation check: {candidate.name}"
    elif re.fullmatch(r"\S+\.(md|txt|bib|docx)", bare, re.I):
        return (
            f"File not found: {candidate}\n"
            "Relative paths are resolved against the session's working directory; "
            "pass an absolute path (or ~/...) to be sure."
        )

    limit = 200 if is_file else int(_setting(services, "max_items", 40) or 40)
    citations = _collect_citations(text, limit)
    if not citations:
        return (
            "No checkable references found (need a DOI, PMID, arXiv id, "
            "or a full entry with authors, year and title)."
        )
    return render.report(verify.check_all(citations, _registry_client(services)), title=title)
