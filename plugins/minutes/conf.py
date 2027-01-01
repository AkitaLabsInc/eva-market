"""Typed reads of plugin settings with safe defaults (``services.settings``)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = ["get_bool", "get_float", "get_int", "get_str"]


def _settings(services: Any) -> Any:
    return getattr(services, "settings", None)


def get_str(services: Any, key: str, default: str = "") -> str:
    settings = _settings(services)
    value = settings.get(key, None) if settings is not None else None
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return default


def get_int(services: Any, key: str, default: int = 0) -> int:
    settings = _settings(services)
    value = settings.get(key, None) if settings is not None else None
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else default
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def get_float(services: Any, key: str, default: float = 0.0) -> float:
    settings = _settings(services)
    value = settings.get(key, None) if settings is not None else None
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return default
    return default


def get_bool(services: Any, key: str, default: bool = False) -> bool:
    settings = _settings(services)
    value = settings.get(key, None) if settings is not None else None
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off", ""):
            return False
    return default


def first_setting(services: Any, keys: tuple[str, ...], default: Any = None) -> Any:
    """First non-empty mapping-style lookup used internally (settings only)."""
    settings = _settings(services)
    if settings is None:
        return default
    for key in keys:
        value = settings.get(key, None)
        if value not in (None, ""):
            return value
    return default


def as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
