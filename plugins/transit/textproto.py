"""Tolerant parser for GTFS-Realtime textproto, including JSON-style entities.

Some feeds (notably TTC's ``/alerts/all?format=text``) serve a textproto file whose
last few ``entity { ... }`` blocks are written in JSON syntax (quoted camelCase keys,
arrays, commas) while the rest is classic textproto. This parser accepts both shapes
in one token stream:

- ``key: value`` / ``key { ... }`` / ``key: { ... }`` textproto entries,
- quoted or bare keys, optional commas/semicolons between entries,
- JSON arrays (``[ {...}, {...} ]``), quoted strings with escapes, bare enums/numbers.

Repeated keys become lists; camelCase keys are folded to snake_case so downstream
normalisation sees one shape. It is deliberately strict about a truncated file (an
unterminated string or block raises ``ParseError``) and never evaluates input.
"""

from __future__ import annotations

import re
from typing import Any

_PUNCT = "{}:[],;"
_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
}


class ParseError(ValueError):
    """The textproto payload was malformed or truncated."""


def camel_to_snake(name: str) -> str:
    """Fold camelCase JSON keys (``headerText``) to snake_case (``header_text``)."""
    if "_" in name or not any(ch.isupper() for ch in name):
        return name
    folded = re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", name)
    return folded.lower()


def tokenize(text: str) -> list[Any]:
    """Split *text* into punctuation strings and ``("str"|"atom", value)`` tuples."""
    tokens: list[Any] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if ch == "#":
            end = text.find("\n", i)
            i = n if end < 0 else end + 1
            continue
        if ch in _PUNCT:
            tokens.append(ch)
            i += 1
            continue
        if ch == '"':
            buf: list[str] = []
            j = i + 1
            while j < n:
                c = text[j]
                if c == "\\":
                    nxt = text[j + 1] if j + 1 < n else ""
                    if nxt == "u" and j + 5 < n:
                        try:
                            buf.append(chr(int(text[j + 2 : j + 6], 16)))
                            j += 6
                            continue
                        except ValueError:
                            pass
                    buf.append(_ESCAPES.get(nxt, nxt))
                    j += 2
                    continue
                if c == '"':
                    break
                buf.append(c)
                j += 1
            if j >= n:
                raise ParseError("unterminated string")
            tokens.append(("str", "".join(buf)))
            i = j + 1
            continue
        j = i
        while j < n and text[j] not in " \t\r\n{}:[],;\"":
            j += 1
        if j == i:
            raise ParseError(f"unexpected character {ch!r} at offset {i}")
        tokens.append(("atom", text[i:j]))
        i = j
    return tokens


def parse_textproto(text: str) -> dict[str, Any]:
    """Parse a GTFS-RT textproto (or JSON-hybrid) document into nested dicts/lists."""
    tokens = tokenize(text)
    pos = 0
    total = len(tokens)

    def parse_block(end: str | None) -> dict[str, Any]:
        nonlocal pos
        obj: dict[str, Any] = {}
        while pos < total:
            tok = tokens[pos]
            if tok == end:
                pos += 1
                return obj
            if tok in (",", ";"):
                pos += 1
                continue
            if not isinstance(tok, tuple):
                raise ParseError(f"unexpected token {tok!r} at token {pos}")
            key = camel_to_snake(tok[1])
            pos += 1
            if pos < total and tokens[pos] == ":":
                pos += 1
            if pos >= total:
                raise ParseError(f"missing value for {key!r}")
            value = parse_value()
            _store(obj, key, value)
        if end is not None:
            raise ParseError(f"missing {end!r}")
        return obj

    def parse_value() -> Any:
        nonlocal pos
        tok = tokens[pos]
        if tok == "{":
            pos += 1
            return parse_block("}")
        if tok == "[":
            pos += 1
            items: list[Any] = []
            while pos < total and tokens[pos] != "]":
                if tokens[pos] == ",":
                    pos += 1
                    continue
                items.append(parse_value())
            if pos >= total:
                raise ParseError("missing ']'")
            pos += 1
            return items
        if isinstance(tok, tuple):
            pos += 1
            return tok[1]
        raise ParseError(f"unexpected token {tok!r} at token {pos}")

    if total == 0:
        return {}
    return parse_block(None)


def _store(obj: dict[str, Any], key: str, value: Any) -> None:
    """Add *value* under *key*, promoting repeats and arrays to a flat list."""
    if key not in obj:
        obj[key] = value
        return
    existing = obj[key]
    if not isinstance(existing, list):
        existing = [existing]
    if isinstance(value, list):
        existing.extend(value)
    else:
        existing.append(value)
    obj[key] = existing


__all__ = ["ParseError", "camel_to_snake", "parse_textproto", "tokenize"]
