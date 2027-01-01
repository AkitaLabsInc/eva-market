"""Translation of minutes and Markdown text via LibreTranslate or DeepL.

Network access goes only through ``services.http.request``. Provider selection
comes from plugin settings (``translate_provider``, ``libretranslate_url``,
``deepl_api_url``); the DeepL key is read from the declared secret
``EVA_MINUTES_DEEPL_API_KEY`` via ``services.secrets`` and is sent only in the
``Authorization`` header, never in a URL or an error message. Translations are
cached in a small SQLite database under ``services.data_dir``.
"""

from __future__ import annotations

import copy
import hashlib
import re
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import conf
from .doc import render_markdown
from .errors import MinutesError
from .model import load_minutes

__all__ = [
    "DEEPL_KEY_ENV",
    "TranslationCache",
    "Translator",
    "resolve_provider",
    "translate_markdown_text",
    "translate_minutes_object",
    "translate_request",
]

DEEPL_KEY_ENV = "EVA_MINUTES_DEEPL_API_KEY"
DEFAULT_DEEPL_URL = "https://api.deepl.com/v2/translate"
_LANG_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})?$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_HR_RE = re.compile(r"^\s*([-*_]\s*){3,}$")
_PREFIX_RE = re.compile(r"^(\s*(?:#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+))")
_INLINE_RE = re.compile(
    r"(\*\*[^*\n]+\*\*|`+[^`]*`+|!\[[^\]]*\]\([^)]*\)|\[[^\]]*\]\([^)]*\)|https?://[^\s<>()]+|<[^>]+>)"
)
_LINK_RE = re.compile(r"^\[([^\]]*)\]\(([^)]*)\)$")
_TABLE_SEP_RE = re.compile(r"^:?-{2,}:?$")


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time()))


def _has_letters(text: str) -> bool:
    return any(ch.isalpha() for ch in text)


def _validate_lang(value: Any, field: str) -> str:
    text = str(value or "").strip()
    if field == "source" and text.lower() in ("", "auto"):
        return "auto"
    if not _LANG_RE.match(text):
        raise MinutesError(
            f"{field} must be a language code such as en, de, es or pt-BR.", "invalid_arguments"
        )
    return text


# ── cache ────────────────────────────────────────────────────────────────────


class TranslationCache:
    """SQLite cache of translated segments under ``services.data_dir``.

    Cache failures are non-fatal: a warning is recorded and translation proceeds
    without caching.
    """

    def __init__(self, services: Any) -> None:
        self.path = Path(services.data_dir) / "translations.sqlite3"
        self.warnings: list[str] = []
        self._conn: sqlite3.Connection | None = None
        self.hits = 0
        self.writes = 0
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path))
            conn.execute(
                "CREATE TABLE IF NOT EXISTS translations ("
                "key TEXT PRIMARY KEY, provider TEXT NOT NULL, source TEXT NOT NULL, "
                "target TEXT NOT NULL, text_hash TEXT NOT NULL, translated TEXT NOT NULL, "
                "created_at TEXT NOT NULL)"
            )
            conn.commit()
            self._conn = conn
        except (sqlite3.Error, OSError) as exc:
            self.warnings.append(
                f"Translation cache unavailable ({type(exc).__name__}); translations were not cached."
            )
            self._conn = None

    @staticmethod
    def make_key(provider: str, source: str, target: str, text: str) -> str:
        digest = hashlib.sha256(
            f"{provider}\x00{source}\x00{target}\x00{text}".encode("utf-8")
        ).hexdigest()
        return digest

    def get(self, key: str) -> str | None:
        if self._conn is None:
            return None
        try:
            row = self._conn.execute(
                "SELECT translated FROM translations WHERE key = ?", (key,)
            ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        self.hits += 1
        return str(row[0])

    def put(self, key: str, provider: str, source: str, target: str, text: str, translated: str) -> None:
        if self._conn is None:
            return
        try:
            self._conn.execute(
                "INSERT OR REPLACE INTO translations "
                "(key, provider, source, target, text_hash, translated, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    key,
                    provider,
                    source,
                    target,
                    hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    translated,
                    _now_iso(),
                ),
            )
            self._conn.commit()
            self.writes += 1
        except sqlite3.Error:
            return

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
            self._conn = None


# ── provider resolution ──────────────────────────────────────────────────────


def resolve_provider(services: Any, override: str | None = None) -> tuple[str, dict[str, Any]]:
    """Pick libretranslate or deepl from override + settings/secrets, or explain what to set."""
    setting = conf.get_str(services, "translate_provider", "auto").lower() or "auto"
    choice = (str(override).strip().lower() if override else "") or "auto"
    if choice == "auto":
        choice = setting
    if choice not in {"auto", "libretranslate", "deepl"}:
        raise MinutesError(
            "provider must be auto, libretranslate or deepl.", "invalid_arguments"
        )
    lib_url = conf.get_str(services, "libretranslate_url", "")
    deepl_key = services.secrets.get(DEEPL_KEY_ENV) or ""
    if choice == "auto":
        if lib_url:
            choice = "libretranslate"
        elif deepl_key:
            choice = "deepl"
        else:
            raise MinutesError(
                "No translation provider is configured: set the plugin setting "
                "`libretranslate_url` to a LibreTranslate-compatible endpoint, or save "
                f"{DEEPL_KEY_ENV} for DeepL.",
                "translate_not_configured",
            )
    if choice == "libretranslate":
        if not lib_url:
            raise MinutesError(
                "LibreTranslate is selected but `libretranslate_url` is not set: configure the "
                "base URL of a LibreTranslate-compatible endpoint, or select DeepL with "
                f"{DEEPL_KEY_ENV}.",
                "translate_not_configured",
            )
        return choice, {"url": lib_url, "key": ""}
    if not deepl_key:
        raise MinutesError(
            f"DeepL is selected but {DEEPL_KEY_ENV} is not set: save the API key in the "
            "profile's .env secrets file, or change `translate_provider` to libretranslate "
            "with `libretranslate_url`.",
            "translate_not_configured",
        )
    return choice, {
        "url": conf.get_str(services, "deepl_api_url", DEFAULT_DEEPL_URL) or DEFAULT_DEEPL_URL,
        "key": deepl_key,
    }


class Translator:
    """Batch segment translator with cache; one provider per instance."""

    def __init__(
        self,
        services: Any,
        *,
        provider: str,
        provider_config: Mapping[str, Any],
        source: str,
        target: str,
        cache: TranslationCache,
        timeout: float,
    ) -> None:
        self.services = services
        self.provider = provider
        self.provider_config = dict(provider_config)
        self.source = source
        self.target = target
        self.cache = cache
        self.timeout = timeout
        self.cache_hits = 0
        self.translated_segments = 0
        self.chars_sent = 0
        self.segments = 0
        self.detected_source: str | None = None

    # -- public -------------------------------------------------------------

    def translate_many(self, texts: list[str]) -> dict[str, str]:
        """Translate texts, de-duplicated, using the cache for repeats."""
        result: dict[str, str] = {}
        unique: list[str] = []
        seen: set[str] = set()
        for text in texts:
            if not isinstance(text, str) or not text.strip() or text in seen:
                continue
            seen.add(text)
            unique.append(text)
        for text in texts:
            if not isinstance(text, str) or not text.strip():
                if isinstance(text, str):
                    result[text] = text
        self.segments += len(unique)
        misses: list[str] = []
        for text in unique:
            key = TranslationCache.make_key(self.provider, self.source, self.target, text)
            cached = self.cache.get(key)
            if cached is not None:
                result[text] = cached
                self.cache_hits += 1
            else:
                misses.append(text)
        if not misses:
            return result
        translated = self._call_provider(misses)
        for original in misses:
            value = translated.get(original)
            if value is None:
                raise MinutesError(
                    f"{self._provider_label()} returned fewer translations than requested.",
                    "translate_failed",
                )
            result[original] = value
            key = TranslationCache.make_key(self.provider, self.source, self.target, original)
            self.cache.put(key, self.provider, self.source, self.target, original, value)
        self.translated_segments += len(misses)
        self.chars_sent += sum(len(text) for text in misses)
        return result

    # -- internals ----------------------------------------------------------

    def _provider_label(self) -> str:
        return "DeepL" if self.provider == "deepl" else "LibreTranslate"

    def _scrub(self, text: str) -> str:
        cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
        key = str(self.provider_config.get("key") or "")
        if key:
            cleaned = cleaned.replace(key, "[redacted]")
        if len(cleaned) > 240:
            cleaned = cleaned[:237].rstrip() + "…"
        return cleaned

    def _post_json(self, url: str, payload: dict[str, Any], headers: dict[str, str] | None = None):
        try:
            response = self.services.http.request(
                "POST",
                url,
                headers=headers or {"Content-Type": "application/json"},
                json=payload,
                timeout=self.timeout,
            )
        except Exception as exc:  # noqa: BLE001 - SDK HttpError and test doubles
            raise MinutesError(
                f"{self._provider_label()} request failed: {self._scrub(str(exc) or type(exc).__name__)}",
                "translate_failed",
            ) from exc
        return response

    @staticmethod
    def _json_body(response) -> Any:
        try:
            return response.json()
        except Exception:  # noqa: BLE001
            return None

    def _call_provider(self, texts: list[str]) -> dict[str, str]:
        if self.provider == "deepl":
            return self._call_deepl(texts)
        return self._call_libretranslate(texts)

    def _call_deepl(self, texts: list[str]) -> dict[str, str]:
        url = str(self.provider_config["url"])
        key = str(self.provider_config["key"])
        headers = {
            "Authorization": f"DeepL-Auth-Key {key}",
            "Content-Type": "application/json",
        }
        result: dict[str, str] = {}
        for start in range(0, len(texts), 50):
            chunk = texts[start : start + 50]
            body: dict[str, Any] = {"text": chunk, "target_lang": self.target.upper()}
            if self.source != "auto":
                body["source_lang"] = self.source.upper()
            response = self._post_json(url, body, headers)
            if response.status != 200:
                raise MinutesError(self._deepl_error(response), "translate_failed")
            data = self._json_body(response)
            if not isinstance(data, Mapping):
                raise MinutesError("DeepL returned a response that was not JSON.", "translate_failed")
            items = data.get("translations")
            if not isinstance(items, list) or len(items) != len(chunk):
                raise MinutesError(
                    "DeepL returned an unexpected translations list.", "translate_failed"
                )
            for original, item in zip(chunk, items):
                if not isinstance(item, Mapping) or not isinstance(item.get("text"), str):
                    raise MinutesError("DeepL returned a translation without text.", "translate_failed")
                result[original] = item["text"]
                detected = item.get("detected_source_language")
                if isinstance(detected, str) and detected:
                    self.detected_source = detected.lower()
        return result

    def _deepl_error(self, response) -> str:
        status = int(response.status)
        data = self._json_body(response)
        detail = ""
        if isinstance(data, Mapping):
            detail = self._scrub(str(data.get("message") or ""))
        if status == 403:
            return f"DeepL rejected the credentials (HTTP 403): check {DEEPL_KEY_ENV}."
        if status == 404:
            return "DeepL endpoint not found (HTTP 404): check the `deepl_api_url` setting."
        if status == 413:
            return "DeepL request was too large (HTTP 413)."
        if status == 429:
            return "DeepL rate limit reached (HTTP 429); try again later."
        if status == 456:
            return "DeepL quota exceeded (HTTP 456); check your DeepL plan."
        if status >= 500:
            return f"DeepL is unavailable (HTTP {status}); try again later."
        return f"DeepL returned HTTP {status}" + (f": {detail}" if detail else ".")

    def _call_libretranslate(self, texts: list[str]) -> dict[str, str]:
        base = str(self.provider_config["url"]).rstrip("/")
        url = base if base.endswith("/translate") else base + "/translate"
        result: dict[str, str] = {}
        for text in texts:
            body = {
                "q": text,
                "source": self.source,
                "target": self.target,
                "format": "text",
            }
            response = self._post_json(url, body)
            if response.status != 200:
                raise MinutesError(self._libre_error(response), "translate_failed")
            data = self._json_body(response)
            translated = None
            if isinstance(data, Mapping):
                if isinstance(data.get("translatedText"), str):
                    translated = data["translatedText"]
                elif isinstance(data.get("translations"), list) and data["translations"]:
                    first = data["translations"][0]
                    if isinstance(first, Mapping) and isinstance(first.get("translatedText"), str):
                        translated = first["translatedText"]
            if not isinstance(translated, str):
                raise MinutesError(
                    "LibreTranslate returned a response without translatedText.", "translate_failed"
                )
            result[text] = translated
        return result

    def _libre_error(self, response) -> str:
        status = int(response.status)
        data = self._json_body(response)
        detail = ""
        if isinstance(data, Mapping):
            detail = self._scrub(str(data.get("error") or ""))
        elif getattr(response, "text", ""):
            detail = self._scrub(str(response.text)[:200])
        if status == 400:
            return (
                "LibreTranslate rejected the request (HTTP 400)"
                + (f": {detail}" if detail else "")
                + "; check the source/target language codes."
            )
        if status == 403:
            return (
                "LibreTranslate refused the request (HTTP 403): the endpoint may require an API "
                "key, which Minutes does not send; use a keyless or self-hosted instance."
            )
        if status == 429:
            return "LibreTranslate rate limit reached (HTTP 429); try again later."
        if status >= 500:
            return f"LibreTranslate is unavailable (HTTP {status}); try again later."
        return f"LibreTranslate returned HTTP {status}" + (f": {detail}" if detail else ".")


# ── markdown-aware text translation ──────────────────────────────────────────


def _plan_inline(text: str, segments: list[str]) -> list[tuple[str, Any]]:
    tokens: list[tuple[str, Any]] = []

    def add_prose(piece: str) -> None:
        if not piece:
            return
        match = re.match(r"^(\s*)(.*?)(\s*)$", piece, re.S)
        assert match is not None
        lead, core, trail = match.groups()
        if lead:
            tokens.append(("raw", lead))
        if core:
            if _has_letters(core):
                tokens.append(("tr", core))
                segments.append(core)
            else:
                tokens.append(("raw", core))
        if trail:
            tokens.append(("raw", trail))

    position = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > position:
            add_prose(text[position : match.start()])
        token = match.group(0)
        if token.startswith("**") and token.endswith("**") and len(token) > 4:
            inner = token[2:-2]
            if inner.strip() and _has_letters(inner):
                tokens.append(("bold", inner))
                segments.append(inner)
            else:
                tokens.append(("raw", token))
        elif token.startswith("["):
            link = _LINK_RE.match(token)
            if link and link.group(1).strip() and _has_letters(link.group(1)):
                tokens.append(("link", (link.group(1), link.group(2))))
                segments.append(link.group(1))
            else:
                tokens.append(("raw", token))
        else:
            tokens.append(("raw", token))
        position = match.end()
    if position < len(text):
        add_prose(text[position:])
    return tokens


def _plan_markdown(text: str) -> tuple[list[list[tuple[str, Any]]], list[str], bool]:
    lines = text.split("\n")
    trailing_newline = text.endswith("\n")
    if trailing_newline:
        lines = lines[:-1]
    plans: list[list[tuple[str, Any]]] = []
    segments: list[str] = []
    in_fence = False
    fence_marker = ""
    for line in lines:
        fence = _FENCE_RE.match(line)
        if fence:
            marker = fence.group(1)
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif marker == fence_marker:
                in_fence = False
            plans.append([("raw", line)])
            continue
        if in_fence or not line.strip() or _HR_RE.match(line):
            plans.append([("raw", line)])
            continue
        stripped = line.strip()
        if stripped.startswith("|") and stripped.count("|") >= 2:
            cells = line.split("|")
            cell_plans: list[list[tuple[str, Any]]] = []
            for cell in cells:
                core = cell.strip()
                if not core or _TABLE_SEP_RE.match(core):
                    cell_plans.append([("raw", cell)])
                    continue
                leading = cell[: len(cell) - len(cell.lstrip())]
                trailing = cell[len(cell.rstrip()) :]
                tokens = []
                if leading:
                    tokens.append(("raw", leading))
                tokens.extend(_plan_inline(core, segments))
                if trailing:
                    tokens.append(("raw", trailing))
                cell_plans.append(tokens)
            plans.append([("table_row", cell_plans)])
            continue
        prefix_match = _PREFIX_RE.match(line)
        if prefix_match:
            prefix = prefix_match.group(1)
            rest = line[len(prefix) :]
            plans.append([("raw", prefix)] + _plan_inline(rest, segments))
            continue
        if line.startswith("    "):
            plans.append([("raw", line)])
            continue
        plans.append(_plan_inline(line, segments))
    return plans, segments, trailing_newline


def _assemble_markdown(
    plans: list[list[tuple[str, Any]]],
    mapping: Mapping[str, str],
    trailing_newline: bool,
) -> str:
    out_lines: list[str] = []
    for plan in plans:
        if len(plan) == 1 and plan[0][0] == "table_row":
            cell_parts: list[str] = []
            for cell_plan in plan[0][1]:
                cell_text = ""
                for kind, value in cell_plan:
                    if kind == "raw":
                        cell_text += value
                    elif kind == "tr":
                        cell_text += mapping.get(value, value)
                    elif kind == "bold":
                        cell_text += f"**{mapping.get(value, value)}**"
                    elif kind == "link":
                        label, url = value
                        cell_text += f"[{mapping.get(label, label)}]({url})"
                cell_parts.append(cell_text)
            out_lines.append("|".join(cell_parts))
            continue
        line_text = ""
        for kind, value in plan:
            if kind == "raw":
                line_text += value
            elif kind == "tr":
                line_text += mapping.get(value, value)
            elif kind == "bold":
                line_text += f"**{mapping.get(value, value)}**"
            elif kind == "link":
                label, url = value
                line_text += f"[{mapping.get(label, label)}]({url})"
        out_lines.append(line_text)
    joined = "\n".join(out_lines)
    if trailing_newline:
        joined += "\n"
    return joined


def translate_markdown_text(text: str, translator: Translator) -> tuple[str, dict[str, int]]:
    """Translate Markdown-ish text while preserving headings, lists, tables and code."""
    if not isinstance(text, str) or not text.strip():
        raise MinutesError("text is empty.", "invalid_arguments")
    plans, segments, trailing = _plan_markdown(text)
    mapping = translator.translate_many(segments)
    translated = _assemble_markdown(plans, mapping, trailing)
    stats = {
        "segments": translator.segments,
        "cached_segments": translator.cache_hits,
        "translated_segments": translator.translated_segments,
        "chars_sent": translator.chars_sent,
    }
    return translated, stats


# ── minutes translation ──────────────────────────────────────────────────────


def translate_minutes_object(minutes: Mapping[str, Any], translator: Translator) -> tuple[dict[str, Any], str, dict[str, int]]:
    """Translate the human-readable fields of canonical minutes, keeping structure and ids."""
    working = copy.deepcopy(dict(minutes))
    slots: list[tuple[dict[str, Any], str]] = []

    def add(container: Any, key: str) -> None:
        if isinstance(container, dict) and isinstance(container.get(key), str) and container[key].strip():
            slots.append((container, key))

    add(working, "title")
    add(working, "summary")
    for section, fields in (
        ("agenda", ("item",)),
        ("decisions", ("decision", "rationale")),
        ("actions", ("action",)),
        ("risks", ("risk", "impact", "likelihood", "mitigation")),
        ("questions", ("question", "answer")),
        ("next_steps", ("step",)),
        ("timeline", ("text",)),
    ):
        entries = working.get(section)
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict):
                    for field in fields:
                        add(entry, field)

    texts = [container[key] for container, key in slots]
    mapping = translator.translate_many(texts)
    for container, key in slots:
        container[key] = mapping.get(container[key], container[key])

    detected = translator.detected_source
    working["translation"] = {
        "source": detected or (translator.source if translator.source != "auto" else "auto"),
        "detected_source": detected,
        "target": translator.target,
        "provider": translator.provider,
        "translated_at": _now_iso(),
        "segments": translator.segments,
        "cached_segments": translator.cache_hits,
        "translated_segments": translator.translated_segments,
    }
    markdown = render_markdown(working)
    stats = {
        "segments": translator.segments,
        "cached_segments": translator.cache_hits,
        "translated_segments": translator.translated_segments,
        "chars_sent": translator.chars_sent,
    }
    return working, markdown, stats


# ── request entry point ──────────────────────────────────────────────────────


def translate_request(
    services: Any,
    *,
    minutes: Any = None,
    text: str | None = None,
    target: str,
    source: str | None = None,
    provider: str | None = None,
) -> dict[str, Any]:
    """Translate minutes (canonical/spec) or plain text; returns translated output + stats."""
    if minutes is not None and text is not None:
        raise MinutesError("Give either minutes or text, not both.", "invalid_arguments")
    if minutes is None and (text is None or not str(text).strip()):
        raise MinutesError("Give minutes (JSON/YAML) or text to translate.", "invalid_arguments")
    target_lang = _validate_lang(target, "target")
    source_lang = _validate_lang(source, "source")
    provider_name, provider_config = resolve_provider(services, provider)
    timeout = conf.get_float(services, "translate_timeout_seconds", 20.0)
    if not 5.0 <= timeout <= 120.0:
        timeout = 20.0

    cache = TranslationCache(services)
    translator = Translator(
        services,
        provider=provider_name,
        provider_config=provider_config,
        source=source_lang,
        target=target_lang,
        cache=cache,
        timeout=timeout,
    )
    try:
        if minutes is not None:
            resolved = load_minutes(minutes)
            translated_minutes, markdown, stats = translate_minutes_object(resolved, translator)
            result: dict[str, Any] = {
                "mode": "minutes",
                "minutes": translated_minutes,
                "markdown": markdown,
                "title": translated_minutes.get("title"),
            }
        else:
            translated_text, stats = translate_markdown_text(str(text), translator)
            result = {"mode": "text", "text": translated_text}
    finally:
        cache.close()

    warnings = list(cache.warnings)
    result.update(
        {
            "provider": provider_name,
            "source": translator.detected_source or source_lang,
            "source_requested": source_lang,
            "detected_source": translator.detected_source,
            "target": target_lang,
            "segments": stats["segments"],
            "cached_segments": stats["cached_segments"],
            "translated_segments": stats["translated_segments"],
            "chars_sent": stats["chars_sent"],
            "cache": {
                "path": str(cache.path),
                "hits": cache.hits,
                "writes": cache.writes,
                "available": not cache.warnings,
            },
            "warnings": warnings,
            "disclosure": (
                "Machine translation via the configured provider; meaning can drift, and names, "
                "dates and legal terms should be checked by a fluent reader. Only the text you "
                "supplied was sent, through Eva's services.http.request. Not legal advice."
            ),
        }
    )
    return result
