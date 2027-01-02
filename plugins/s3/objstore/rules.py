"""Named backup targets from a small YAML subset, parsed with the stdlib only.

A rules file maps names to ``prefix``/``source`` fields, optionally wrapped
in a top-level ``rules:`` mapping::

    daily-backup:
      prefix: backups/my-project/{date}
      source: ~/my-project

Only that block shape is understood (plus quoted scalars and comments);
anything else is reported as a malformed rules file instead of being
guessed at. Placeholders ``{date}``, ``{ts}``, ``{year}``, ``{month}`` and
``{day}`` expand in UTC.
"""

from __future__ import annotations

import os
import string
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

PLACEHOLDERS = {"date", "ts", "year", "month", "day"}
OPERATIONS = {"push", "pull", "ls", "rm"}


@dataclass(frozen=True)
class Rule:
    prefix: str
    source: str | None


def _unquote(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        body = text[1:-1]
        return body.replace('\\"', '"').replace("\\\\", "\\")
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1].replace("''", "'")
    return text


def _rows(text: str) -> list[tuple[int, str, str]]:
    rows: list[tuple[int, str, str]] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        key, sep, value = stripped.partition(":")
        if not sep or not key.strip():
            raise ValueError("S3 backup rules must be a top-level YAML mapping")
        value = value.strip()
        if value and value[0] not in "\"'" and " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        rows.append((indent, key.strip(), _unquote(value)))
    return rows


def _reject_unsafe(value: str, rule_name: str, field: str) -> None:
    if value.startswith("/"):
        raise ValueError(f"S3 backup rule '{rule_name}' {field} must be relative, not absolute")
    if ".." in value.replace("\\", "/").split("/"):
        raise ValueError(f"S3 backup rule '{rule_name}' {field} must not contain '..'")


def _reject_bad_placeholders(value: str, rule_name: str, field: str) -> None:
    try:
        parsed = list(string.Formatter().parse(value))
    except ValueError as exc:
        raise ValueError(
            f"S3 backup rule '{rule_name}' has an invalid template in {field}: {exc}"
        ) from exc
    for _literal, name, spec, conversion in parsed:
        if name is None:
            continue
        if name not in PLACEHOLDERS:
            raise ValueError(
                f"S3 backup rule '{rule_name}' has unknown template '{{{name}}}' in {field}"
            )
        if spec or conversion:
            raise ValueError(
                f"S3 backup rule '{rule_name}' uses unsupported formatting in {field}"
            )


def parse_rule_book(text: str) -> dict[str, Rule]:
    rows = _rows(text)
    if not rows:
        raise ValueError("S3 backup rules must be a top-level YAML mapping")

    start = 0
    # A leading `rules:` line with no value wraps the named entries.
    if rows[0][1] == "rules" and rows[0][2] == "":
        if len(rows) < 2:
            raise ValueError("S3 backup rules must be a top-level YAML mapping")
        start = 1
    name_indent = rows[start][0]

    book: dict[str, dict[str, str]] = {}
    current: str | None = None
    for indent, key, value in rows[start:]:
        if indent == name_indent:
            if value:
                raise ValueError(f"S3 backup rule '{key}' must be a mapping")
            if not key:
                raise ValueError("S3 backup rule names must be non-empty strings")
            current = key
            book[current] = {}
        elif indent > name_indent and current is not None:
            book[current][key] = value
        else:
            raise ValueError("S3 backup rules must be a top-level YAML mapping")

    validated: dict[str, Rule] = {}
    for name, fields in book.items():
        prefix = fields.get("prefix")
        if not isinstance(prefix, str) or not prefix:
            raise ValueError(f"S3 backup rule '{name}' requires a string 'prefix'")
        source = fields.get("source")
        _reject_unsafe(prefix, name, "prefix")
        _reject_bad_placeholders(prefix, name, "prefix")
        if source is not None:
            _reject_unsafe(source, name, "source")
            _reject_bad_placeholders(source, name, "source")
        validated[name] = Rule(prefix=prefix, source=source)
    return validated


def load_rule_book(path: str | Path) -> dict[str, Rule]:
    rules_path = Path(path).expanduser()
    try:
        text = rules_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise RuntimeError(f"S3 backup rules file not found: {rules_path}") from exc
    except OSError as exc:
        raise RuntimeError(f"Unable to read S3 backup rules file: {exc}") from exc
    return parse_rule_book(text)


def _expand(value: str, moment: datetime) -> str:
    when = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    when = when.astimezone(timezone.utc)
    fills = {
        "date": when.strftime("%Y-%m-%d"),
        "ts": when.isoformat(),
        "year": when.strftime("%Y"),
        "month": when.strftime("%m"),
        "day": when.strftime("%d"),
    }
    try:
        return value.format_map(fills)
    except (KeyError, ValueError) as exc:
        raise ValueError(f"Unable to render S3 backup rule template: {exc}") from exc


def expand_rule(
    name: str,
    operation: str,
    path: str | Path,
    now: datetime | None = None,
) -> dict[str, str | None]:
    """Resolve one named rule to its local source and remote prefix for *operation*."""
    if operation not in OPERATIONS:
        raise ValueError(f"Unsupported S3 backup rule operation: {operation}")
    if not isinstance(name, str) or not name:
        raise ValueError("S3 backup rule name must be a non-empty string")
    book = load_rule_book(path)
    if name not in book:
        raise KeyError(f"S3 backup rule not found: {name}")
    rule = book[name]
    moment = now or datetime.now(timezone.utc)
    return {
        "local": os.path.expanduser(_expand(rule.source, moment)) if rule.source is not None else None,
        "remote": _expand(rule.prefix, moment),
    }
