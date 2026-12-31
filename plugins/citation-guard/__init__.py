"""citation-guard for Eva: check that cited papers exist, match what was cited, and are not retracted.

Surfaces
  * tool  ``verify_citations``      the model checks a bibliography before presenting it
  * hook  ``transform_llm_output``  every final reply that contains references gets checked;
                                    problems are appended as a short footer (never rewritten)
  * slash ``/citecheck <file|text>`` a full report for a manuscript (.md .txt .bib .docx)

Deterministic and LLM-free: identifiers are resolved at doi.org / PubMed / arXiv, titles are
matched in Crossref and PubMed, retractions come from Crossref update notices (which include
the Retraction Watch database). Network failures are reported as "could not be checked",
never as "fake". All HTTP goes through Eva's ``services.http.request`` host policy.

Adapted from ChienNguyen23/hermes-citation-guard (MIT).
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


def _cfg(services, key: str, default):
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _get_client(services) -> sources.Client:
    global _client, _client_key
    mailto = str(_cfg(services, "contact_email", "") or "")
    timeout = float(_cfg(services, "request_timeout_s", 8) or 8)
    ncbi_key = str(_cfg(services, "ncbi_api_key", "") or "")
    cache_path = Path(services.data_dir) / "registry_cache.json"
    key = (str(cache_path), mailto, timeout, ncbi_key)
    if _client is None or _client_key != key:
        _client = sources.Client(
            sources.Cache(cache_path),
            mailto=mailto,
            timeout=timeout,
            ncbi_api_key=ncbi_key,
            http=services.http,
        )
        _client_key = key
    else:
        _client.http = services.http
    return _client


def _citations_from(text: str, max_items: int) -> list[dict]:
    if re.search(r"@\w+\s*\{", text):
        bib = extract.parse_bibtex(text, max_items=max_items)
        if bib:
            return bib
    return extract.extract_citations(text, max_items=max_items)


# ---------------------------------------------------------------- tool
class VerifyCitationsParams(ToolParams):
    """Inputs for verify_citations (the 0.1.x tool schema as typed parameters)."""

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
            return ToolError("text exceeds the 200,000 character limit", {"max_chars": MAX_TEXT_CHARS})
        if args.max_items is None:
            try:
                max_items = max(1, min(200, int(_cfg(ctx.services, "max_items", 40))))
            except (TypeError, ValueError):
                max_items = 40
        else:
            max_items = max(1, min(200, int(args.max_items)))
        cits = _citations_from(text, max_items)
        if not cits:
            return {
                "success": True,
                "checked": 0,
                "note": "No checkable references found (need a DOI, PMID, arXiv id, "
                        "or a full entry with authors, year and title).",
            }
        summary = verify.check_all(
            cits,
            _get_client(ctx.services),
            check_retraction=bool(args.check_retractions),
        )
        summary["success"] = True
        summary["legend"] = render.LABEL
        return summary
    except Exception as e:  # tools must never raise
        logger.warning("citation-guard: verify_citations failed", exc_info=True)
        return ToolError(f"{type(e).__name__}: {e}")


# ---------------------------------------------------------------- hook
@plugin.on(model.output, hold_stream=True)
def append_citation_footer(ctx: HookContext, event: ModelOutput) -> str | None:
    """Append a short warning footer when the reply cites references that fail the check.

    Returns None (leave the reply untouched) when there is nothing to check, everything checks
    out, or nothing could be checked. The original text is never altered, only appended to.
    """
    return _on_llm_output(ctx.services, event.response_text)


def _on_llm_output(services, response_text: str = "") -> Optional[str]:
    try:
        if not response_text or not bool(_cfg(services, "guard_replies", True)) or _FOOTER_MARK in response_text:
            return None
        cits = extract.extract_citations(response_text, max_items=int(_cfg(services, "max_items", 40) or 40))
        if not cits:
            return None
        summary = verify.check_all(
            cits,
            _get_client(services),
            check_retraction=True,
            suggest=False,
            time_budget=float(_cfg(services, "guard_timeout_s", 15) or 15),
        )
        if summary["problems"]:
            return response_text.rstrip() + "\n" + render.footer(summary)
        verified = summary["counts"].get("verified", 0)
        if verified and bool(_cfg(services, "announce_clean", False)):
            return (response_text.rstrip() + f"\n\n{_FOOTER_MARK}: all {verified} reference(s) verified "
                    f"against Crossref/PubMed/arXiv.")
        return None
    except Exception:
        logger.warning("citation-guard: reply check failed", exc_info=True)
        return None


# ---------------------------------------------------------------- slash command
def _read_docx(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:tab/>", "\t", xml)
    text = re.sub(r"<[^>]+>", "", xml)
    for a, b in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'")):
        text = text.replace(a, b)
    return text


def _resolve_user_path(ctx, arg: str) -> Path:
    """A relative path is the caller's: when a gateway serves the chat, the command runs in the
    gateway process, whose own cwd is not the directory the user typed the command in."""
    p = Path(os.path.expanduser(arg))
    if p.is_absolute():
        return p
    base = ""
    try:
        if ctx is not None:
            base = ctx.session.cwd or ""
    except Exception:  # no session: fall back to this process's cwd
        base = ""
    return Path(base or os.getcwd()) / p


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
        return ("Usage: /citecheck <path to .md/.txt/.bib/.docx>  or  /citecheck <pasted references>\n"
                "Checks every reference against doi.org, Crossref, PubMed and arXiv.")
    services = ctx.services
    title = "Citation check"
    text = arg
    candidate = _resolve_user_path(ctx, arg.strip("'\""))
    try:
        is_file = len(arg) < 1024 and candidate.is_file()
    except OSError:
        is_file = False
    if is_file:
        if candidate.stat().st_size > MAX_FILE_BYTES:
            return f"{candidate.name} is larger than 10 MB; paste the reference list instead."
        try:
            text = _read_docx(candidate) if candidate.suffix.lower() == ".docx" \
                else candidate.read_text(encoding="utf-8", errors="replace")
        except (OSError, zipfile.BadZipFile, KeyError) as e:
            return f"Could not read {candidate.name}: {e}"
        title = f"Citation check: {candidate.name}"
    elif re.fullmatch(r"\S+\.(md|txt|bib|docx)", arg.strip("'\""), re.I):
        return (f"File not found: {candidate}\n"
                "Relative paths are resolved against the session's working directory; "
                "pass an absolute path (or ~/...) to be sure.")
    cits = _citations_from(text, int(_cfg(services, "max_items", 40) or 40) if not is_file else 200)
    if not cits:
        return "No checkable references found (need a DOI, PMID, arXiv id, or a full entry with authors, year and title)."
    return render.report(verify.check_all(cits, _get_client(services)), title=title)
