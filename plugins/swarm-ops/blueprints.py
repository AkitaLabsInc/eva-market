"""Blueprints: YAML parsing (PyYAML when installed, a built-in subset parser otherwise),
validation of roles/tasks/DAG, ``{{var}}`` substitution, discovery and the blueprint factory.

A blueprint is a plain mapping:

    id / title / description / vars / budget{max_llm_calls,max_minutes,max_attempts}
    roles: [{name, kind, model_hint?, toolsets?}]
    tasks: [{id, title, description, role, depends_on, acceptance, priority, max_attempts?}]

The bundled blueprints live in ``blueprints/`` beside this file; user blueprints live in
``<services.data_dir>/blueprints/*.yaml``. Built-in ids are reserved.
"""

from __future__ import annotations

import copy
import json
import os
import re
import textwrap
from pathlib import Path
from typing import Any

from .util import SwarmError, slugify

ROLE_KINDS = ("planner", "researcher", "worker", "verifier", "critic", "scribe")
PRIORITIES = ("high", "medium", "low")
PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
DEFAULT_MAX_LLM_CALLS = 20
DEFAULT_MAX_ATTEMPTS = 3
BUILTIN_DIR = Path(__file__).resolve().parent / "blueprints"
_ROLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_TASK_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_VAR_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_VAR_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


# ── YAML: optional PyYAML, built-in subset parser ────────────────────────────


def _pyyaml():
    try:
        import yaml  # type: ignore

        return yaml
    except Exception:
        return None


def _strip_comment(line: str) -> str:
    out: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            out.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < len(line):
                out.append(line[i + 1])
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < len(line) and line[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
        i += 1
    return "".join(out).rstrip()


def _split_key(text: str) -> tuple[str, str] | None:
    """Split ``key: rest`` at the first top-level colon; None when the line is not a pair."""
    t = text.strip()
    if not t or t[0] in "[{" or t == "-" or t.startswith("- "):
        return None
    quote: str | None = None
    i = 0
    while i < len(t):
        ch = t[i]
        if quote:
            if quote == '"' and ch == "\\":
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < len(t) and t[i + 1] == "'":
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == ":" and (i + 1 == len(t) or t[i + 1] in " \t"):
            key = t[:i].strip()
            if not key:
                return None
            return key, t[i + 1:]
        i += 1
    return None


def _split_inline(text: str) -> list[str]:
    """Split ``a, "b, c", [d, e]`` on top-level commas."""
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    depth = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            buf.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < len(text):
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < len(text) and text[i + 1] == "'":
                    buf.append("'")
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail or parts:
        parts.append(tail)
    return [p for p in parts if p != ""]


class _MiniYaml:
    """The YAML subset blueprints use: block mappings/lists, inline [] {}, quoted scalars,
    block scalars (| and >), comments. Two-space indentation; tabs are refused."""

    def __init__(self, text: str) -> None:
        self.raw = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self.lines: list[tuple[int, str, int]] = []  # (indent, content, 1-based lineno)
        for number, raw in enumerate(self.raw, start=1):
            stripped = raw.strip()
            if not stripped or stripped.startswith("#") or stripped in ("---", "..."):
                continue
            lead = raw[: len(raw) - len(raw.lstrip(" \t"))]
            if "\t" in lead:
                raise SwarmError(f"invalid YAML: tabs are not supported for indentation (line {number})",
                                 "validation_error")
            indent = len(lead)
            content = _strip_comment(raw[indent:]).strip()
            if content:
                self.lines.append((indent, content, number))

    def parse(self) -> Any:
        if not self.lines:
            return None
        value, index = self._block(0, self.lines[0][0])
        if index < len(self.lines):
            _, content, number = self.lines[index]
            raise SwarmError(f"invalid YAML: unexpected content at line {number}: {content[:60]!r}",
                             "validation_error")
        return value

    def _block(self, i: int, indent: int) -> tuple[Any, int]:
        if i >= len(self.lines):
            return None, i
        _, content, _ = self.lines[i]
        if content == "-" or content.startswith("- "):
            return self._list(i, indent)
        if _split_key(content) is not None:
            return self._map(i, indent)
        return self._scalar(content), i + 1

    def _scalar(self, text: str) -> Any:
        t = text.strip()
        if not t:
            return None
        if t[0] == '"':
            try:
                return json.loads(t)
            except ValueError:
                return t.strip('"')
        if t[0] == "'":
            if len(t) >= 2 and t[-1] == "'":
                return t[1:-1].replace("''", "'")
            return t
        if t.startswith("[") and t.endswith("]"):
            inner = t[1:-1].strip()
            return [self._scalar(part) for part in _split_inline(inner)] if inner else []
        if t.startswith("{") and t.endswith("}"):
            inner = t[1:-1].strip()
            result: dict[str, Any] = {}
            for part in _split_inline(inner) if inner else []:
                pair = _split_key(part)
                if pair is None:
                    raise SwarmError(f"invalid YAML: expected 'key: value' inside {{...}}: {part!r}",
                                     "validation_error")
                key, value = pair
                result[self._key(key)] = self._scalar(value)
            return result
        low = t.lower()
        if low in ("null", "~"):
            return None
        if low == "true":
            return True
        if low == "false":
            return False
        if re.fullmatch(r"-?\d+", t):
            return int(t)
        if re.fullmatch(r"-?\d+\.\d+", t):
            return float(t)
        return t

    def _key(self, text: str) -> str:
        t = text.strip()
        if t[:1] in ("'", '"'):
            return str(self._scalar(t))
        return t

    def _block_scalar(self, i: int, parent_indent: int, indicator: str, key_lineno: int) -> tuple[str, int]:
        collected: list[str] = []
        j = key_lineno + 1
        while j < len(self.raw):
            raw = self.raw[j]
            if raw.strip() == "":
                collected.append("")
                j += 1
                continue
            indent = len(raw) - len(raw.lstrip(" "))
            if indent <= parent_indent:
                break
            collected.append(raw.rstrip())
            j += 1
        while collected and not collected[-1].strip():
            collected.pop()
        non_blank = [line for line in collected if line.strip()]
        cut = min((len(line) - len(line.lstrip(" ")) for line in non_blank), default=0)
        body = [line[cut:] if line.strip() else "" for line in collected]
        if indicator.startswith("|"):
            text = "\n".join(body)
        else:  # folded
            out: list[str] = []
            para: list[str] = []
            for line in body:
                if line.strip():
                    para.append(line.strip())
                else:
                    if para:
                        out.append(" ".join(para))
                        para = []
                    out.append("")
            if para:
                out.append(" ".join(para))
            text = "\n".join(out)
        if "-" not in indicator and text:
            text += "\n"
        while i < len(self.lines) and (self.lines[i][2] - 1) < j:
            i += 1
        return text, i

    def _map(self, i: int, indent: int) -> tuple[dict[str, Any], int]:
        result: dict[str, Any] = {}
        while i < len(self.lines):
            ind, content, lineno = self.lines[i]
            if ind < indent:
                break
            if ind > indent:
                raise SwarmError(f"invalid YAML: unexpected indentation at line {lineno}", "validation_error")
            if content == "-" or content.startswith("- "):
                break
            pair = _split_key(content)
            if pair is None:
                raise SwarmError(f"invalid YAML: expected 'key: value' at line {lineno}: {content[:60]!r}",
                                 "validation_error")
            key = self._key(pair[0])
            rest = pair[1].strip()
            i += 1
            value, i = self._value_after_key(i, indent, rest, lineno - 1)
            result[key] = value
        return result, i

    def _value_after_key(self, i: int, indent: int, rest: str, key_lineno: int) -> tuple[Any, int]:
        if rest == "":
            if i < len(self.lines) and self.lines[i][0] > indent:
                return self._block(i, self.lines[i][0])
            if i < len(self.lines) and self.lines[i][0] == indent and (
                self.lines[i][1] == "-" or self.lines[i][1].startswith("- ")
            ):
                return self._list(i, indent)
            return None, i
        if rest[0] in "|>":
            return self._block_scalar(i, indent, rest.split(" ")[0], key_lineno)
        return self._scalar(rest), i

    def _list(self, i: int, indent: int) -> tuple[list[Any], int]:
        items: list[Any] = []
        while i < len(self.lines):
            ind, content, lineno = self.lines[i]
            if ind < indent:
                break
            if ind > indent:
                raise SwarmError(f"invalid YAML: unexpected indentation at line {lineno}", "validation_error")
            if not (content == "-" or content.startswith("- ")):
                break
            rest = content[2:].strip() if content.startswith("- ") else ""
            i += 1
            if rest == "":
                if i < len(self.lines) and self.lines[i][0] > indent:
                    value, i = self._block(i, self.lines[i][0])
                else:
                    value = None
                items.append(value)
                continue
            pair = _split_key(rest)
            if pair is None or rest.startswith(("[", "{", '"', "'")):
                items.append(self._scalar(rest))
                continue
            item_indent = indent + 2
            first_key = self._key(pair[0])
            item: dict[str, Any] = {}
            i = self._fill_pair(item, first_key, pair[1].strip(), i, item_indent, lineno - 1)
            while i < len(self.lines):
                ind2, content2, lineno2 = self.lines[i]
                if ind2 < item_indent:
                    break
                if ind2 > item_indent:
                    raise SwarmError(f"invalid YAML: unexpected indentation at line {lineno2}", "validation_error")
                if content2 == "-" or content2.startswith("- "):
                    break
                pair2 = _split_key(content2)
                if pair2 is None:
                    raise SwarmError(f"invalid YAML: expected 'key: value' at line {lineno2}", "validation_error")
                key2 = self._key(pair2[0])
                i += 1
                i = self._fill_pair(item, key2, pair2[1].strip(), i, item_indent, lineno2 - 1)
            items.append(item)
        return items, i

    def _fill_pair(self, item: dict[str, Any], key: str, rest: str, i: int,
                   item_indent: int, key_lineno: int) -> int:
        if rest == "":
            if i < len(self.lines) and self.lines[i][0] > item_indent:
                value, i = self._block(i, self.lines[i][0])
            elif i < len(self.lines) and self.lines[i][0] == item_indent and (
                self.lines[i][1] == "-" or self.lines[i][1].startswith("- ")
            ):
                value, i = self._list(i, item_indent)
            else:
                value = None
            item[key] = value
            return i
        if rest[0] in "|>":
            value, i = self._block_scalar(i, item_indent, rest.split(" ")[0], key_lineno)
            item[key] = value
            return i
        item[key] = self._scalar(rest)
        return i


def parse_yaml(text: str) -> Any:
    """Parse YAML: PyYAML when it is installed, else the built-in blueprint subset parser."""
    yaml = _pyyaml()
    if yaml is not None:
        try:
            return yaml.safe_load(text)
        except Exception as exc:
            raise SwarmError(f"invalid YAML: {exc}", "validation_error") from exc
    try:
        return _MiniYaml(text).parse()
    except SwarmError:
        raise
    except Exception as exc:  # defensive: any parser slip is a validation error, not a crash
        raise SwarmError(f"invalid YAML: {exc}", "validation_error") from exc


def _scalar_yaml(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def _emit_str(prefix: str, text: str, parent_indent: int, lines: list[str]) -> None:
    pad = " " * (parent_indent + 2)
    if "\n" in text:
        lines.append(f"{prefix} |-")
        for line in text.split("\n"):
            lines.append(f"{pad}{line}" if line.strip() else "")
        return
    if len(text) > 90:
        lines.append(f"{prefix} >-")
        for line in textwrap.wrap(text, width=86, break_long_words=False, break_on_hyphens=False):
            lines.append(f"{pad}{line}")
        return
    lines.append(f"{prefix} {_scalar_yaml(text)}")


def _emit(value: Any, indent: int, lines: list[str]) -> None:
    pad = " " * indent
    if isinstance(value, dict):
        for key, item in value.items():
            name = str(key)
            if isinstance(item, dict):
                if item:
                    lines.append(f"{pad}{name}:")
                    _emit(item, indent + 2, lines)
                else:
                    lines.append(f"{pad}{name}: {{}}")
            elif isinstance(item, list):
                if item:
                    lines.append(f"{pad}{name}:")
                    _emit(item, indent + 2, lines)
                else:
                    lines.append(f"{pad}{name}: []")
            elif isinstance(item, str):
                _emit_str(f"{pad}{name}:", item, indent, lines)
            else:
                lines.append(f"{pad}{name}: {_scalar_yaml(item)}")
        return
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict) and item:
                first = True
                for key, sub in item.items():
                    name = str(key)
                    lead = f"{pad}- " if first else f"{pad}  "
                    first = False
                    if isinstance(sub, dict):
                        if sub:
                            lines.append(f"{lead}{name}:")
                            _emit(sub, indent + 4, lines)
                        else:
                            lines.append(f"{lead}{name}: {{}}")
                    elif isinstance(sub, list):
                        if sub:
                            lines.append(f"{lead}{name}:")
                            _emit(sub, indent + 4, lines)
                        else:
                            lines.append(f"{lead}{name}: []")
                    elif isinstance(sub, str):
                        _emit_str(f"{lead}{name}:", sub, indent + 2, lines)
                    else:
                        lines.append(f"{lead}{name}: {_scalar_yaml(sub)}")
            elif isinstance(item, list):
                lines.append(f"{pad}-")
                _emit(item, indent + 2, lines)
            elif isinstance(item, str):
                _emit_str(f"{pad}-", item, indent, lines)
            else:
                lines.append(f"{pad}- {_scalar_yaml(item)}")


def dump_yaml(value: Any) -> str:
    """Serialise a blueprint mapping in the readable YAML subset the parser understands."""
    lines: list[str] = []
    _emit(value, 0, lines)
    return "\n".join(lines) + "\n"


# ── validation and normalisation ─────────────────────────────────────────────


def _as_int(value: Any, field: str, errors: list[str], *, default: int | None,
            minimum: int | None = None, maximum: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        errors.append(f"{field} must be an integer, got a boolean")
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        errors.append(f"{field} must be an integer, got {value!r}")
        return default
    if minimum is not None and number < minimum:
        errors.append(f"{field} must be at least {minimum}")
        return default
    if maximum is not None and number > maximum:
        errors.append(f"{field} must be at most {maximum}")
        return default
    return number


def _str_list(value: Any, field: str, errors: list[str]) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, (list, tuple)):
        result: list[str] = []
        for item in value:
            text = "" if item is None else str(item).strip()
            if text:
                result.append(text)
        return result
    errors.append(f"{field} must be a list of strings")
    return []


def normalize_blueprint(raw: Any, *, default_id: str | None = None, source: str = "inline") -> dict[str, Any]:
    """Validate a raw mapping and return the canonical blueprint shape."""
    if not isinstance(raw, dict):
        raise SwarmError("blueprint must be a mapping with roles and tasks", "validation_error")
    errors: list[str] = []

    raw_id = raw.get("id")
    if raw_id is not None and str(raw_id).strip():
        bid = slugify(str(raw_id))
    else:
        bid = slugify(default_id or "")
    if not bid:
        errors.append("blueprint needs an id (or a file name to derive one from)")

    title = str(raw.get("title") or "").strip() or bid.replace("-", " ").title()
    description = str(raw.get("description") or "").strip()

    raw_vars = raw.get("vars")
    vars_map: dict[str, str] = {}
    if raw_vars is not None:
        if not isinstance(raw_vars, dict):
            errors.append("vars must be a mapping of name: default")
        else:
            for key, value in raw_vars.items():
                name = str(key).strip()
                if not _VAR_NAME_RE.match(name):
                    errors.append(f"vars key {name!r} must be lower_snake_case")
                    continue
                if isinstance(value, (dict, list)):
                    errors.append(f"vars.{name} must be a scalar")
                    continue
                vars_map[name] = "" if value is None else str(value)

    raw_budget = raw.get("budget") or {}
    if not isinstance(raw_budget, dict):
        errors.append("budget must be a mapping")
        raw_budget = {}
    for key in raw_budget:
        if key not in ("max_llm_calls", "max_minutes", "max_attempts"):
            errors.append(f"budget has unknown key {key!r} (allowed: max_llm_calls, max_minutes, max_attempts)")
    budget = {
        "max_llm_calls": _as_int(raw_budget.get("max_llm_calls"), "budget.max_llm_calls", errors,
                                 default=DEFAULT_MAX_LLM_CALLS, minimum=0, maximum=1000),
        "max_minutes": _as_int(raw_budget.get("max_minutes"), "budget.max_minutes", errors,
                               default=None, minimum=1, maximum=100000),
        "max_attempts": _as_int(raw_budget.get("max_attempts"), "budget.max_attempts", errors,
                                default=DEFAULT_MAX_ATTEMPTS, minimum=1, maximum=20),
    }

    roles: list[dict[str, Any]] = []
    seen_roles: set[str] = set()
    raw_roles = raw.get("roles")
    if not isinstance(raw_roles, list) or not raw_roles:
        errors.append("blueprint needs a non-empty roles list")
        raw_roles = []
    for index, role in enumerate(raw_roles):
        if not isinstance(role, dict):
            errors.append(f"roles[{index}] must be a mapping with name and kind")
            continue
        name = str(role.get("name") or "").strip()
        if not name:
            errors.append(f"roles[{index}] needs a name")
            continue
        if not _ROLE_RE.match(name):
            errors.append(f"role {name!r} must be 1-32 chars of letters, digits, '_' or '-'")
            continue
        if name in seen_roles:
            errors.append(f"duplicate role {name!r}")
            continue
        kind = str(role.get("kind") or "worker").strip().lower()
        if kind not in ROLE_KINDS:
            errors.append(f"role {name!r} has unknown kind {kind!r} (allowed: {', '.join(ROLE_KINDS)})")
            continue
        model_hint = role.get("model_hint")
        entry: dict[str, Any] = {
            "name": name,
            "kind": kind,
            "model_hint": None if model_hint is None else str(model_hint).strip() or None,
            "toolsets": _str_list(role.get("toolsets"), f"role {name!r} toolsets", errors),
        }
        roles.append(entry)
        seen_roles.add(name)

    role_names = [role["name"] for role in roles]
    tasks: list[dict[str, Any]] = []
    seen_tasks: set[str] = set()
    raw_tasks = raw.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        errors.append("blueprint needs a non-empty tasks list")
        raw_tasks = []
    for index, task in enumerate(raw_tasks):
        if not isinstance(task, dict):
            errors.append(f"tasks[{index}] must be a mapping")
            continue
        tid = str(task.get("id") or "").strip()
        if not tid:
            errors.append(f"tasks[{index}] needs an id")
            continue
        if not _TASK_RE.match(tid):
            errors.append(f"task id {tid!r} must be lower_snake_case (1-48 chars: a-z, 0-9, '_', '-')")
            continue
        if tid in seen_tasks:
            errors.append(f"duplicate task id {tid!r}")
            continue
        seen_tasks.add(tid)
        role_name = str(task.get("role") or "").strip()
        if not role_name:
            errors.append(f"task {tid!r} needs a role")
        elif role_name not in seen_roles:
            errors.append(f"task {tid!r} uses unknown role {role_name!r} (roles: {', '.join(role_names) or 'none'})")
        priority = str(task.get("priority") or "medium").strip().lower()
        if priority not in PRIORITIES:
            errors.append(f"task {tid!r} has unknown priority {priority!r} (allowed: {', '.join(PRIORITIES)})")
            priority = "medium"
        acceptance = _str_list(task.get("acceptance", task.get("acceptance_criteria")),
                               f"task {tid!r} acceptance", errors)
        tasks.append({
            "id": tid,
            "title": str(task.get("title") or tid.replace("-", " ").title()).strip(),
            "description": str(task.get("description") or "").strip(),
            "role": role_name,
            "depends_on": list(dict.fromkeys(_str_list(task.get("depends_on"), f"task {tid!r} depends_on", errors))),
            "acceptance": acceptance,
            "priority": priority,
            "max_attempts": _as_int(task.get("max_attempts"), f"task {tid!r} max_attempts", errors,
                                    default=None, minimum=1, maximum=20),
        })

    if errors:
        raise SwarmError("invalid blueprint: " + "; ".join(errors[:6]), "validation_error")

    blueprint = {
        "id": bid,
        "title": title,
        "description": description,
        "vars": vars_map,
        "budget": budget,
        "roles": roles,
        "tasks": tasks,
        "source": source,
    }
    blueprint["topo"] = validate_dag(blueprint["tasks"])
    return blueprint


def validate_dag(tasks: list[dict[str, Any]]) -> list[str]:
    """Check dependencies and return a dependency-first topological order.

    Raises ``validation_error`` for an unknown dependency and ``cycle`` for a loop, naming
    the loop (``a -> b -> a``).
    """
    deps: dict[str, list[str]] = {}
    for task in tasks:
        deps[task["id"]] = list(dict.fromkeys(task.get("depends_on") or []))
    for tid, items in deps.items():
        for dep in items:
            if dep not in deps:
                raise SwarmError(f"task {tid!r} depends on unknown task {dep!r}", "validation_error",
                                 task=tid, dep=dep)
    colours: dict[str, int] = {}
    stack: list[str] = []
    order: list[str] = []

    def visit(node: str) -> None:
        state = colours.get(node)
        if state == 1:
            start = stack.index(node)
            path = stack[start:] + [node]
            raise SwarmError("dependency cycle: " + " -> ".join(path), "cycle", cycle=" -> ".join(path))
        if state == 2:
            return
        colours[node] = 1
        stack.append(node)
        for dep in deps[node]:
            visit(dep)
        stack.pop()
        colours[node] = 2
        order.append(node)

    for task in tasks:
        visit(task["id"])
    return order


def topo_levels(tasks: list[dict[str, Any]]) -> dict[str, int]:
    """Longest-path depth from a root task; used by the dashboard's SVG DAG strip."""
    order = validate_dag(tasks)
    by_id = {task["id"]: task for task in tasks}
    levels: dict[str, int] = {}
    for tid in order:
        deps = by_id[tid].get("depends_on") or []
        levels[tid] = 0 if not deps else 1 + max(levels[dep] for dep in deps)
    return levels


# ── variables ────────────────────────────────────────────────────────────────


def apply_vars(blueprint: dict[str, Any], values: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, str]]:
    """Substitute ``{{var}}`` in the blueprint's text; raise when a placeholder has no value."""
    merged = {key: str(value) for key, value in (blueprint.get("vars") or {}).items()}
    for key, value in (values or {}).items():
        name = str(key).strip()
        if name:
            merged[name] = "" if value is None else str(value)
    missing: list[str] = []

    def sub(text: str) -> str:
        def repl(match: re.Match[str]) -> str:
            name = match.group(1)
            if name in merged:
                return merged[name]
            missing.append(name)
            return match.group(0)

        return _VAR_RE.sub(repl, text)

    out = copy.deepcopy(blueprint)
    out["title"] = sub(out["title"])
    out["description"] = sub(out["description"])
    for role in out["roles"]:
        if role.get("model_hint"):
            role["model_hint"] = sub(role["model_hint"])
    for task in out["tasks"]:
        task["title"] = sub(task["title"])
        task["description"] = sub(task["description"])
        task["acceptance"] = [sub(item) for item in task["acceptance"]]
    if missing:
        names = sorted(set(missing))
        raise SwarmError(
            f"blueprint {out['id']!r} needs values for: {', '.join(names)} (pass vars with those keys)",
            "validation_error", missing=", ".join(names),
        )
    out["resolved_vars"] = merged
    return out, merged


# ── discovery ────────────────────────────────────────────────────────────────


def _yaml_files(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in (".yaml", ".yml"))


def _read_blueprint(path: Path, *, source: str) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SwarmError(f"cannot read blueprint file {path}: {exc}", "validation_error") from exc
    if path.suffix.lower() == ".json":
        try:
            raw = json.loads(text)
        except ValueError as exc:
            raise SwarmError(f"invalid JSON blueprint {path.name}: {exc}", "validation_error") from exc
    else:
        raw = parse_yaml(text)
    blueprint = normalize_blueprint(raw, default_id=path.stem, source=source)
    blueprint["path"] = str(path)
    return blueprint


def builtin_ids() -> list[str]:
    ids: list[str] = []
    for path in _yaml_files(BUILTIN_DIR):
        try:
            raw = parse_yaml(path.read_text(encoding="utf-8"))
            raw_id = raw.get("id") if isinstance(raw, dict) else None
            ids.append(slugify(str(raw_id)) if raw_id else slugify(path.stem))
        except Exception:
            ids.append(slugify(path.stem))
    return sorted(set(ids))


def _summary(blueprint: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": blueprint["id"],
        "title": blueprint["title"],
        "description": blueprint["description"],
        "roles": [{"name": r["name"], "kind": r["kind"], "model_hint": r["model_hint"],
                   "toolsets": r["toolsets"]} for r in blueprint["roles"]],
        "task_count": len(blueprint["tasks"]),
        "priority_order": blueprint["topo"],
        "budget": blueprint["budget"],
        "vars": sorted(blueprint["vars"]),
        "source": blueprint.get("source", "builtin"),
        "path": blueprint.get("path"),
    }


def _scan(data_dir: str | Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, str]]]:
    builtins: dict[str, dict[str, Any]] = {}
    users: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, str]] = []
    for path in _yaml_files(BUILTIN_DIR):
        try:
            bp = _read_blueprint(path, source="builtin")
        except SwarmError as exc:
            errors.append({"file": path.name, "error": str(exc)})
            continue
        builtins[bp["id"]] = bp
    for path in _yaml_files(Path(data_dir) / "blueprints"):
        try:
            bp = _read_blueprint(path, source="user")
        except SwarmError as exc:
            errors.append({"file": str(path), "error": str(exc)})
            continue
        if bp["id"] in builtins:
            errors.append({"file": str(path),
                           "error": f"blueprint id {bp['id']!r} is reserved by a built-in blueprint"})
            continue
        users[bp["id"]] = bp
    return builtins, users, errors


def list_blueprints(data_dir: str | Path) -> dict[str, Any]:
    """Built-in and user blueprints, with per-file errors instead of a hard failure."""
    builtins, users, errors = _scan(data_dir)
    entries = [_summary(builtins[bid]) for bid in sorted(builtins)]
    entries += [_summary(users[bid]) for bid in sorted(users)]
    return {"count": len(entries), "blueprints": entries, "errors": errors}


def get_blueprint(data_dir: str | Path, blueprint_id: str) -> dict[str, Any]:
    """One blueprint by id (built-in first, then user); ``not_found`` names the alternatives."""
    wanted = str(blueprint_id or "").strip()
    builtins, users, errors = _scan(data_dir)
    found = builtins.get(wanted) or users.get(wanted)
    if found is not None:
        return found
    for entry in errors:
        stem = Path(entry["file"]).stem
        if stem == wanted:
            raise SwarmError(f"blueprint {wanted!r} is invalid: {entry['error']}", "validation_error",
                             blueprint=wanted)
    available = ", ".join(sorted([*builtins, *users])) or "none"
    raise SwarmError(f"unknown blueprint {wanted!r}; available: {available}", "not_found", blueprint=wanted)


def load_blueprint_ref(data_dir: str | Path, ref: str, *, policy: Any = None) -> dict[str, Any]:
    """Resolve a blueprint by id or by policy-checked file path.

    Returns ``{blueprint, source, path}`` where source is ``builtin``, ``user`` or ``path``.
    """
    wanted = str(ref or "").strip()
    if not wanted:
        raise SwarmError("blueprint is required: a blueprint id or a path to a YAML/JSON file",
                         "validation_error")
    candidate = Path(wanted).expanduser()
    looks_like_path = (
        "/" in wanted or "\\" in wanted
        or candidate.suffix.lower() in (".yaml", ".yml", ".json")
        or candidate.exists()
    )
    if not looks_like_path:
        found = get_blueprint(data_dir, wanted)
        return {"blueprint": found, "source": found.get("source", "builtin"), "path": found.get("path")}
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    try:
        candidate = candidate.resolve()
    except OSError:
        pass
    if not candidate.is_file():
        raise SwarmError(f"blueprint file not found: {wanted}", "not_found", path=str(candidate))
    if policy is not None:
        denial = policy.check_read(str(candidate))
        if denial:
            raise SwarmError(f"blueprint file refused by Eva's read policy: {denial}", "read_denied",
                             path=str(candidate))
    blueprint = _read_blueprint(candidate, source="path")
    return {"blueprint": blueprint, "source": "path", "path": str(candidate)}


# ── factory: one-line spec -> blueprint file ─────────────────────────────────

_STOP_WORDS = {
    "a", "an", "the", "for", "to", "of", "and", "with", "on", "in", "into", "about", "by",
    "build", "create", "make", "plan", "run", "do", "our", "my", "that", "this", "from",
}


def factory_slug(spec: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", str(spec or "").lower())
    keywords = [word for word in words if word not in _STOP_WORDS][:4] or words[:3]
    return slugify("-".join(keywords), max_len=36) or "swarm-plan"


def deterministic_draft(spec: str, slug: str) -> dict[str, Any]:
    """The deterministic blueprint a one-line spec maps to: 4 roles, 5-6 DAG tasks."""
    text = " ".join(str(spec or "").split())
    one_line = text.rstrip(".") or "the goal"
    low = one_line.lower()
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'/-]*", one_line)[:8]
    title = " ".join(words).capitalize() if words else slug.replace("-", " ").capitalize()
    if len(title) < 6:
        title = slug.replace("-", " ").capitalize()
    tasks: list[dict[str, Any]] = [
        {"id": "plan", "title": "Plan the work", "role": "planner", "depends_on": [],
         "description": f"Break down '{one_line}' into concrete steps: scope, success criteria, unknowns and owners.",
         "acceptance": [], "priority": "high"},
        {"id": "research", "title": "Gather inputs", "role": "researcher", "depends_on": ["plan"],
         "description": f"Collect the sources, facts and constraints that '{one_line}' depends on; cite each one.",
         "acceptance": ["requires-evidence"], "priority": "high"},
        {"id": "build", "title": "Produce the deliverable", "role": "worker", "depends_on": ["research"],
         "description": f"Build the concrete output for '{one_line}' against the plan.",
         "acceptance": ["requires-evidence"], "priority": "high"},
    ]
    tail = "build"
    if any(word in low for word in ("launch", "campaign", "publish", "promo", "release")):
        tasks.append({"id": "assets", "title": "Prepare launch assets", "role": "worker",
                      "depends_on": ["build"],
                      "description": f"Prepare the supporting assets, links and copy for '{one_line}'.",
                      "acceptance": ["requires-evidence"], "priority": "medium"})
        tail = "assets"
    if any(word in low for word in ("review", "audit", "risk", "security", "compliance")):
        tasks.append({"id": "audit", "title": "Audit risks and gaps", "role": "researcher",
                      "depends_on": ["research"],
                      "description": f"Audit '{one_line}' for risks, gaps and constraints; cite what you find.",
                      "acceptance": ["requires-evidence", "min-evidence:2"], "priority": "medium"})
    tasks.append({"id": "verify", "title": "Verify against the brief", "role": "verifier",
                  "depends_on": [tail],
                  "description": f"Check the output against '{one_line}': gaps, errors and acceptance.",
                  "acceptance": [], "priority": "high"})
    tasks.append({"id": "report", "title": "Summarise and hand off", "role": "planner",
                  "depends_on": ["verify"],
                  "description": f"Write up the outcome, evidence and next steps for '{one_line}'.",
                  "acceptance": [], "priority": "medium"})
    return {
        "id": slug,
        "title": title,
        "description": f"Scaffolded from the spec: {one_line}",
        "budget": {"max_llm_calls": 16, "max_minutes": 240, "max_attempts": 3},
        "roles": [
            {"name": "planner", "kind": "planner"},
            {"name": "researcher", "kind": "researcher"},
            {"name": "worker", "kind": "worker"},
            {"name": "verifier", "kind": "verifier"},
        ],
        "tasks": tasks,
    }


def _blueprint_to_yaml(blueprint: dict[str, Any]) -> dict[str, Any]:
    doc: dict[str, Any] = {"id": blueprint["id"], "title": blueprint["title"]}
    if blueprint.get("description"):
        doc["description"] = blueprint["description"]
    if blueprint.get("vars"):
        doc["vars"] = dict(blueprint["vars"])
    doc["budget"] = {k: v for k, v in blueprint["budget"].items() if v is not None}
    doc["roles"] = []
    for role in blueprint["roles"]:
        entry: dict[str, Any] = {"name": role["name"], "kind": role["kind"]}
        if role.get("model_hint"):
            entry["model_hint"] = role["model_hint"]
        if role.get("toolsets"):
            entry["toolsets"] = list(role["toolsets"])
        doc["roles"].append(entry)
    doc["tasks"] = []
    for task in blueprint["tasks"]:
        entry = {
            "id": task["id"],
            "title": task["title"],
            "description": task["description"],
            "role": task["role"],
            "depends_on": list(task["depends_on"]),
            "acceptance": list(task["acceptance"]),
            "priority": task["priority"],
        }
        if task.get("max_attempts"):
            entry["max_attempts"] = task["max_attempts"]
        doc["tasks"].append(entry)
    return doc


def scaffold_blueprint(data_dir: str | Path, spec: str, *, draft: dict[str, Any] | None = None) -> dict[str, Any]:
    """Write ``<data_dir>/blueprints/<slug>.yaml`` from a one-line spec without overwriting.

    ``draft`` is an optional LLM-proposed mapping; when it validates it is used, otherwise
    the deterministic scaffold wins. Built-in ids and existing files are refused.
    """
    spec_text = " ".join(str(spec or "").split())
    if not spec_text:
        raise SwarmError("spec is required: one line describing what the swarm should do", "validation_error")
    if len(spec_text) > 500:
        raise SwarmError("spec is too long (500 characters max); keep it to one line", "validation_error")
    slug = factory_slug(spec_text)
    target = Path(data_dir) / "blueprints" / f"{slug}.yaml"
    if slug in builtin_ids():
        raise SwarmError(
            f"{slug!r} is a built-in blueprint id; describe the goal more specifically",
            "already_exists", blueprint=slug,
        )
    if target.exists():
        raise SwarmError(
            f"blueprint file already exists: {target.name}; edit it or describe a different goal",
            "already_exists", path=str(target),
        )
    source = "deterministic"
    blueprint: dict[str, Any] | None = None
    if draft is not None:
        try:
            candidate = dict(draft)
            candidate["id"] = slug
            blueprint = normalize_blueprint(candidate, default_id=slug, source="factory-llm")
            source = "llm"
        except SwarmError:
            blueprint = None
    if blueprint is None:
        blueprint = normalize_blueprint(deterministic_draft(spec_text, slug), default_id=slug,
                                        source="factory")
    blueprint["id"] = slug
    text = dump_yaml(_blueprint_to_yaml(blueprint))
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".yaml.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)
    preview = text if len(text) <= 1400 else text[:1400].rstrip() + "\n..."
    summary = _summary(blueprint)
    return {
        "id": slug,
        "path": str(target),
        "title": blueprint["title"],
        "source": source,
        "roles": summary["roles"],
        "task_count": summary["task_count"],
        "tasks": [task["id"] for task in blueprint["tasks"]],
        "budget": blueprint["budget"],
        "preview": preview,
    }
