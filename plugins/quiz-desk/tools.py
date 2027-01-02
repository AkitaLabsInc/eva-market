"""Parameter models and handlers for the quiz-desk plugin."""

from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_TYPE,
    MAX_AMOUNT,
    MIN_AMOUNT,
    QuizError,
    categories as _categories,
    category_count as _category_count,
    questions as _questions,
    status as _status,
)

Difficulty = Literal["easy", "medium", "hard"]
QuestionType = Literal["multiple", "boolean"]


class QuestionsParams(ToolParams):
    amount: int | None = Field(
        default=None,
        description=(
            f"Number of questions ({MIN_AMOUNT}-{MAX_AMOUNT}). Omit to use the "
            "plugin's default_amount setting (default 5)."
        ),
    )
    category_id: int | None = Field(
        default=None,
        description=(
            "Optional Open Trivia DB category id (see quiz_categories); omit for "
            "any category."
        ),
    )
    difficulty: Difficulty | None = Field(
        default=None,
        description="Optional difficulty: easy, medium or hard; omit for any.",
    )
    type: QuestionType = Field(
        default=DEFAULT_TYPE,
        description="Question type: multiple (default) or boolean.",
    )


class CountParams(ToolParams):
    category_id: int = Field(
        description="Open Trivia DB category id (see quiz_categories).",
    )


def _error(exc: QuizError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    if exc.response_code is not None:
        details["response_code"] = exc.response_code
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Open Trivia DB {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except QuizError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_categories(services: Services) -> Any:
    try:
        return _categories(services)
    except QuizError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("categories", exc)


def handle_count(services: Services, args: CountParams) -> Any:
    try:
        return _category_count(services, args.category_id)
    except QuizError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("count", exc)


def handle_questions(services: Services, args: QuestionsParams) -> Any:
    try:
        return _questions(
            services,
            amount=args.amount,
            category_id=args.category_id,
            difficulty=args.difficulty,
            question_type=args.type,
        )
    except QuizError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("questions", exc)
