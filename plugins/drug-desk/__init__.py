"""Drug Desk for Eva — Canadian drug registry, shortages, U.S. labels and interaction text."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    DrugInteractionsParams,
    DrugLabelParams,
    DrugSearchParams,
    DrugShortagesParams,
)

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "drug-desk"


@plugin.tool(toolset=TOOLSET, emoji="🩺", summary="Drug Desk sources, limits and disclaimers")
def drug_status(ctx: ToolCall) -> object:
    """Drug Desk sources, coverage, limits, timeout and disclaimers (no network).

    Returns {ok, plugin, version, keyless_sources, auth_required_sources, countries,
    coverage, sources, limits, settings, timeout_seconds, disclaimers, caveats, notes}.
    `settings` reports only whether Health Product Shortages credentials are configured
    (never their values).

    Sources: Health Canada Drug Product Database (DPD, keyless), NLM DailyMed (keyless),
    NLM RxNorm (keyless), openFDA drug labels (keyless) and Health Product Shortages
    Canada (free account required). Informational only — not medical advice; no dosing
    advice is provided. Verify with a pharmacist or physician.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search Canadian DPD and U.S. DailyMed")
def drug_search(ctx: ToolCall, args: DrugSearchParams) -> object:
    """Search drug products in Health Canada's DPD and/or U.S. DailyMed (keyless).

    `query` is a drug or brand name, or an 8-digit Canadian DIN. `source` is
    "all" (default: DPD + DailyMed), "canada" (DPD only) or "us" (DailyMed only).
    `limit` is 1-25 per source (omit for the plugin's default_search_limit).

    Returns {ok, query, source, count, results, source_counts, totals, errors, note,
    disclaimer}. DPD rows carry {name, brand_names, din, ingredient, company, status,
    drug_code, class_name, descriptor, last_update_date, source, source_url}; DailyMed
    hits carry {name, brand_names, din, ingredient, company, status, setid, title,
    published_date, spl_version, source, source_url}. `ingredient` and `status` are
    null in search rows (the DPD drugproduct endpoint does not return them).

    DPD is queried only with a brandname or DIN filter (never a bulk dump). With
    source="all", a failure of one source is reported in `errors` while results from
    the other are still returned; if nothing matches the tool returns a ToolError with
    `reason: "not_found"`. Empty query → `invalid_query`; bad source → `invalid_source`.

    Informational only — not medical advice. Verify with a pharmacist or physician.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📦", summary="Canadian drug shortage reports")
def drug_shortages(ctx: ToolCall, args: DrugShortagesParams) -> object:
    """Search Health Product Shortages Canada reports for drug shortages/discontinuations.

    `query` optionally filters by drug name, brand or 8-digit DIN; `limit` is 1-50
    (default 20). Requires a free healthproductshortages.ca account: configure
    shortages_api_email plus DRUG_DESK_SHORTAGES_PASSWORD (profile secret) or
    shortages_api_password. Without credentials the tool returns a ToolError with
    `reason: "auth_required"` explaining this; rejected credentials → `auth_failed`.

    Returns {ok, query, count, total, limit, offset, page, total_pages, shortages,
    source, source_url, attribution, note, disclaimer}. Each report is normalized to
    {id, drug, company, strength, dosage_form, status, type, din, start_date,
    estimated_end, tier, updated_date, source, source_url}; missing fields are null.

    Health Product Shortages Canada replaced drugshortagescanada.ca in January 2026;
    the old keyless /api/v1/drugshortages endpoint redirects and answers HTTP 404.
    Reports are manufacturer-submitted and can lag actual supply. Informational only —
    not medical advice; confirm availability with your pharmacy.
    """
    return _tools.shortages(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📄", summary="DailyMed label sections and uses")
def drug_label(ctx: ToolCall, args: DrugLabelParams) -> object:
    """Read an FDA-approved drug label from NLM DailyMed (keyless).

    Give `query` (drug name) to search DailyMed and open the top match, or `setid`
    (SPL setid UUID) to open a specific label. `limit` caps search matches (1-10,
    default 5). Returns {ok, query, setid, title, manufacturer, effective_date,
    uses_short, sections, section_keys, truncated, matches, match_count, source, url,
    attribution, disclaimer}. `matches` lists the DailyMed search hits; `url` is the
    citable DailyMed page.

    `sections` contains capped plain-text sections when present: boxed_warning,
    indications_and_usage, contraindications, warnings_and_cautions, adverse_reactions,
    drug_interactions, dosage_forms_and_strengths, description, clinical_studies,
    how_supplied. Text is capped (1500 chars/section, 6000 total) and `truncated`
    flags any cut. Dosage and administration is deliberately not returned — ask a
    pharmacist or physician for dosing questions.

    Unknown drug/setid → ToolError `not_found`; malformed setid → `invalid_setid`.
    U.S. labeling may differ from Canadian product monographs. Informational only —
    not medical advice.
    """
    return _tools.label(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⚠️", summary="Interaction label text via RxNorm + openFDA")
def drug_interactions(ctx: ToolCall, args: DrugInteractionsParams) -> object:
    """Gather Drug Interactions label text for 2-8 drugs (keyless).

    Pass `names` (e.g. ["warfarin", "ibuprofen"]) or `rxcuis` (e.g. ["11289", "5640"]),
    not both, 2-8 items. Names and RxCUIs are resolved with NLM RxNorm; each drug's
    FDA label "Drug Interactions" section is then read from openFDA.

    IMPORTANT: NLM retired the RxNav drug-drug interaction API on 2024-01-02 —
    /REST/interaction/list.json now returns HTTP 404. This tool therefore returns
    label text per drug, not a pairwise severity check (`pairwise_available: false`),
    and says so in `note`. Do not treat it as a complete interaction checker.

    Returns {ok, drugs, interactions, missing, errors, pairwise_available, source,
    note, disclaimer}. Each entry in `interactions` is {severity, description, drugs,
    drug, rxcui, source, label_set_id, label_url, kind} — `severity` is always null
    because label sections do not carry severity grades. `description` is capped at
    1200 chars. Unknown drugs are listed in `missing`; if none yield interaction text
    the tool returns ToolError `not_found` (or the upstream reason if every request
    failed). Informational only — not medical advice; ask a pharmacist.
    """
    return _tools.interactions(ctx.services, args)


__all__ = [
    "TOOLSET",
    "DrugInteractionsParams",
    "DrugLabelParams",
    "DrugSearchParams",
    "DrugShortagesParams",
    "drug_interactions",
    "drug_label",
    "drug_search",
    "drug_shortages",
    "drug_status",
    "plugin",
]
