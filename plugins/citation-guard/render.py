"""Present check results: a compact footer for chat replies, a full report
for the /citecheck command.  Pure formatting over ``check_all`` summaries."""

from __future__ import annotations

from .verify import STATUS_ORDER

ICON = {
    "id_not_found": "✗", "wrong_id": "✗", "retracted": "✗", "not_found": "?",
    "metadata_mismatch": "⚠", "concern": "⚠", "unchecked": "·", "verified": "✓",
}
LABEL = {
    "id_not_found": "identifier does not exist",
    "wrong_id": "identifier points to a different work",
    "retracted": "retracted",
    "not_found": "not found in Crossref, PubMed or arXiv",
    "metadata_mismatch": "details differ from the registry",
    "concern": "expression of concern",
    "unchecked": "could not be checked",
    "verified": "verified",
}


def _registry_phrase(rec: dict) -> str:
    """One-line rendering: ``Kim et al., 2019, “Title”, Journal — https://...``."""
    if not rec:
        return ""
    family = rec.get("first_author_family")
    who = ""
    if family:
        who = family + (" et al." if (rec.get("n_authors") or 0) > 1 else "")
    parts = [
        who,
        str(rec.get("year") or ""),
        f"“{rec.get('title')}”" if rec.get("title") else "",
        rec.get("journal") or "",
    ]
    phrase = ", ".join(p for p in parts if p)
    if rec.get("url"):
        phrase += f" — {rec['url']}"
    return phrase


def _report_item(r: dict) -> str:
    heading = f"{ICON[r['status']]} {r.get('label') or ''} {LABEL[r['status']]}".replace("  ", " ")
    lines = [heading]
    for issue in r.get("issues") or []:
        lines.append(f"    - {issue}")
    if r["status"] == "wrong_id" and r.get("registry"):
        lines.append(f"    - that identifier is: {_registry_phrase(r['registry'])}")
    if r.get("suggestion"):
        lines.append(f"    - closest real record: {_registry_phrase(r['suggestion'])}")
    return "\n".join(lines)


def footer(summary: dict) -> str:
    """Short warning block appended to an agent reply with >=1 problem.

    Verified and unchecked entries are counted in the header but not listed;
    each listed problem shows at most two issues plus any suggested record.
    """
    problems = [r for r in summary["results"] if r["status"] not in ("verified", "unchecked")]
    verified = summary["counts"].get("verified", 0)
    unchecked = summary["counts"].get("unchecked", 0)
    header = (
        f"**Citation Guard** checked {summary['checked']} reference(s) against Crossref, PubMed "
        f"and arXiv in {summary['seconds']} s: {len(problems)} problem(s), {verified} verified"
        + (f", {unchecked} not checked" if unchecked else "")
        + "."
    )
    out = ["", "---", header]
    for r in problems:
        cited = r["cited"] if len(r["cited"]) <= 110 else r["cited"][:107] + "..."
        out.append(f"- {ICON[r['status']]} **{LABEL[r['status']]}**: {cited}")
        for issue in (r.get("issues") or [])[:2]:
            out.append(f"  - {issue}")
        if r.get("suggestion"):
            out.append(f"  - closest real record: {_registry_phrase(r['suggestion'])}")
    out.append("_Do not rely on flagged references until you have checked them yourself._")
    return "\n".join(out)


def report(summary: dict, title: str = "Citation check") -> str:
    """Full report for /citecheck: every entry, worst status first."""
    counts = summary["counts"]
    tally = " · ".join(f"{ICON[k]} {LABEL[k]}: {v}" for k, v in counts.items())
    out = [
        f"## {title}",
        f"{summary['checked']} reference(s) checked in {summary['seconds']} s · {tally}",
        "",
    ]
    severity = {status: rank for rank, status in enumerate(STATUS_ORDER)}
    for r in sorted(summary["results"], key=lambda item: severity[item["status"]]):
        out.append(_report_item(r))
        out.append(f"    - cited: {r['cited']}")
        if r["status"] == "verified" and r.get("registry"):
            out.append(f"    - registry: {_registry_phrase(r['registry'])}")
    out += [
        "",
        "Sources: doi.org, Crossref (incl. Retraction Watch notices), PubMed E-utilities, arXiv. "
        "“Not found” can also mean the work is not indexed (books, local journals, reports).",
    ]
    return "\n".join(out)
