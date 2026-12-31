"""Profile settings for Holographic.

The plugin declares its settings in ``plugin.yaml`` ``config_schema``; in an Eva profile they live
in ``$HERMES_HOME/config.yaml`` under ``plugins.entries.holographic.settings``. The SDK builds a
memory provider through ``plugin.memory(factory)`` with no ``Services`` argument, so at runtime the
provider reads the same config file the host's ``SettingsService`` reads (and, for upgrades from
the community plugin, the old ``plugins.hermes-memory-store`` section). When a ``SettingsService``
is supplied (tests, or a host that passes one), the provider reads through it instead.

No Eva/core imports: only the standard library, plus a lazy YAML reader/writer (ruamel.yaml or
PyYAML when present; a small mapping/list fallback otherwise).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

PLUGIN_ID = "holographic"
LEGACY_SECTION = "hermes-memory-store"

# Keys accepted by the provider, matching plugin.yaml config_schema. Used to read a SettingsService
# without knowing which keys it holds.
CONFIG_KEYS = (
    "db_path",
    "auto_extract",
    "default_trust",
    "min_trust_threshold",
    "temporal_decay_half_life",
    "hrr_dim",
    "hrr_weight",
    "mirror_memory_writes",
    "prefetch_min_coverage",
    "prefetch_repeat_turns",
    "prefetch_presence_gate",
    "prefetch_line_chars",
    "prefetch_max_tokens",
    "prefetch_max_hints",
    "prefetch_skip_phrases",
    "prefetch_clause_coverage",
    "graph_expansion",
    "recall_indicator",
    "recall_source",
    "recall_history",
    "recall_workspace",
    "feedback_hint",
    "compact_tools",
    "absolute_dates",
    "cron_writes",
    "scope",
    "embeddings",
    "embedding_url",
    "embedding_model",
    "embedding_key_env",
    "embedding_dimensions",
    "embedding_timeout",
    "embedding_min_score",
    "embedding_floor_admits",
    "embedding_prefetch_facts",
    "embedding_weight",
    "embedding_space",
    "embedding_catch_up_seconds",
    "embedding_fallback_url",
    "embedding_fallback_model",
    "embedding_fallback_key_env",
    "embedding_reserve_url",
    "embedding_reserve_model",
    "embedding_reserve_key_env",
    "rerank",
    "rerank_url",
    "rerank_model",
    "rerank_top_k",
    "rerank_weight",
    "rerank_window",
    "rerank_scale",
    "rerank_timeout",
    "experience",
    "experience_trace",
    "bridge_received",
)


class SettingsError(RuntimeError):
    """A settings file could not be read or written."""


def default_home() -> Path:
    """The active Eva home without importing core: HERMES_HOME, EVA_HOME, then the platform default."""
    env = os.environ.get("HERMES_HOME", "").strip() or os.environ.get("EVA_HOME", "").strip()
    if env:
        return Path(os.path.expandvars(os.path.expanduser(env)))
    eva_home = Path.home() / ".eva"
    legacy = Path.home() / ".hermes"
    if not eva_home.is_dir() and legacy.is_dir():
        return legacy
    return eva_home


def config_path(home: str | Path | None = None) -> Path:
    return Path(home).expanduser() if home else default_home() / "config.yaml"


def _path_for(home: str | Path | None) -> Path:
    if home is None:
        return default_home() / "config.yaml"
    path = Path(home).expanduser()
    return path if path.name in ("config.yaml", "config.yml") else path / "config.yaml"


# --------------------------------------------------------------------------- #
# YAML reading (lazy, optional libraries + small fallback)
# --------------------------------------------------------------------------- #


def _ruamel():
    try:
        from ruamel.yaml import YAML
    except Exception:
        return None
    return YAML(typ="safe")


def _pyyaml():
    try:
        import yaml
    except Exception:
        return None
    return yaml


def _strip_comment(line: str) -> str:
    quote = ""
    for index, char in enumerate(line):
        if char in "'\"" and (index == 0 or line[index - 1] != "\\"):
            quote = "" if quote == char else (char if not quote else quote)
        elif char == "#" and not quote and (index == 0 or line[index - 1].isspace()):
            return line[:index]
    return line


def _scalar(text: str) -> Any:
    text = text.strip()
    if not text:
        return None
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        inner = text[1:-1]
        return inner.replace("''", "'") if text[0] == "'" else inner.replace('\\"', '"').replace("\\n", "\n")
    if text.startswith("[") and text.endswith("]"):
        body = text[1:-1].strip()
        if not body:
            return []
        return [_scalar(part) for part in body.split(",")]
    if text.startswith("{") and text.endswith("}"):
        body = text[1:-1].strip()
        if not body:
            return {}
        result = {}
        for part in body.split(","):
            if ":" in part:
                key, value = part.split(":", 1)
                result[str(_scalar(key.strip()))] = _scalar(value)
        return result
    lowered = text.lower()
    if lowered in ("null", "~"):
        return None
    if lowered in ("true", "false", "yes", "no", "on", "off"):
        return lowered  # the provider accepts both words and YAML booleans; keep the written form
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def _mini_yaml(text: str) -> dict:
    """Small mapping/list reader for a config.yaml when no YAML library is installed."""
    lines: list[tuple[int, str]] = []
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#") or raw.strip() in ("---", "..."):
            continue
        line = _strip_comment(raw).rstrip()
        if line.strip():
            lines.append((len(line) - len(line.lstrip(" ")), line.strip()))

    def parse_block(index: int, indent: int) -> tuple[Any, int]:
        if index >= len(lines):
            return {}, index
        if lines[index][1].startswith("- "):
            items: list = []
            while index < len(lines) and lines[index][0] == indent and lines[index][1].startswith("- "):
                rest = lines[index][1][2:].strip()
                index += 1
                if not rest:
                    if index < len(lines) and lines[index][0] > indent:
                        child, index = parse_block(index, lines[index][0])
                    else:
                        child = None
                    items.append(child)
                elif ":" in rest and not rest.startswith(("'", '"', "[", "{")):
                    key, _, value = rest.partition(":")
                    item: dict = {key.strip().strip("'\""): _scalar(value)}
                    while index < len(lines) and lines[index][0] > indent:
                        sub_indent = lines[index][0]
                        extra, index = parse_block(index, sub_indent)
                        if isinstance(extra, dict):
                            item.update(extra)
                        break
                    items.append(item)
                else:
                    items.append(_scalar(rest))
            return items, index
        mapping: dict = {}
        while index < len(lines) and lines[index][0] == indent:
            content = lines[index][1]
            if content.startswith("- ") or ":" not in content:
                break
            key, _, rest = content.partition(":")
            key = key.strip().strip("'\"")
            rest = rest.strip()
            index += 1
            if rest:
                mapping[key] = _scalar(rest)
            elif index < len(lines) and lines[index][0] > indent:
                mapping[key], index = parse_block(index, lines[index][0])
            else:
                mapping[key] = {}
        return mapping, index

    if not lines:
        return {}
    parsed, _ = parse_block(0, lines[0][0])
    return parsed if isinstance(parsed, dict) else {}


def load_yaml_text(text: str) -> Any:
    """Parse YAML text with ruamel.yaml, then PyYAML, then the built-in fallback."""
    last: Exception | None = None
    try:
        from ruamel.yaml import YAML
    except Exception:
        YAML = None  # type: ignore[assignment]
    if YAML is not None:
        try:
            return YAML(typ="safe").load(text)
        except Exception as exc:  # noqa: BLE001 - try the next reader
            last = exc
    try:
        import yaml as pyyaml
    except Exception:
        pyyaml = None  # type: ignore[assignment]
    if pyyaml is not None:
        try:
            return pyyaml.safe_load(text)
        except Exception as exc:  # noqa: BLE001 - try the built-in fallback
            last = exc
    try:
        return _mini_yaml(text)
    except Exception as exc:  # noqa: BLE001
        raise SettingsError(f"could not parse config.yaml: {exc}") from exc


def load_raw_config(home: str | Path | None = None) -> dict:
    """The profile's config.yaml as a mapping; {} when the file does not exist."""
    path = _path_for(home)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise SettingsError(f"could not read {path}: {exc}") from exc
    data = load_yaml_text(text)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise SettingsError(f"{path} is not a YAML mapping")
    return data


def load_settings(home: str | Path | None = None) -> dict[str, Any]:
    """Merged plugin settings for *home*: legacy section, old plugins.holographic, entries settings."""
    config = load_raw_config(home)
    plugins = config.get("plugins")
    if not isinstance(plugins, dict):
        return {}
    merged: dict[str, Any] = {}
    legacy = plugins.get(LEGACY_SECTION)
    if isinstance(legacy, dict):
        merged.update(legacy)
    own = plugins.get(PLUGIN_ID)
    if isinstance(own, dict):
        merged.update(own)
    entries = plugins.get("entries")
    if isinstance(entries, dict):
        entry = entries.get(PLUGIN_ID)
        if isinstance(entry, dict):
            for key in ("config", "settings"):
                section = entry.get(key)
                if isinstance(section, dict):
                    merged.update(section)
    return merged


def settings_from(settings: Any) -> dict[str, Any]:
    """Read every declared key from a SettingsService-like object (``get(key, default)``)."""
    missing = object()
    result: dict[str, Any] = {}
    for key in CONFIG_KEYS:
        value = settings.get(key, missing)
        if value is not missing and value is not None:
            result[key] = value
    return result


# --------------------------------------------------------------------------- #
# YAML writing (save_config / Desktop form)
# --------------------------------------------------------------------------- #


def _write_document(path: Path, data: dict) -> None:
    ruamel_cls = _ruamel()
    if ruamel_cls is not None:
        from ruamel.yaml import YAML

        editor = YAML()
        editor.preserve_quotes = True
        import io

        stream = io.StringIO()
        editor.dump(data, stream)
        path.write_text(stream.getvalue(), encoding="utf-8")
        return
    yaml_mod = _pyyaml()
    if yaml_mod is not None:
        path.write_text(yaml_mod.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
        return
    raise SettingsError(
        "writing config.yaml needs ruamel.yaml or PyYAML in this environment; set the value with: "
        "eva config set --force plugins.entries.holographic.settings.<key> <value>"
    )


def _merge_into_document(data: dict, values: Mapping[str, Any], clear) -> None:
    plugins = data.get("plugins")
    if not isinstance(plugins, dict):
        plugins = {}
        data["plugins"] = plugins
    entries = plugins.get("entries")
    if not isinstance(entries, dict):
        entries = {}
        plugins["entries"] = entries
    entry = entries.get(PLUGIN_ID)
    if not isinstance(entry, dict):
        entry = {}
        entries[PLUGIN_ID] = entry
    settings = entry.get("settings")
    if not isinstance(settings, dict):
        settings = {}
        entry["settings"] = settings
    for key in clear:
        settings.pop(key, None)
    for key, value in values.items():
        if value is None:
            settings.pop(key, None)
        else:
            settings[key] = value


def save_settings(home: str | Path, values: Mapping[str, Any], clear: tuple[str, ...] | list[str] = ()) -> None:
    """Merge *values* into ``plugins.entries.holographic.settings`` for *home*, removing *clear* keys.

    Refuses to overwrite an unreadable config file so other sections are never lost. With ruamel.yaml
    the file is edited round-trip, keeping comments and formatting; otherwise PyYAML writes it.
    """
    import io

    path = _path_for(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from ruamel.yaml import YAML
    except Exception:
        YAML = None  # type: ignore[assignment]
    if YAML is not None:
        editor = YAML()
        editor.preserve_quotes = True
        try:
            text = path.read_text(encoding="utf-8-sig") if path.exists() else ""
            data = editor.load(text) if text.strip() else {}
        except Exception as exc:  # noqa: BLE001 - refuse to clobber an unreadable config
            raise SettingsError(f"could not read {path}: {exc}") from exc
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise SettingsError(f"{path} is not a YAML mapping")
        _merge_into_document(data, values, clear)
        stream = io.StringIO()
        editor.dump(data, stream)
        path.write_text(stream.getvalue(), encoding="utf-8")
        return
    data = load_raw_config(home) if path.exists() else {}
    if not isinstance(data, dict):
        raise SettingsError(f"{path} is not a YAML mapping")
    _merge_into_document(data, values, clear)
    _write_document(path, data)
