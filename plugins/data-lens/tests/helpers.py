"""Shared test helpers (fixtures are written with the standard library only)."""
import csv
import json
from pathlib import Path
from types import SimpleNamespace


def write_csv(path, header, rows, bom=False):
    with open(path, "w", newline="", encoding="utf-8-sig" if bom else "utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return str(path)


def write_jsonl(path, records, raw_lines=None):
    lines = raw_lines if raw_lines is not None else [json.dumps(r) for r in records]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def write_json(path, records):
    Path(path).write_text(json.dumps(records), encoding="utf-8")
    return str(path)


class LocalHostSettings:
    """Minimal HostSettings: only terminal.backend is consulted by the plugin."""

    def __init__(self, backend="local"):
        self.backend = backend

    def get(self, key):
        if key == "terminal.backend":
            return self.backend
        if key == "display.language":
            return None
        raise ValueError(f"unsupported host setting: {key}")


def services_for(settings_map, *, backend="local", policy=None, fail_settings=False):
    """A duck-typed Eva Services for low-level load_settings() tests."""
    from hermes_sdk.testing import FakePolicy

    class Settings:
        def __init__(self, mapping):
            self.mapping = dict(mapping)

        def get(self, key, default=None):
            if fail_settings:
                raise RuntimeError("settings unavailable")
            return self.mapping.get(key, default)

    return SimpleNamespace(
        settings=Settings(settings_map),
        policy=policy if policy is not None else FakePolicy(),
        host_settings=LocalHostSettings(backend),
        profile_home="",
    )
