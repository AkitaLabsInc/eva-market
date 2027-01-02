"""Trial Scout for Eva — ClinicalTrials.gov study search and detail (keyless API v2)."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import TrialDetailParams, TrialSearchParams

plugin = Plugin()
TOOLSET = "trial-scout"


@plugin.tool(toolset=TOOLSET, emoji="🧪", summary="ClinicalTrials.gov sources, limits and disclaimer")
def trial_status(ctx: ToolCall) -> object:
    """ClinicalTrials.gov API v2 endpoints, limits, timeout and disclaimer (no network).

    Returns {ok, plugin, version, keyless, sources, limits, settings, timeout_seconds,
    not_medical_advice, disclaimer, caveats, notes}. Keyless; makes no network request.
    ClinicalTrials.gov is a registry of self-reported study information: records can
    lag or be incomplete and nothing here is medical advice.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search ClinicalTrials.gov studies")
def trial_search(ctx: ToolCall, args: TrialSearchParams) -> object:
    """Search ClinicalTrials.gov studies by condition, term and/or location (keyless).

    `condition` (query.cond) and/or `term` (query.term) are required; `location`
    (query.locn) is optional. `status` defaults to RECRUITING and accepts a status
    enum, a comma-separated list, or ALL to omit the status filter. `limit` is 1-25
    (omit for the default_search_limit setting, default 10).

    Returns {ok, condition, location, term, status, limit, count, returned, results,
    attribution, disclaimer}. Each result is {nct_id, title, status, phase, study_type,
    sponsor, enrollment, conditions, interventions, start_date, completion_date,
    primary_completion_date, locations_top, locations_count, url}. `locations_top` is
    capped at 5; `count` is the registry's totalCount, not the number returned.

    Registry data can lag and recruiting status can change; not medical advice.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="ClinicalTrials.gov study details")
def trial_detail(ctx: ToolCall, args: TrialDetailParams) -> object:
    """Fetch one ClinicalTrials.gov study record by NCT id (keyless).

    `nct_id` must be exact: NCT followed by 8 digits. Returns the normalized record:
    {nct_id, title, official_title, status, status_verified_date, phase, study_type,
    sponsor, collaborators, enrollment, enrollment_type, conditions, interventions,
    design, start_date, primary_completion_date, completion_date, first_posted_date,
    last_update_posted_date, brief_summary, brief_summary_truncated, brief_summary_chars,
    eligibility: {sex, minimum_age, maximum_age, healthy_volunteers, std_ages, criteria,
    criteria_truncated, criteria_chars}, primary_outcomes, primary_outcomes_total,
    primary_outcomes_truncated, locations_top, locations_count, contacts_top,
    contacts_count, has_results, source_url, attribution, disclaimer}.

    Long text is truncated with disclosure: brief_summary (1200 chars), eligibility
    criteria (4000 chars), primary_outcomes (5) and locations_top (10). Eligibility
    criteria are self-reported and must be confirmed with the study team. Not medical
    advice — consult a qualified clinician.
    """
    return _tools.detail(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "TrialDetailParams",
    "TrialSearchParams",
    "plugin",
    "trial_detail",
    "trial_search",
    "trial_status",
]
