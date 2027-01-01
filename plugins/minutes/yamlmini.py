"""A small, dependency-free YAML subset parser for Minutes documents.

Adapted from Strategy Lab's ``yaml_dsl.py`` (same project, MIT). Minutes
prefers the standard library only, and meeting specs are small, plain documents.
The supported subset covers:

* block mappings (``key: value`` and nested indented blocks)
* block sequences (``- item``), including ``- key: value`` mapping items
* single-line flow sequences (``[a, b]``) and flow mappings (``{a: 1, b: 2}``),
  nested to any depth
* quoted strings (single or double), plain scalars, comments, ``---`` markers
* literal (``|``) and folded (``>``) block scalars with optional ``-``/``+``
  chomping (expanded before parsing)

Explicitly rejected with a clear error: anchors/aliases, tags, multi-line flow
collections, multiple documents and tabs used for indentation. ``parse_yaml``
returns plain Python values (dict/list/str/int/float/bool/None).
"""

from __future__ import annotations

import json
import re
from typing import Any

__all__ = ["YamlDslError", "parse_yaml"]


class YamlDslError(ValueError):
    """Raised for YAML outside the supported subset, or malformed YAML."""


_INT_RE = re.compile(r"^[-+]?\d+$")
_FLOAT_RE = re.compile(r"^[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?$")
_TRUE = frozenset({"true", "True", "TRUE"})
_FALSE = frozenset({"false", "False", "FALSE"})
_NULL = frozenset({"null", "Null", "NULL", "~"})
_HEX = frozenset("0123456789abcdefABCDEF")


# ── line preparation ───────────────────────────────────────────────────────────


def _strip_comment(line: str) -> str:
    """Remove a trailing ``# comment`` outside quoted strings."""
    out: list[str] = []
    quote: str | None = None
    i = 0
    length = len(line)
    while i < length:
        ch = line[i]
        if quote is not None:
            out.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < length:
                out.append(line[i + 1])
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < length and line[i + 1] == "'":
                    out.append(line[i + 1])
                    i += 2
                    continue
                quote = None
        else:
            if ch in ("'", '"'):
                quote = ch
                out.append(ch)
            elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
                break
            else:
                out.append(ch)
        i += 1
    return "".join(out).rstrip()


def _preprocess(text: str) -> list[tuple[int, int, str]]:
    """Return ``(lineno, indent, content)`` for every content line."""
    if not isinstance(text, str):
        raise YamlDslError("YAML document must be text")
    lines: list[tuple[int, int, str]] = []
    for lineno, raw in enumerate(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"), 1):
        leading = raw[: len(raw) - len(raw.lstrip(" \t"))]
        if "\t" in leading:
            raise YamlDslError(f"line {lineno}: tabs are not supported for indentation; use spaces")
        stripped = raw.lstrip(" ")
        indent = len(raw) - len(stripped)
        content = _strip_comment(stripped)
        if not content:
            continue
        if content in ("---", "...") and indent == 0:
            continue
        lines.append((lineno, indent, content))
    if not lines:
        raise YamlDslError("empty YAML document")
    return lines


# ── scalar and flow parsing ────────────────────────────────────────────────────


def _parse_plain(text: str) -> Any:
    value = text.strip()
    if value in _NULL:
        return None
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    if _INT_RE.match(value):
        return int(value)
    if "." in value or "e" in value or "E" in value:
        if _FLOAT_RE.match(value):
            return float(value)
    return value


def _decode_double(text: str, lineno: int) -> tuple[str, int]:
    """Decode a double-quoted string starting at text[0] == '\"'; return (value, next_index)."""
    out: list[str] = []
    i = 1
    escapes = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "/": "/", "0": "\0"}
    while i < len(text):
        ch = text[i]
        if ch == '"':
            return "".join(out), i + 1
        if ch == "\\":
            i += 1
            if i >= len(text):
                break
            esc = text[i]
            if esc in escapes:
                out.append(escapes[esc])
            elif esc == "u":
                digits = text[i + 1 : i + 5]
                if len(digits) != 4 or any(d not in _HEX for d in digits):
                    raise YamlDslError(f"line {lineno}: invalid \\u escape in double-quoted string")
                out.append(chr(int(digits, 16)))
                i += 4
            else:
                raise YamlDslError(f"line {lineno}: unsupported escape '\\{esc}' in double-quoted string")
        else:
            out.append(ch)
        i += 1
    raise YamlDslError(f"line {lineno}: unterminated double-quoted string")


def _decode_single(text: str, lineno: int) -> tuple[str, int]:
    """Decode a single-quoted string starting at text[0] == "'"; return (value, next_index)."""
    out: list[str] = []
    i = 1
    while i < len(text):
        ch = text[i]
        if ch == "'":
            if i + 1 < len(text) and text[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            return "".join(out), i + 1
        out.append(ch)
        i += 1
    raise YamlDslError(f"line {lineno}: unterminated single-quoted string")


class _FlowParser:
    """Recursive parser for one-line flow collections."""

    def __init__(self, text: str, lineno: int) -> None:
        self.text = text
        self.pos = 0
        self.lineno = lineno

    def error(self, message: str) -> YamlDslError:
        return YamlDslError(f"line {self.lineno}: {message}")

    def skip_ws(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos] == " ":
            self.pos += 1

    def peek(self) -> str:
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def parse_value(self) -> Any:
        self.skip_ws()
        ch = self.peek()
        if ch == "[":
            return self.parse_seq()
        if ch == "{":
            return self.parse_map()
        if ch in ("'", '"'):
            return self.parse_quoted()
        return self.parse_plain_scalar()

    def parse_quoted(self) -> str:
        start = self.pos
        if self.text[start] == '"':
            value, consumed = _decode_double(self.text[start:], self.lineno)
        else:
            value, consumed = _decode_single(self.text[start:], self.lineno)
        self.pos = start + consumed
        return value

    def parse_plain_scalar(self) -> Any:
        start = self.pos
        while self.pos < len(self.text) and self.text[self.pos] not in ",]}":
            self.pos += 1
        raw = self.text[start : self.pos].strip()
        if raw == "":
            return None
        if raw[0] in "&*!|>":
            raise self.error("anchors, aliases, tags and block scalars are not supported")
        return _parse_plain(raw)

    def parse_seq(self) -> list[Any]:
        self.pos += 1  # '['
        items: list[Any] = []
        self.skip_ws()
        if self.peek() == "]":
            self.pos += 1
            return items
        while True:
            items.append(self.parse_value())
            self.skip_ws()
            ch = self.peek()
            if ch == ",":
                self.pos += 1
                self.skip_ws()
                if self.peek() == "]":
                    self.pos += 1
                    return items
                continue
            if ch == "]":
                self.pos += 1
                return items
            raise self.error("unterminated or malformed flow sequence")

    def parse_map(self) -> dict[str, Any]:
        self.pos += 1  # '{'
        result: dict[str, Any] = {}
        self.skip_ws()
        if self.peek() == "}":
            self.pos += 1
            return result
        while True:
            self.skip_ws()
            if self.peek() in ("'", '"'):
                key = self.parse_quoted()
            else:
                start = self.pos
                while self.pos < len(self.text) and self.text[self.pos] not in ":,}":
                    self.pos += 1
                key = self.text[start : self.pos].strip()
                if not key:
                    raise self.error("empty key in flow mapping")
            self.skip_ws()
            if self.peek() != ":":
                raise self.error("flow mapping entries need 'key: value'")
            self.pos += 1
            result[str(key)] = self.parse_value()
            self.skip_ws()
            ch = self.peek()
            if ch == ",":
                self.pos += 1
                self.skip_ws()
                if self.peek() == "}":
                    self.pos += 1
                    return result
                continue
            if ch == "}":
                self.pos += 1
                return result
            raise self.error("unterminated or malformed flow mapping")


def _parse_inline(text: str, lineno: int) -> Any:
    if text.startswith(("|", ">")):
        raise YamlDslError(f"line {lineno}: block scalars ('|' and '>') are not supported")
    if text.startswith(("&", "*", "!")):
        raise YamlDslError(f"line {lineno}: anchors, aliases and tags are not supported")
    if text.startswith("["):
        parser = _FlowParser(text, lineno)
        value = parser.parse_value()
        parser.skip_ws()
        if parser.pos != len(text):
            raise YamlDslError(f"line {lineno}: unexpected text after flow sequence")
        return value
    if text.startswith("{"):
        parser = _FlowParser(text, lineno)
        value = parser.parse_value()
        parser.skip_ws()
        if parser.pos != len(text):
            raise YamlDslError(f"line {lineno}: unexpected text after flow mapping")
        return value
    if text.startswith('"'):
        value, consumed = _decode_double(text, lineno)
        if consumed != len(text):
            raise YamlDslError(f"line {lineno}: unexpected text after double-quoted string")
        return value
    if text.startswith("'"):
        value, consumed = _decode_single(text, lineno)
        if consumed != len(text):
            raise YamlDslError(f"line {lineno}: unexpected text after single-quoted string")
        return value
    return _parse_plain(text)


# ── block parsing ──────────────────────────────────────────────────────────────


def _scan_key_colon(content: str) -> int | None:
    """Index of the ':' that separates a mapping key from its value, or None."""
    quote: str | None = None
    depth = 0
    i = 0
    while i < len(content):
        ch = content[i]
        if quote is not None:
            if quote == '"' and ch == "\\" and i + 1 < len(content):
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < len(content) and content[i + 1] == "'":
                    i += 2
                    continue
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == ":" and depth == 0 and (i + 1 == len(content) or content[i + 1] == " "):
            return i
        i += 1
    return None


def _split_key(content: str, lineno: int) -> tuple[str, str]:
    index = _scan_key_colon(content)
    if index is None:
        raise YamlDslError(f"line {lineno}: expected 'key: value'")
    raw_key = content[:index].strip()
    if not raw_key:
        raise YamlDslError(f"line {lineno}: missing key before ':'")
    if raw_key[0] in ("'", '"'):
        key = _parse_inline(raw_key, lineno)
    else:
        key = raw_key
    if not isinstance(key, str) or not key:
        raise YamlDslError(f"line {lineno}: mapping keys must be non-empty strings")
    return key, content[index + 1 :].strip()


def _parse_mapping(lines: list[tuple[int, int, str]], i: int, indent: int) -> tuple[dict[str, Any], int]:
    result: dict[str, Any] = {}
    while i < len(lines):
        lineno, ind, content = lines[i]
        if ind < indent:
            break
        if ind > indent:
            raise YamlDslError(f"line {lineno}: unexpected indentation")
        if content == "-" or content.startswith("- "):
            raise YamlDslError(f"line {lineno}: sequence item where a mapping key was expected")
        key, rest = _split_key(content, lineno)
        if key in result:
            raise YamlDslError(f"line {lineno}: duplicate key '{key}'")
        i += 1
        if rest == "":
            if i < len(lines) and lines[i][1] > indent:
                value, i = _parse_block(lines, i, lines[i][1])
            else:
                value = None
        else:
            value = _parse_inline(rest, lineno)
        result[key] = value
    return result, i


def _parse_sequence(lines: list[tuple[int, int, str]], i: int, indent: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    while i < len(lines):
        lineno, ind, content = lines[i]
        if ind < indent:
            break
        if ind > indent:
            raise YamlDslError(f"line {lineno}: unexpected indentation")
        if not (content == "-" or content.startswith("- ")):
            break
        after = content[1:]
        rest = after.lstrip(" ")
        rest_col = ind + 1 + (len(after) - len(rest))
        i += 1
        if rest == "":
            if i < len(lines) and lines[i][1] > indent:
                item, i = _parse_block(lines, i, lines[i][1])
            else:
                item = None
        elif rest.startswith(("[", "{", "'", '"')):
            item = _parse_inline(rest, lineno)
        elif _scan_key_colon(rest) is not None:
            # `- key: value` starts a mapping item; following lines more indented
            # than the dash continue that mapping at the column where `rest` starts.
            synthetic: list[tuple[int, int, str]] = [(lineno, rest_col, rest)]
            j = i
            while j < len(lines) and lines[j][1] > indent:
                synthetic.append(lines[j])
                j += 1
            item, consumed = _parse_mapping(synthetic, 0, rest_col)
            if consumed != len(synthetic):
                extra = synthetic[consumed]
                raise YamlDslError(f"line {extra[0]}: inconsistent indentation in sequence item")
            i = j
        else:
            item = _parse_inline(rest, lineno)
        items.append(item)
    return items, i


def _parse_block(lines: list[tuple[int, int, str]], i: int, indent: int) -> tuple[Any, int]:
    content = lines[i][2]
    if content == "-" or content.startswith("- "):
        return _parse_sequence(lines, i, indent)
    return _parse_mapping(lines, i, indent)


_BLOCK_VALUE_RE = re.compile(
    r"^(?P<indent>[ ]*)(?P<dash>-\s+)?(?P<key>[^:\n]+?):\s*(?P<style>[|>])(?P<chomp>[+-]?)\s*(?:#.*)?$"
)
_BLOCK_ITEM_RE = re.compile(
    r"^(?P<indent>[ ]*)-\s+(?P<style>[|>])(?P<chomp>[+-]?)\s*(?:#.*)?$"
)


def _fold_block(lines: list[str]) -> str:
    """Fold the lines of a ``>`` block scalar: single newlines become spaces."""
    paragraphs: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if line.strip() == "":
            if current:
                paragraphs.append(current)
                current = []
        else:
            current.append(line)
    if current:
        paragraphs.append(current)
    return "\n\n".join(" ".join(part) for part in paragraphs)


def _expand_block_scalars(text: str) -> str:
    """Replace ``key: |`` / ``- |`` block scalars with JSON-quoted inline strings."""
    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    output: list[str] = []
    i = 0
    while i < len(raw_lines):
        raw = raw_lines[i]
        match = _BLOCK_VALUE_RE.match(raw) or _BLOCK_ITEM_RE.match(raw)
        if match is None:
            output.append(raw)
            i += 1
            continue
        indent_text = match.group("indent")
        dash = match.groupdict().get("dash") or ""
        base_indent = len(indent_text) + len(dash)
        # Find the block: following blank lines or lines indented deeper than the header.
        j = i + 1
        last_content = i
        while j < len(raw_lines):
            candidate = raw_lines[j]
            if candidate.strip() == "":
                j += 1
                continue
            leading = len(candidate) - len(candidate.lstrip(" "))
            if leading > base_indent:
                last_content = j
                j += 1
                continue
            break
        block_lines = raw_lines[i + 1 : last_content + 1]
        non_empty = [line for line in block_lines if line.strip()]
        strip_indent = min(
            (len(line) - len(line.lstrip(" ")) for line in non_empty), default=0
        )
        content_lines = [
            line[strip_indent:] if line.strip() else "" for line in block_lines
        ]
        style = match.group("style")
        chomp = match.groupdict().get("chomp") or ""
        if style == ">":
            value = _fold_block(content_lines)
            if value and chomp == "":
                value += "\n"
        else:
            value = "\n".join(content_lines)
            if value and chomp == "":
                value += "\n"
        if chomp == "-":
            value = value.rstrip("\n")
        elif chomp == "+":
            value += "\n" * (len(raw_lines) - last_content - 1 if last_content < j else 0)
        replacement = json.dumps(value)
        if dash:
            key = match.groupdict().get("key")
            if key is not None:
                output.append(f"{indent_text}{dash}{key}: {replacement}")
            else:
                output.append(f"{indent_text}- {replacement}")
        else:
            output.append(f"{indent_text}{match.group('key')}: {replacement}")
        i = last_content + 1
    return "\n".join(output)


def parse_yaml(text: str) -> Any:
    """Parse a YAML document in the supported subset into plain Python values."""
    lines = _preprocess(_expand_block_scalars(text))
    value, index = _parse_block(lines, 0, lines[0][1])
    if index != len(lines):
        lineno = lines[index][0]
        raise YamlDslError(f"line {lineno}: unexpected indentation or content")
    return value
