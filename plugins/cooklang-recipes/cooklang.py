"""A Cooklang parser that follows the Cooklang specification (version 10 of its canonical tests).

The grammar is https://github.com/cooklang/spec/blob/main/EBNF.md and its notes:

* The YAML front matter is split off first. Comments (``--`` to the end of the line and ``[- -]``)
  and escapes (``\\`` before a character) are then found from left to right, whichever comes first,
  and the comments are removed. A line that held only a comment is a blank line.
* Blocks are paragraphs: lines with no blank line between them. Blocks are tried in the order blank
  line, section line (starts with ``=``), note (starts with ``>``), step. A line that starts with
  ``=`` is always a block of its own, and so is the deprecated ``>> key: value`` metadata line.
  An escaped new line is a hard break: it does not end the line.
* In steps, ``@`` (ingredient), ``#`` (cookware) and ``~`` (timer) start a component only when the
  text after them fits a rule, and the longest fit is taken. A ``?`` straight after ``@`` or ``#``
  marks it optional, and a ``=`` that opens an amount locks the quantity against scaling.
* A quantity is a range, else a number, else text. Numbers are exact (``fractions.Fraction``).
* Notes keep CommonMark emphasis, strong emphasis and inline links; everything else is plain text.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from fractions import Fraction

_NEWLINES = re.compile("\r\n|[\n\x0b\x0c\r\x85\u2028\u2029]")
_MAX_YAML_DEPTH = 32


class CooklangError(ValueError):
    pass


# --- characters ----------------------------------------------------------------------------------

def is_space(ch: str) -> bool:
    """White space as the grammar defines it: Unicode Zs and the tab."""
    return ch == "\t" or unicodedata.category(ch) == "Zs"


def _is_punct(ch: str) -> bool:
    return unicodedata.category(ch).startswith("P")


def _md_space(ch: str) -> bool:
    return ch in "\t\n\x0c\r" or unicodedata.category(ch) == "Zs"


def _md_punct(ch: str) -> bool:
    return unicodedata.category(ch)[0] in "PS"


# A source after comment removal is a list of (character, escaped). An escaped new line is a hard
# break; an unescaped one ends a line.
Chars = list


def _strip_comments(body: str) -> Chars:
    out = []
    i, n = 0, len(body)
    unclosed = n  # from here on no "-]" follows, so "[-" opens nothing
    while i < n:
        ch = body[i]
        if ch == "\\" and i + 1 < n:
            out.append((body[i + 1], True))
            i += 2
        elif ch == "-" and body.startswith("--", i):
            end = body.find("\n", i)
            i = n if end < 0 else end
        elif ch == "[" and body.startswith("[-", i):
            end = body.find("-]", i + 2) if i < unclosed else -1
            if end < 0:
                unclosed = min(unclosed, i)
                out.append((ch, False))
                i += 1
            else:
                i = end + 2
        else:
            out.append((ch, False))
            i += 1
    return out


def _text(chars) -> str:
    """Plain text of a run of characters: a line break inside a paragraph reads as a space, a hard
    break as a new line, and escaped characters as themselves."""
    return "".join(("\n" if esc else " ") if ch == "\n" else ch for ch, esc in chars)


def _strip(s: str) -> str:
    start, end = 0, len(s)
    while start < end and (is_space(s[start]) or s[start] == "\n"):
        start += 1
    while end > start and (is_space(s[end - 1]) or s[end - 1] == "\n"):
        end -= 1
    return s[start:end]


# --- quantities ----------------------------------------------------------------------------------

_INT = r"(?:0|[1-9][0-9]*)"
_NUMBER = rf"(?:{_INT}?\.[0-9]+|{_INT} +{_INT} */ *{_INT}|{_INT} */ *{_INT}|{_INT})"
_NUMBER_RE = re.compile(_NUMBER)
_RANGE_RE = re.compile(rf"({_NUMBER}) *[-–—] *({_NUMBER})")


def _number(s: str) -> Fraction | None:
    if not _NUMBER_RE.fullmatch(s):
        return None
    if "/" in s:
        head, _, den = s.rpartition("/")
        head = head.strip()
        whole = Fraction(0)
        if " " in head:
            w, _, head = head.partition(" ")
            whole = Fraction(int(w))
        if int(den) == 0:
            return None
        return whole + Fraction(int(head), int(den.strip()))
    return Fraction(s)


def parse_quantity(text: str):
    """A Fraction, a (start, end) pair of Fractions, or the text itself."""
    s = "".join(" " if is_space(c) else c for c in text).strip(" ")
    m = _RANGE_RE.fullmatch(s)
    if m:
        start, end = _number(m.group(1)), _number(m.group(2))
        if start is not None and end is not None:
            return (start, end)
    value = _number(s)
    return value if value is not None else text


@dataclass
class Quantity:
    value: object  # Fraction, (Fraction, Fraction) or str
    unit: str | None = None  # None when no "%" was written
    fixed: bool = False

    @property
    def numeric(self) -> bool:
        return not isinstance(self.value, str)

    def scaled(self, factor: Fraction) -> "Quantity":
        if self.fixed or factor == 1 or isinstance(self.value, str):
            return self
        if isinstance(self.value, tuple):
            return Quantity((self.value[0] * factor, self.value[1] * factor), self.unit, self.fixed)
        return Quantity(self.value * factor, self.unit, self.fixed)


@dataclass
class Ingredient:
    name: str
    quantity: Quantity | None
    optional: bool = False
    note: str | None = None

    @property
    def reference(self) -> str | None:
        """The path of the referenced recipe, for a name that starts with ./ or ../"""
        if self.name.startswith("./") or self.name.startswith("../"):
            return self.name
        return None


@dataclass
class Cookware:
    name: str
    quantity: Quantity | None
    optional: bool = False


@dataclass
class Timer:
    name: str
    quantity: Quantity | None


@dataclass
class Step:
    items: list  # ("text", str) | ("ingredient" | "cookware" | "timer", index)


@dataclass
class Note:
    runs: list  # dicts: value, and strong / emphasis / link when they apply

    @property
    def text(self) -> str:
        return "".join(r["value"] for r in self.runs)


@dataclass
class Section:
    name: str | None
    content: list = field(default_factory=list)  # Step | Note


@dataclass
class Recipe:
    metadata: dict
    sections: list
    ingredients: list
    cookware: list
    timers: list
    warnings: list


# --- front matter --------------------------------------------------------------------------------

def _is_fence(line: str) -> bool:
    return line.startswith("---") and all(is_space(c) for c in line[3:])


_YAML_INT = re.compile(r"[-+]?[0-9]+")
_YAML_FLOAT = re.compile(r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?")


def _yaml_plain(s: str):
    if s in ("", "~", "null", "Null", "NULL"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if _YAML_INT.fullmatch(s):
        return int(s)
    if _YAML_FLOAT.fullmatch(s):
        return float(s)
    return s


def _yaml_strip_comment(s: str) -> str:
    for i, ch in enumerate(s):
        if ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
    return s.rstrip()


def _yaml_quoted(s: str, i: int):
    """(string, end) for the quoted scalar starting at s[i], or None if it doesn't close."""
    quote = s[i]
    out = []
    j = i + 1
    while j < len(s):
        ch = s[j]
        if quote == "'" and ch == "'":
            if s.startswith("''", j):
                out.append("'")
                j += 2
                continue
            return "".join(out), j + 1
        if quote == '"' and ch == "\\" and j + 1 < len(s):
            nxt = s[j + 1]
            simple = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "\\": "\\", "/": "/", " ": " "}
            if nxt in simple:
                out.append(simple[nxt])
                j += 2
                continue
            width = {"x": 2, "u": 4, "U": 8}.get(nxt)
            if width and re.fullmatch(r"[0-9a-fA-F]+", s[j + 2:j + 2 + width] or "-"):
                try:
                    out.append(chr(int(s[j + 2:j + 2 + width], 16)))
                except ValueError:
                    out.append(s[j:j + 2 + width])
                j += 2 + width
                continue
            out.append(nxt)
            j += 2
            continue
        if quote == '"' and ch == '"':
            return "".join(out), j + 1
        out.append(ch)
        j += 1
    return None


def _yaml_flow(s: str, i: int, depth: int):
    """(value, end) for a flow collection, quoted or plain scalar inside one, starting at s[i]."""
    if depth > _MAX_YAML_DEPTH:
        raise CooklangError("front matter is nested too deeply")
    while i < len(s) and s[i] in " \t":
        i += 1
    if i >= len(s):
        raise CooklangError("unexpected end of a flow collection")
    if s[i] in "[{":
        close = "]" if s[i] == "[" else "}"
        items = [] if s[i] == "[" else {}
        i += 1
        while True:
            while i < len(s) and s[i] in " \t,":
                i += 1
            if i >= len(s):
                raise CooklangError(f"a flow collection is missing its {close}")
            if s[i] == close:
                return items, i + 1
            value, i = _yaml_flow(s, i, depth + 1)
            while i < len(s) and s[i] in " \t":
                i += 1
            if i < len(s) and s[i] == ":" and (i + 1 >= len(s) or s[i + 1] in " \t,]}"):
                key = value
                value, i = _yaml_flow(s, i + 1, depth + 1) if not (i + 1 < len(s) and s[i + 1] in ",]}") else (None, i + 1)
                if isinstance(items, list):
                    items.append({_key(key): value})
                else:
                    items[_key(key)] = value
            elif isinstance(items, list):
                items.append(value)
            else:
                items[_key(value)] = None
    if s[i] in "'\"":
        quoted = _yaml_quoted(s, i)
        if quoted is None:
            raise CooklangError("a quoted value is not closed")
        return quoted
    j = i
    while j < len(s) and s[j] not in ",]}" and not (s[j] == ":" and (j + 1 >= len(s) or s[j + 1] in " \t,]}")):
        j += 1
    return _yaml_plain(s[i:j].strip()), j


def _key(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


class _Yaml:
    """The block YAML that recipe front matter uses: mappings, sequences, flow collections, quoted,
    plain and block (| and >) scalars. Plain scalars resolve by the YAML 1.2 core schema. A key line
    without ": " is split at its first colon, as Cooklang's canonical tests expect."""

    def __init__(self, lines):
        self.lines = list(lines)
        self.i = 0
        self.warnings = []

    def _blank(self, line: str) -> bool:
        s = line.strip()
        return not s or s.startswith("#")

    def _skip(self):
        while self.i < len(self.lines) and self._blank(self.lines[self.i]):
            self.i += 1

    def document(self):
        self._skip()
        if self.i >= len(self.lines):
            return {}
        value = self.node(_indent(self.lines[self.i]), 0)
        self._skip()
        if self.i < len(self.lines):
            self.warnings.append(f"front matter: could not read from line {self.i + 2}")
        return value

    @staticmethod
    def _is_item(s: str) -> bool:
        return s == "-" or s.startswith("- ") or s.startswith("-\t")

    def node(self, indent: int, depth: int):
        if depth > _MAX_YAML_DEPTH:
            raise CooklangError("front matter is nested too deeply")
        self._skip()
        if self.i >= len(self.lines):
            return None
        s = self.lines[self.i].strip()
        if self._is_item(s):
            return self.sequence(indent, depth)
        if s[0] in "[{":
            text = self._gather(indent)
            value, end = _yaml_flow(text, 0, depth)
            return value
        return self.mapping(indent, depth)

    def _gather(self, indent: int) -> str:
        """A flow collection or plain scalar can go on over more-indented lines."""
        parts = [_yaml_strip_comment(self.lines[self.i].strip())]
        self.i += 1
        while self.i < len(self.lines) and not self._blank(self.lines[self.i]) and _indent(self.lines[self.i]) > indent:
            parts.append(_yaml_strip_comment(self.lines[self.i].strip()))
            self.i += 1
        return " ".join(parts)

    def sequence(self, indent: int, depth: int):
        items = []
        while True:
            self._skip()
            if self.i >= len(self.lines):
                return items
            line = self.lines[self.i]
            s = line.strip()
            if _indent(line) != indent or not self._is_item(s):
                return items
            rest = s[1:].lstrip(" \t")
            if not rest or rest.startswith("#"):
                self.i += 1
                self._skip()
                if self.i < len(self.lines) and _indent(self.lines[self.i]) > indent:
                    items.append(self.node(_indent(self.lines[self.i]), depth + 1))
                else:
                    items.append(None)
                continue
            inner = indent + (len(s) - len(rest))
            if self._is_item(rest) or self._split_key(rest)[0] is not None and rest[0] not in "'\"[{":
                # A mapping or sequence that starts on the item's line: read it as if the "- " were spaces.
                self.lines[self.i] = " " * inner + rest
                items.append(self.node(inner, depth + 1))
                continue
            items.append(self.scalar(rest, indent))
        return items

    @staticmethod
    def _split_key(s: str):
        if s[0] in "'\"":
            quoted = _yaml_quoted(s, 0)
            if quoted is not None:
                key, end = quoted
                rest = s[end:].lstrip(" \t")
                if rest.startswith(":"):
                    return key, rest[1:].strip()
            return None, None
        for i, ch in enumerate(s):
            if ch == ":" and (i + 1 == len(s) or s[i + 1] in " \t"):
                return s[:i].strip(), s[i + 1:].strip()
            if ch == "#" and i and s[i - 1] in " \t":
                break
        if ":" in s:
            key, _, rest = s.partition(":")
            return key.strip(), rest.strip()
        return None, None

    def mapping(self, indent: int, depth: int):
        result = {}
        while True:
            self._skip()
            if self.i >= len(self.lines):
                return result
            line = self.lines[self.i]
            s = line.strip()
            if _indent(line) > indent or (_indent(line) == indent and self._is_item(s)):
                self.warnings.append(f"front matter: line {self.i + 2} doesn't fit here; skipped")
                self.i += 1
                continue
            if _indent(line) < indent:
                return result
            key, rest = self._split_key(s)
            if key is None:
                self.warnings.append(f"front matter: line {self.i + 2} is not \"key: value\"")
                self.i += 1
                continue
            if key in result:
                self.warnings.append(f"front matter: {key!r} is given more than once; the last one counts")
            rest = _yaml_strip_comment(rest) if rest and rest[0] not in "'\"" else rest
            if not rest:
                self.i += 1
                self._skip()
                value = None
                if self.i < len(self.lines):
                    nxt = self.lines[self.i]
                    if _indent(nxt) > indent or (_indent(nxt) == indent and self._is_item(nxt.strip())):
                        value = self.node(_indent(nxt), depth + 1)
                result[key] = value
            else:
                result[key] = self.scalar(rest, indent)
        return result

    def scalar(self, rest: str, indent: int):
        """A value that starts on the current line, after "key:" or "- "."""
        if re.fullmatch(r"[|>][-+0-9]*(\s+#.*)?", rest):
            return self.block_scalar(rest, indent)
        if rest[0] in "[{":
            self.lines[self.i] = " " * indent + rest
            text = self._gather(indent)
            return _yaml_flow(text, 0, 0)[0]
        if rest[0] in "'\"":
            text = rest
            self.i += 1
            while _yaml_quoted(text, 0) is None and self.i < len(self.lines):
                text += " " + self.lines[self.i].strip()
                self.i += 1
            quoted = _yaml_quoted(text, 0)
            if quoted is None:
                raise CooklangError("front matter: a quoted value is not closed")
            return quoted[0]
        self.lines[self.i] = " " * indent + rest
        return _yaml_plain(self._gather(indent))

    def block_scalar(self, header: str, indent: int):
        style = header[0]
        chomp = "-" if "-" in header else "+" if "+" in header else ""
        self.i += 1
        body = []
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if line.strip() and _indent(line) <= indent:
                break
            body.append(line)
            self.i += 1
        while body and not body[-1].strip() and chomp != "+":
            body.pop()
        if not body:
            return ""
        width = min(_indent(line) for line in body if line.strip())
        lines = [line[width:] if line.strip() else "" for line in body]
        if style == "|":
            text = "\n".join(lines)
        else:
            text = ""
            for k, line in enumerate(lines):
                if k == 0:
                    text = line
                elif not line or not lines[k - 1] or line[0] in " \t":
                    text += "\n" + line
                else:
                    text += " " + line
        return text if chomp == "-" else text + "\n"


def parse_front_matter(lines) -> tuple[dict, list]:
    reader = _Yaml(lines)
    try:
        value = reader.document()
    except CooklangError as exc:
        return {}, [str(exc)]
    if not isinstance(value, dict):
        return {}, reader.warnings + ["front matter is not a mapping of keys to values"]
    return value, reader.warnings


# --- steps ---------------------------------------------------------------------------------------

def _next_index(chars, test):
    """nxt[i] = the first index at or after i whose (character, escaped) passes test, else len(chars)."""
    n = len(chars)
    nxt = [n] * (n + 1)
    for i in range(n - 1, -1, -1):
        nxt[i] = i if test(chars[i]) else nxt[i + 1]
    return nxt


class _Parser:
    def __init__(self):
        self.ingredients = []
        self.cookware = []
        self.timers = []
        self._chars = None

    def _index(self, chars):
        # Where the next unescaped "}", ")", "{", "%" and sigil are, so that no rule scans ahead
        # more than once: a step full of unclosed braces stays linear.
        if chars is not self._chars:
            self._chars = chars
            self._close = _next_index(chars, lambda c: c == ("}", False))
            self._paren = _next_index(chars, lambda c: c == (")", False))
            self._open = _next_index(chars, lambda c: c == ("{", False))
            self._pct = _next_index(chars, lambda c: c == ("%", False))
            self._sigil = _next_index(chars, lambda c: not c[1] and c[0] in "@#~")

    def amount(self, chars, k):
        """(quantity or None, end) for braces at chars[k], or None if they don't hold an amount."""
        self._index(chars)
        n = len(chars)
        close = self._close[k + 1]
        if close >= n:
            return None
        p = k + 1
        while p < close and (is_space(chars[p][0]) or chars[p][0] == "\n") \
                and not (chars[p][1] and chars[p][0] != "\n"):
            p += 1
        if p == close:
            return None, close + 1
        j = k + 1
        while j < close and not chars[j][1] and is_space(chars[j][0]):
            j += 1
        fixed = False
        if j < close and chars[j] == ("=", False):
            fixed = True
            j += 1
        pct = min(self._pct[j], close)
        qty_chars = chars[j:pct]
        qty_text = _strip(_text(qty_chars))
        if not qty_text:
            return None
        if any(e for _, e in qty_chars):
            value = qty_text
        else:
            value = parse_quantity(qty_text)
            if isinstance(value, str):
                value = qty_text
        unit = _strip(_text(chars[pct + 1:close])) if pct < close else None
        return Quantity(value, unit, fixed), close + 1

    def multiword(self, chars, j):
        self._index(chars)
        n = len(chars)
        if j >= n:
            return None
        c, e = chars[j]
        if c == "\n" or (not e and (is_space(c) or c in "{@#~")):
            return None
        k = self._open[j]
        if k >= n or self._sigil[j] < k:
            return None
        amount = self.amount(chars, k)
        if amount is None:
            return None
        return _strip(_text(chars[j:k])), amount[0], amount[1]

    def component(self, chars, i):
        self._index(chars)
        n = len(chars)
        sigil = chars[i][0]
        j = i + 1
        optional = False
        if sigil in "@#" and j < n and chars[j] == ("?", False):
            optional = True
            j += 1
        if sigil == "~" and j < n and chars[j] == ("{", False):
            amount = self.amount(chars, j)
            if amount is None or amount[0] is None:
                return None
            self.timers.append(Timer("", amount[0]))
            return ("timer", len(self.timers) - 1), amount[1]
        found = self.multiword(chars, j)
        if found is None:
            k = j
            while k < n and not chars[k][1] and chars[k][0] != "\n" and not is_space(chars[k][0]) \
                    and not _is_punct(chars[k][0]):
                k += 1
            if k == j:
                return None
            name, quantity = _text(chars[j:k]), None
            if k < n and chars[k] == ("{", False):
                amount = self.amount(chars, k)
                if amount is not None:
                    quantity, k = amount
        else:
            name, quantity, k = found
        if sigil == "@":
            note = None
            if k < n and chars[k] == ("(", False):
                close = self._paren[k + 1]
                if close < n:
                    note = _strip(_text(chars[k + 1:close])) or None
                    k = close + 1
            self.ingredients.append(Ingredient(name, quantity, optional, note))
            return ("ingredient", len(self.ingredients) - 1), k
        if sigil == "#":
            self.cookware.append(Cookware(name, quantity, optional))
            return ("cookware", len(self.cookware) - 1), k
        self.timers.append(Timer(name, quantity))
        return ("timer", len(self.timers) - 1), k

    def step(self, chars) -> Step:
        self._index(chars)
        items = []
        text = []
        i = 0
        while i < len(chars):
            ch, esc = chars[i]
            if not esc and ch in "@#~":
                found = self.component(chars, i)
                if found is not None:
                    if text:
                        items.append(("text", "".join(text)))
                        text = []
                    items.append(found[0])
                    i = found[1]
                    continue
            text.append(("\n" if esc else " ") if ch == "\n" else ch)
            i += 1
        if text:
            items.append(("text", "".join(text)))
        # White space at the start and end of a step is not part of it.
        if items and items[0][0] == "text":
            s = items[0][1]
            start = 0
            while start < len(s) and (is_space(s[start]) or s[start] == "\n"):
                start += 1
            items[0] = ("text", s[start:])
        if items and items[-1][0] == "text":
            s = items[-1][1]
            end = len(s)
            while end and (is_space(s[end - 1]) or s[end - 1] == "\n"):
                end -= 1
            items[-1] = ("text", s[:end])
        return Step([item for item in items if item != ("text", "")])


# --- notes ---------------------------------------------------------------------------------------
#
# The inline part of CommonMark that notes keep: emphasis, strong emphasis and links, by the spec's
# delimiter algorithm. Inline nodes and delimiters are doubly linked lists, as in the reference
# implementation, so that nothing is searched or copied more than a bounded number of times.

_MAX_LINK_PARENS = 32  # nested parentheses in a link destination; the spec asks for at least 3


class _Node:
    __slots__ = ("t", "parts", "dest", "first", "last", "prev", "next")

    def __init__(self, t, text=None, dest=None):
        self.t, self.dest = t, dest
        self.parts = [text] if text is not None else None
        self.first = self.last = self.prev = self.next = None


class _Delim:
    __slots__ = ("ch", "count", "orig", "can_open", "can_close", "node", "active", "prev", "next")

    def __init__(self, ch, count, can_open, can_close, node):
        self.ch, self.count, self.orig = ch, count, count
        self.can_open, self.can_close = can_open, can_close
        self.node, self.active = node, True
        self.prev = self.next = None


def _link_tail(chars, i):
    """(destination, end) for an inline link's "(destination "title")" starting at chars[i]."""
    n = len(chars)
    if i >= n or chars[i] != ("(", False):
        return None

    def skip(j):
        while j < n and not chars[j][1] and _md_space(chars[j][0]):
            j += 1
        return j

    j = skip(i + 1)
    dest = []
    if j < n and chars[j] == ("<", False):
        j += 1
        while j < n and chars[j] != (">", False):
            c, e = chars[j]
            if c == "\n" or (c == "<" and not e):
                return None
            dest.append(c)
            j += 1
        if j >= n:
            return None
        j += 1
    else:
        depth = 0
        while j < n:
            c, e = chars[j]
            if c == "\n" and not e:
                break
            if not e:
                if _md_space(c) or ord(c) < 0x20 or ord(c) == 0x7f:
                    break
                if c == "(":
                    depth += 1
                    if depth > _MAX_LINK_PARENS:
                        return None
                elif c == ")":
                    if depth == 0:
                        break
                    depth -= 1
            dest.append(c)
            j += 1
        if depth:
            return None
    k = skip(j)
    if k > j and k < n and not chars[k][1] and chars[k][0] in "\"'(":
        close = {"(": ")"}.get(chars[k][0], chars[k][0])
        k += 1
        while k < n and chars[k] != (close, False):
            if chars[k] == ("(", False) and close == ")":
                return None
            k += 1
        if k >= n:
            return None
        k = skip(k + 1)
    if k < n and chars[k] == (")", False):
        return "".join(dest), k + 1
    return None


def _note_runs(chars) -> list:
    root = _Node("root")
    top = None  # the delimiter stack's top
    brackets = []  # "[" delimiters still able to open a link, innermost last

    def append(node):
        node.prev, node.next = root.last, None
        if root.last is None:
            root.first = node
        else:
            root.last.next = node
        root.last = node

    def unlink(node):
        if node.prev is None:
            root.first = node.next
        else:
            node.prev.next = node.next
        if node.next is None:
            root.last = node.prev
        else:
            node.next.prev = node.prev
        node.prev = node.next = None

    def add(text):
        if root.last is not None and root.last.t == "text":
            root.last.parts.append(text)
        else:
            append(_Node("text", text))

    def push(delim):
        nonlocal top
        delim.prev, delim.next = top, None
        if top is not None:
            top.next = delim
        top = delim

    def remove(delim):
        nonlocal top
        if delim.prev is not None:
            delim.prev.next = delim.next
        if delim.next is not None:
            delim.next.prev = delim.prev
        else:
            top = delim.prev
        delim.prev = delim.next = None

    def process(bottom):
        nonlocal top
        openers_bottom = {}
        if bottom is not None:
            closer = bottom.next
        else:
            closer = top
            while closer is not None and closer.prev is not None:
                closer = closer.prev
        while closer is not None:
            if closer.ch not in "*_" or not closer.can_close:
                closer = closer.next
                continue
            key = (closer.ch, closer.can_open, closer.orig % 3)
            limit = openers_bottom.get(key)
            opener = closer.prev
            while opener is not None and opener is not bottom and opener is not limit:
                if opener.ch == closer.ch and opener.can_open:
                    odd = (opener.can_close or closer.can_open) and (opener.orig + closer.orig) % 3 == 0 \
                        and not (opener.orig % 3 == 0 and closer.orig % 3 == 0)
                    if not odd:
                        break
                opener = opener.prev
            else:
                opener = None
            if opener is None:
                openers_bottom[key] = closer.prev
                following = closer.next
                if not closer.can_open:
                    remove(closer)
                closer = following
                continue
            use = 2 if opener.count >= 2 and closer.count >= 2 else 1
            opener.count -= use
            closer.count -= use
            opener.node.parts = [opener.ch * opener.count]
            closer.node.parts = [closer.ch * closer.count]
            wrap = _Node("strong" if use == 2 else "emph")
            first, last = opener.node.next, closer.node.prev
            if first is not closer.node:
                first.prev = last.next = None
                wrap.first, wrap.last = first, last
            opener.node.next, wrap.prev = wrap, opener.node
            wrap.next, closer.node.prev = closer.node, wrap
            # The delimiters between the two can no longer match anything.
            opener.next, closer.prev = closer, opener
            if opener.count == 0:
                unlink(opener.node)
                remove(opener)
            if closer.count == 0:
                unlink(closer.node)
                following = closer.next
                remove(closer)
                closer = following
        while top is not None and top is not bottom:
            remove(top)

    i, n = 0, len(chars)
    while i < n:
        ch, esc = chars[i]
        if esc:
            add(ch)
            i += 1
            continue
        if ch == "\n":
            add(" ")
            i += 1
            continue
        if ch in "*_":
            j = i
            while j < n and chars[j] == (ch, False):
                j += 1
            before = chars[i - 1][0] if i else "\n"
            after = chars[j][0] if j < n else "\n"
            left = not _md_space(after) and (not _md_punct(after) or _md_space(before) or _md_punct(before))
            right = not _md_space(before) and (not _md_punct(before) or _md_space(after) or _md_punct(after))
            if ch == "*":
                can_open, can_close = left, right
            else:
                can_open = left and (not right or _md_punct(before))
                can_close = right and (not left or _md_punct(after))
            node = _Node("delim", ch * (j - i))
            append(node)
            push(_Delim(ch, j - i, can_open, can_close, node))
            i = j
            continue
        if ch == "[":
            node = _Node("delim", "[")
            append(node)
            opener = _Delim("[", 1, False, False, node)
            push(opener)
            brackets.append(opener)
            i += 1
            continue
        if ch == "]":
            if not brackets:
                add("]")
                i += 1
                continue
            opener = brackets.pop()
            tail = _link_tail(chars, i + 1) if opener.active else None
            if tail is None:
                remove(opener)
                add("]")
                i += 1
                continue
            process(opener)
            link = _Node("link", dest=tail[0])
            first = opener.node.next
            if first is not None:
                first.prev = None
                link.first, link.last = first, root.last
            root.last = opener.node
            opener.node.next = None
            unlink(opener.node)
            append(link)
            remove(opener)
            # No links inside links: every "[" before this one is spent. Those already spent are
            # all below the ones still active, so this stops at the first spent one.
            for other in reversed(brackets):
                if not other.active:
                    break
                other.active = False
            i = tail[1]
            continue
        add(ch)
        i += 1
    process(None)

    runs = []
    stack = [(root.first, False, False, None)]
    while stack:
        node, strong, emphasis, link = stack.pop()
        if node is None:
            continue
        stack.append((node.next, strong, emphasis, link))
        kind = node.t
        if kind in ("text", "delim"):
            value = "".join(node.parts)
            if not value:
                continue
            attrs = (strong, emphasis, link)
            if runs and runs[-1][0] == attrs:
                runs[-1][1].append(value)
            else:
                runs.append((attrs, [value]))
        else:
            stack.append((node.first, strong or kind == "strong", emphasis or kind == "emph",
                          node.dest if kind == "link" else link))
    out = []
    for (strong, emphasis, link), parts in runs:
        run = {"value": "".join(parts)}
        if strong:
            run["strong"] = True
        if emphasis:
            run["emphasis"] = True
        if link is not None:
            run["link"] = link
        out.append(run)
    return out


# --- blocks --------------------------------------------------------------------------------------

def _lines(chars):
    line = []
    for item in chars:
        if item == ("\n", False):
            yield line
            line = []
        else:
            line.append(item)
    yield line


def _blank(line) -> bool:
    return all(not e and is_space(c) for c, e in line)


def _section(line):
    """The section name (None for none) if the line fits the section rule, else False."""
    j = 0
    while j < len(line) and line[j] == ("=", False):
        j += 1
    end = len(line)
    while end > j and not line[end - 1][1] and is_space(line[end - 1][0]):
        end -= 1
    while end > j and line[end - 1] == ("=", False):
        end -= 1
    name = line[j:end]
    if any(c == "=" and not e for c, e in name):
        return False
    return _strip(_text(name)) or None


def _lstrip_marker(line):
    j = 1
    while j < len(line) and not line[j][1] and is_space(line[j][0]):
        j += 1
    return line[j:]


def _trim(line):
    start, end = 0, len(line)
    while start < end and not line[start][1] and is_space(line[start][0]):
        start += 1
    while end > start and not line[end - 1][1] and is_space(line[end - 1][0]):
        end -= 1
    return line[start:end]


def parse(source: str) -> Recipe:
    text = _NEWLINES.sub("\n", source)
    if text.startswith("\ufeff"):
        text = text[1:]
    warnings = []
    metadata = {}
    lines = text.split("\n")
    if lines and _is_fence(lines[0]):
        end = next((k for k in range(1, len(lines)) if _is_fence(lines[k])), None)
        if end is not None:
            metadata, problems = parse_front_matter(lines[1:end])
            warnings.extend(problems)
            text = "\n".join(lines[end + 1:])
    front_matter_keys = set(metadata)

    parser = _Parser()
    sections = [Section(None)]
    paragraph = None  # ("step" | "note", [lines])

    def finish():
        nonlocal paragraph
        if paragraph is None:
            return
        kind, plines = paragraph
        paragraph = None
        chars = []
        for k, pl in enumerate(plines):
            if k:
                chars.append(("\n", False))
            chars.extend(pl)
        if kind == "note":
            runs = _note_runs(chars)
            if runs:
                sections[-1].content.append(Note(runs))
        else:
            step = parser.step(chars)
            if step.items:
                sections[-1].content.append(step)

    for line in _lines(_strip_comments(text)):
        if _blank(line):
            finish()
            continue
        first = line[0]
        if first == ("=", False):
            finish()
            name = _section(line)
            if name is False:
                step = parser.step(line)
                if step.items:
                    sections[-1].content.append(step)
            elif sections[-1].name is None and not sections[-1].content and len(sections) == 1:
                sections[-1].name = name
            else:
                sections.append(Section(name))
            continue
        if first == (">", False) and len(line) > 1 and line[1] == (">", False):
            finish()
            body = _text(line[2:])
            key, sep, value = body.partition(":")
            if sep and _strip(key):
                key = _strip(key)
                if key not in front_matter_keys:
                    metadata[key] = _strip(value)
            else:
                # Not "key: value": the line stays in the recipe, as a one-line step.
                step = parser.step(line)
                if step.items:
                    sections[-1].content.append(step)
            continue
        if paragraph is None:
            if first == (">", False):
                paragraph = ("note", [_trim(_lstrip_marker(line))])
            else:
                paragraph = ("step", [line])
            continue
        kind, plines = paragraph
        if kind == "note":
            plines.append(_trim(_lstrip_marker(line) if first == (">", False) else line))
        else:
            plines.append(line)
    finish()
    if len(sections) > 1 and sections[0].name is None and not sections[0].content:
        sections.pop(0)
    return Recipe(metadata, sections, parser.ingredients, parser.cookware, parser.timers, warnings)
