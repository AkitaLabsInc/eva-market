"""Reads the Lua data files KOReader writes: ``metadata.<ext>.lua`` sidecars and ``custom_metadata.lua``.

KOReader writes them with its ``dump`` module: a comment line, then ``return`` and one table
constructor, with ``[key] = value,`` fields and strings formatted by ``string.format("%q")``. KOReader
reads them back with ``dofile``, so any valid Lua expression of that shape must be read as Lua reads it.

This is a parser for that data subset of Lua, not an interpreter: it never runs code. It accepts
``return`` followed by one expression made of tables, strings, numbers, ``true``, ``false`` and
``nil``, with comments anywhere. A bare name is a global variable; KOReader's files have none, and
in an empty environment one reads as ``nil`` (this is how a ``tostring`` of infinity, ``inf``,
reads back). Escapes are LuaJIT's, as KOReader runs on LuaJIT: ``\\x``, ``\\z`` and ``\\u{...}`` are
read, and an unknown escape is an error. As with ``dofile``, a first line starting with ``#`` is
skipped. Anything else is an error, so the caller can fall back to the ``.old`` backup, as KOReader
does.

Lua strings are bytes. KOReader's text is UTF-8, so each string is decoded as UTF-8 once it is
complete (invalid bytes become U+FFFD). Tables become dicts; ``array`` gives the ``ipairs`` view.
"""
from __future__ import annotations

import math
import re

MAX_DEPTH = 100  # nested tables; Lua's own parser stops at about 200 nested levels


class LuaDataError(ValueError):
    pass


_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_KEYWORDS = {"and", "break", "do", "else", "elseif", "end", "false", "for", "function", "goto", "if",
             "in", "local", "nil", "not", "or", "repeat", "return", "then", "true", "until", "while"}
_HEX = re.compile(r"0[xX]([0-9A-Fa-f]*)(?:\.([0-9A-Fa-f]*))?(?:[pP]([+-]?[0-9]+))?")
_DEC = re.compile(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_DIGITS = "0123456789"  # Lua's lexer is ASCII-only; str.isdigit() also accepts "²"
_NAME_CHARS = _DIGITS + "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_"
_LONG_OPEN = re.compile(r"\[(=*)\[")
_SIMPLE_ESCAPES = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
                   "\\": "\\", '"': '"', "'": "'"}


class _Reader:
    def __init__(self, text: str, decode):
        # The text is the file's bytes decoded as Latin-1, so that one character is one byte.
        self.s = text
        self.i = 0
        self.decode = decode

    def error(self, message):
        line = self.s.count("\n", 0, self.i) + 1
        raise LuaDataError(f"line {line}: {message}")

    def skip(self):
        s, n = self.s, len(self.s)
        while self.i < n:
            c = s[self.i]
            if c in " \t\r\n\f\v":
                self.i += 1
            elif s.startswith("--", self.i):
                m = _LONG_OPEN.match(s, self.i + 2)
                if m:
                    close = "]" + m.group(1) + "]"
                    end = s.find(close, m.end())
                    if end < 0:
                        self.error("unfinished long comment")
                    self.i = end + len(close)
                else:
                    end = s.find("\n", self.i)
                    self.i = n if end < 0 else end + 1
            else:
                break

    def peek(self, text):
        self.skip()
        return self.s.startswith(text, self.i)

    def expect(self, text):
        if not self.peek(text):
            self.error(f"expected {text!r}")
        self.i += len(text)

    def name(self):
        self.skip()
        m = _NAME.match(self.s, self.i)
        return m.group(0) if m else None

    def value(self, depth):
        self.skip()
        if self.i >= len(self.s):
            self.error("unexpected end of file")
        c = self.s[self.i]
        if c == "{":
            return self.table(depth + 1)
        if c in "\"'":
            return self.short_string(c)
        if c == "[":
            m = _LONG_OPEN.match(self.s, self.i)
            if m:
                return self.long_string(m)
            self.error("unexpected '['")
        if c == "-" and not self.s.startswith("--", self.i):
            self.i += 1
            operand = self.value(depth)
            if isinstance(operand, bool) or not isinstance(operand, (int, float)):
                self.error("arithmetic on a value that is not a number")
            return -operand
        if c in _DIGITS or (c == "." and self.s[self.i + 1:self.i + 2] in tuple(_DIGITS)):
            return self.number()
        word = self.name()
        if word is not None:
            self.i += len(word)
            if word == "true":
                return True
            if word == "false":
                return False
            if word == "nil":
                return None
            if word in _KEYWORDS:
                self.error(f"unexpected {word!r}")
            # A global variable, read in an empty environment.
            if self.peek(".") or self.peek("[") or self.peek("(") or self.peek(":") or self.peek("{") \
                    or self.peek('"') or self.peek("'"):
                self.error("only data is read: no indexing or calls")
            return None
        self.error(f"unexpected {c!r}")

    def number(self):
        s, i = self.s, self.i
        try:
            return self._number(s, i)
        except LuaDataError:
            raise
        except (ValueError, OverflowError):
            self.error("number out of range")

    def _number(self, s, i):
        m = _HEX.match(s, i)
        if m and (m.group(1) or m.group(2)):
            whole, frac, exp = m.group(1), m.group(2), m.group(3)
            if frac is None and exp is None:
                value = int(whole, 16)
                result = float(value) if value >= 2 ** 53 else value
            else:
                mantissa = int(whole or "0", 16) + (int(frac, 16) / 16 ** len(frac) if frac else 0)
                result = math.ldexp(float(mantissa), int(exp or 0))
            end = m.end()
        else:
            m = _DEC.match(s, i)
            if not m:
                self.error("malformed number")
            text = m.group(0)
            result = float(text)
            if "." not in text and "e" not in text and "E" not in text and abs(result) < 2 ** 53:
                result = int(text)
            elif result.is_integer() and abs(result) < 2 ** 53:
                result = int(result)
            end = m.end()
        # Lua reads "3x" as a malformed number, not as 3 followed by a name.
        if end < len(s) and s[end] in _NAME_CHARS + ".":
            self.error("malformed number")
        self.i = end
        return result

    def short_string(self, quote):
        s, n = self.s, len(self.s)
        out = []
        i = self.i + 1
        while True:
            if i >= n:
                self.error("unfinished string")
            c = s[i]
            if c == quote:
                i += 1
                break
            if c in "\r\n":
                self.error("unfinished string")
            if c != "\\":
                j = i
                while j < n and s[j] not in (quote, "\\", "\r", "\n"):
                    j += 1
                out.append(s[i:j])
                i = j
                continue
            i += 1
            if i >= n:
                self.error("unfinished string")
            e = s[i]
            if e in _SIMPLE_ESCAPES:
                out.append(_SIMPLE_ESCAPES[e])
                i += 1
            elif e in "\r\n":
                # A backslash before a line break is a line break; \r\n and \n\r count as one.
                out.append("\n")
                i += 1
                if i < n and s[i] in "\r\n" and s[i] != e:
                    i += 1
            elif e in _DIGITS:
                j = i
                while j < n and j < i + 3 and s[j] in _DIGITS:
                    j += 1
                code = int(s[i:j])
                if code > 255:
                    self.error("decimal escape too large")
                out.append(chr(code))
                i = j
            elif e == "x":
                digits = s[i + 1:i + 3]
                if len(digits) != 2 or any(d not in "0123456789abcdefABCDEF" for d in digits):
                    self.error("hexadecimal digit expected")
                out.append(chr(int(digits, 16)))
                i += 3
            elif e == "z":
                i += 1
                while i < n and s[i] in " \t\r\n\f\v":
                    i += 1
            elif e == "u":
                m = re.compile(r"\{([0-9A-Fa-f]+)\}").match(s, i + 1)
                if not m or int(m.group(1), 16) > 0x7FFFFFFF:
                    self.error("UTF-8 value expected")
                out.append(_utf8_bytes(int(m.group(1), 16)))
                i = m.end()
            else:
                self.error("invalid escape sequence")
        self.i = i
        return self.decode("".join(out))

    def long_string(self, m):
        close = "]" + m.group(1) + "]"
        start = m.end()
        end = self.s.find(close, start)
        if end < 0:
            self.error("unfinished long string")
        body = self.s[start:end]
        # The first line break right after the opening bracket is skipped; line breaks become \n.
        body = re.sub(r"\r\n|\n\r|\r", "\n", body)
        if body.startswith("\n"):
            body = body[1:]
        self.i = end + len(close)
        return self.decode(body)

    def table(self, depth):
        if depth > MAX_DEPTH:
            self.error(f"tables nested more than {MAX_DEPTH} deep")
        self.expect("{")
        out = {}
        position = 1
        while True:
            if self.peek("}"):
                self.i += 1
                return out
            if self.peek("[") and not _LONG_OPEN.match(self.s, self.i):
                self.i += 1
                key = self.value(depth)
                self.expect("]")
                self.expect("=")
                value = self.value(depth)
                if key is None:
                    self.error("table index is nil")
                if isinstance(key, float) and math.isnan(key):
                    self.error("table index is NaN")
            else:
                word = self.name()
                if word is not None and word not in _KEYWORDS:
                    save = self.i
                    self.i += len(word)
                    if self.peek("=") and not self.peek("=="):
                        self.i += 1
                        key, value = word, self.value(depth)
                    else:
                        self.i = save
                        key, value = position, self.value(depth)
                        position += 1
                else:
                    key, value = position, self.value(depth)
                    position += 1
            if isinstance(key, float) and key.is_integer() and abs(key) < 2 ** 53:
                key = int(key)
            if value is None:
                out.pop(key, None)
            else:
                out[key] = value
            if self.peek(",") or self.peek(";"):
                self.i += 1
            elif not self.peek("}"):
                self.error("expected ',' or '}'")


def _utf8_bytes(code: int) -> str:
    """Lua's \\u{XXX}: the UTF-8 bytes of the code point, as one character per byte."""
    if code < 0x80:
        return chr(code)
    for limit, lead, count in ((0x800, 0xC0, 1), (0x10000, 0xE0, 2), (0x200000, 0xF0, 3),
                               (0x4000000, 0xF8, 4), (0x80000000, 0xFC, 5)):
        if code < limit:
            tail = []
            for _ in range(count):
                tail.append(chr(0x80 | (code & 0x3F)))
                code >>= 6
            return chr(lead | code) + "".join(reversed(tail))
    raise LuaDataError("UTF-8 value too large")


def _decode(latin1: str) -> str:
    return latin1.encode("latin-1").decode("utf-8", errors="replace")


def loads(data: bytes, raw: bool = False):
    """The value a Lua data file returns. With raw, strings keep their bytes (one character per
    byte, Latin-1) instead of being decoded as UTF-8."""
    text = data.decode("latin-1")
    if text.startswith("#"):  # Lua skips a first line that starts with '#'
        end = text.find("\n")
        text = "" if end < 0 else text[end:]
    reader = _Reader(text, (lambda s: s) if raw else _decode)
    if reader.name() != "return":
        reader.error("expected 'return'")
    reader.i += len("return")
    value = reader.value(0)
    if reader.peek(";"):
        reader.i += 1
    reader.skip()
    if reader.i != len(reader.s):
        reader.error("unexpected text after the value")
    return value


def array(table) -> list:
    """The ipairs view of a table: values at 1, 2, 3, ... up to the first missing index."""
    if not isinstance(table, dict):
        return []
    out = []
    k = 1
    while k in table:
        out.append(table[k])
        k += 1
    return out
