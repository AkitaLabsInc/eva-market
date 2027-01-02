"""Quiz Desk for Eva — Open Trivia DB trivia questions, categories and counts.

Tools (toolset ``quiz-desk``):
- ``quiz_status``      source, limits, settings, rate-limit and licence notes
- ``quiz_categories``  live category list as {id, name}
- ``quiz_count``       question counts for one category
- ``quiz_questions``   trivia questions with HTML-decoded text and shuffled options

CLI: ``eva quiz status | categories | count | questions``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import CountParams, QuestionsParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "quiz-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="❓",
    summary="Show Quiz Desk source, limits and notes",
)
def quiz_status(ctx: ToolCall) -> object:
    """Report the Open Trivia DB source, limits, rate-limit and licence notes.

    Makes no network request. Returns {ok, provider, source, docs, endpoints,
    encoding, limits, request_timeout_seconds, known_categories, rate_limit,
    license}. `limits` carries {min_amount, default_amount, max_amount,
    public_api_max_amount, difficulties, types, default_type, category_id_optional,
    token_sessions_used, cached}. `known_categories` is a dated snapshot (24
    categories, ids 9-32, verified 2027-01-02); call quiz_categories for the live
    list. The public API allows about one request every 5 seconds per IP and its
    data is CC BY-SA 4.0 per opentdb.com (questions are user-contributed and may
    contain errors).
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗂️",
    summary="List Open Trivia DB categories",
)
def quiz_categories(ctx: ToolCall) -> object:
    """Fetch the Open Trivia DB category list.

    Calls GET https://opentdb.com/api_category.php (one request). Returns {ok,
    provider, count, categories, note}; each category is {id, name}, sorted by id.
    Use a category's `id` as `category_id` for quiz_questions or quiz_count.
    Rate limit: about one request every 5 seconds per IP; HTTP 429 or an API error
    returns a tool error with a reason.
    """
    return _tools.handle_categories(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔢",
    summary="Get question counts for a quiz category",
)
def quiz_count(ctx: ToolCall, args: CountParams) -> object:
    """Fetch question counts for one Open Trivia DB category.

    `category_id` is the numeric id from quiz_categories (required). Calls GET
    https://opentdb.com/api_count.php?category=<id> (one request). Returns {ok,
    provider, category_id, total, easy, medium, hard, note}. An unknown category id
    returns an error (Open Trivia DB answers with an empty body).
    """
    return _tools.handle_count(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🎯",
    summary="Fetch trivia questions from Open Trivia DB",
)
def quiz_questions(ctx: ToolCall, args: QuestionsParams) -> object:
    """Fetch trivia questions from Open Trivia DB.

    `amount` is 1-10; omit it for the plugin's default_amount setting (default 5).
    `category_id` is an optional id from quiz_categories (omit for any category);
    `difficulty` is easy, medium or hard (omit for any); `type` is multiple
    (default) or boolean. Calls GET https://opentdb.com/api.php with
    amount/category/difficulty/type (one request, no session token). Returns {ok,
    provider, questions, count, note}. Each question is {question, correct_answer,
    incorrect_answers, all_answers, category, difficulty, type}: text is decoded
    from the API's default HTML entities and `all_answers` is a shuffled
    permutation of correct + incorrect answers. Response codes 1-5 (no results,
    invalid parameter, token not found, token empty, rate limit) and HTTP 429
    return a tool error with a reason and response_code; wait ~5 seconds after a
    rate limit before retrying. Questions are user-contributed (CC BY-SA 4.0 per
    opentdb.com) and may contain errors.
    """
    return _tools.handle_questions(ctx.services, args)


__all__ = [
    "CountParams",
    "QuestionsParams",
    "TOOLSET",
    "plugin",
    "quiz_categories",
    "quiz_count",
    "quiz_questions",
    "quiz_status",
]
