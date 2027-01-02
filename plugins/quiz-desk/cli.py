"""CLI for ``eva quiz status|categories|count|questions``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    MAX_AMOUNT,
    MIN_AMOUNT,
    categories,
    category_count,
    questions,
    status,
)

ROOT_HELP = (
    "Usage: eva quiz status [--json]\n"
    "       eva quiz categories [--json]\n"
    "       eva quiz count --category-id ID [--json]\n"
    "       eva quiz questions [--amount N] [--category-id ID]\n"
    "                          [--difficulty easy|medium|hard] [--type multiple|boolean]\n"
    "                          [--json]\n"
    "\n"
    f"Open Trivia DB (https://opentdb.com) trivia. amount is {MIN_AMOUNT}-{MAX_AMOUNT}\n"
    "(default from the default_amount setting, 5). One request per call; the public API\n"
    "allows about one request every 5 seconds per IP. Questions are user-contributed,\n"
    "CC BY-SA 4.0 per opentdb.com, and may contain errors."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    detail = str(exc).strip() or type(exc).__name__
    return CliResult(f"✗ {detail}", 1)


def _format_status(result: Mapping[str, Any]) -> str:
    limits = result["limits"]
    cats = result["known_categories"]
    return "\n".join(
        [
            f"Quiz: {result['provider']} ({result['source']})",
            f"  amount {limits['min_amount']}-{limits['max_amount']} "
            f"(default {limits['default_amount']}) · "
            f"difficulty {'|'.join(limits['difficulties'])} · "
            f"type {'|'.join(limits['types'])} (default {limits['default_type']})",
            f"  timeout {result['request_timeout_seconds']}s · categories "
            f"{cats['count']} known (ids {cats['id_min']}-{cats['id_max']}, "
            f"verified {cats['verified']})",
            f"  rate limit: {result['rate_limit']}",
            f"  license: {result['license']}",
        ]
    )


def _format_categories(result: Mapping[str, Any]) -> str:
    lines = [f"{result['count']} categories:"]
    for row in result["categories"]:
        lines.append(f"  {row['id']:>3}  {row['name']}")
    return "\n".join(lines)


def _format_count(result: Mapping[str, Any]) -> str:
    return (
        f"Category {result['category_id']}: {result['total']} questions "
        f"(easy {result['easy']} · medium {result['medium']} · hard {result['hard']})"
    )


def _format_questions(result: Mapping[str, Any]) -> str:
    lines: list[str] = []
    for index, item in enumerate(result["questions"], 1):
        lines.append(f"{index}. {item['question']}")
        for letter, option in zip("ABCDEFGHIJ", item["all_answers"]):
            lines.append(f"   {letter}. {option}")
        meta = " · ".join(
            part for part in (item["difficulty"], item["type"], item["category"]) if part
        )
        answer = f"   Answer: {item['correct_answer']}"
        if meta:
            answer += f" ({meta})"
        lines.append(answer)
    if not lines:
        lines.append("No questions returned.")
    lines.append(result["note"])
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("quiz", "Quiz Desk — Open Trivia DB trivia questions")
    def quiz_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "quiz status",
        "Show Quiz Desk source, limits, rate limit and license",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def quiz_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "quiz categories",
        "List Open Trivia DB categories",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def quiz_categories_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = categories(ctx.services)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_categories(result))

    @plugin.cli_command(
        "quiz count",
        "Question counts for one category",
        arguments=(
            CliArgument("--category-id", "Category id (see `eva quiz categories`)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def quiz_count_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = category_count(ctx.services, args.get("category_id"))
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_count(result))

    @plugin.cli_command(
        "quiz questions",
        "Fetch trivia questions from Open Trivia DB",
        arguments=(
            CliArgument(
                "--amount",
                f"Number of questions ({MIN_AMOUNT}-{MAX_AMOUNT}, default from settings)",
                kind=int,
            ),
            CliArgument("--category-id", "Category id (see `eva quiz categories`)", kind=int),
            CliArgument("--difficulty", "easy, medium or hard (omit for any)"),
            CliArgument("--type", "multiple (default) or boolean"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def quiz_questions_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = questions(
                ctx.services,
                amount=args.get("amount"),
                category_id=args.get("category_id"),
                difficulty=args.get("difficulty"),
                question_type=args.get("type"),
            )
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_questions(result))
