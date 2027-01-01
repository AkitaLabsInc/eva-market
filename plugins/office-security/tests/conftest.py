"""Test bootstrap for office-security: package loader, TestHost factory, fake HTTP, site config.

All tests are offline: HTTP goes to ``FakeHttp`` and every time-dependent call passes an
explicit ``now`` so schedule logic is deterministic (America/Toronto site, winter EST = UTC-5).
"""

from __future__ import annotations

import copy
import importlib
import importlib.util
import json as _json
import shutil
import sys
from pathlib import Path
from typing import Any, Callable

import pytest

from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "office-security"

sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]

# Fixed clock values (UTC). The site timezone is America/Toronto (EST, UTC-5 in January).
NOW = "2027-01-04T09:00:00Z"           # Monday 04:00 local
MON_0800 = "2027-01-04T13:00:00Z"      # Monday 08:00 local — work_hours start (inside)
MON_0900 = "2027-01-04T14:00:00Z"      # Monday 09:00 local — inside work_hours
MON_1800 = "2027-01-04T23:00:00Z"      # Monday 18:00 local — work_hours end (exclusive)
MON_2100 = "2027-01-05T02:00:00Z"      # Monday 21:00 local — outside work_hours
SAT_1000 = "2027-01-09T15:00:00Z"      # Saturday 10:00 local — sat schedule open
SAT_1300 = "2027-01-09T18:00:00Z"      # Saturday 13:00 local — sat schedule closed


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("office-security-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "office-security-root")


def load_plugin():
    name = "eva_office_security_plugin"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def submodule(name: str):
    load_plugin()
    return importlib.import_module(f"eva_office_security_plugin.{name}")


class FakeHttp:
    """Webhook stub: routes keyed by a URL fragment; unmatched URLs fail loudly."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.routes: list[tuple[str, Callable[[str, str, Any, dict], tuple[int, Any]]]] = []

    def respond(self, fragment: str, status: int = 200, body: Any = None) -> None:
        def responder(method: str, url: str, payload: Any, headers: dict):
            value = body(method, url, payload, headers) if callable(body) else body
            if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], int):
                return value
            return status, value

        self.routes.append((fragment, responder))

    def request(self, method, url, *, headers=None, json=None, content=None, auth=None, timeout=30.0):
        self.requests.append({
            "method": method, "url": url, "headers": dict(headers or {}), "json": json,
            "content": content, "timeout": timeout,
        })
        matches = [(fragment, fn) for fragment, fn in self.routes if fragment in url]
        if not matches:
            raise AssertionError(f"unexpected HTTP request: {method} {url}")
        _fragment, responder = max(matches, key=lambda pair: len(pair[0]))
        status, body = responder(method, url, json or {}, dict(headers or {}))
        raw = body if isinstance(body, bytes) else _json.dumps(body if body is not None else {}).encode()
        return HttpResponse(status=status, headers={"Content-Type": "application/json"}, body=raw)


SITE: dict[str, Any] = {
    "site": {
        "name": "Harbour House",
        "address": "12 Quay Street, Testville",
        "country": "CA",
        "timezone": "America/Toronto",
    },
    "schedules": {
        "work_hours": {
            "windows": [{"days": ["mon", "tue", "wed", "thu", "fri"], "start": "08:00", "end": "18:00"}],
            "holidays": ["2027-01-01"],
        },
        "sat": {"windows": [{"days": ["sat"], "start": "09:00", "end": "13:00"}]},
    },
    "doors": [
        {
            "id": "main", "name": "Main Entrance", "zone": "lobby", "exterior": True,
            "controller": "ctrl-1", "reader": "r-main", "unlock_seconds": 5, "held_open_seconds": 30,
            "access": {
                "groups": ["employees", "staff"], "schedules": ["work_hours"], "clearance": 1,
                "anti_passback": True, "escort_required": False,
            },
        },
        {
            "id": "server", "name": "Server Room", "zone": "secure", "exterior": False,
            "controller": "ctrl-1", "reader": "r-server", "unlock_seconds": 3, "held_open_seconds": 20,
            "access": {"groups": ["admins"], "clearance": 3, "anti_passback": False, "escort_required": True},
        },
        {
            "id": "dock", "name": "Loading Dock", "zone": "warehouse", "exterior": True,
            "controller": "ctrl-2", "unlock_seconds": 5, "held_open_seconds": 60,
            "access": {
                "groups": ["employees", "contractors"], "schedules": ["work_hours", "sat"],
                "clearance": 0, "anti_passback": False,
            },
        },
        {
            "id": "lobby", "name": "Lobby Inner Door", "zone": "lobby", "exterior": False,
            "controller": "ctrl-2", "unlock_seconds": 5, "held_open_seconds": 45,
            "access": {"groups": [], "anti_passback": False},
        },
    ],
    "holders": [
        {
            "id": "H-ALICE", "name": "Alice Example", "role": "employee",
            "groups": ["employees"], "clearance": 2, "expires": "2027-12-31",
        },
        {"id": "H-BOB", "name": "Bob Example", "role": "contractor", "groups": ["contractors"], "clearance": 1},
    ],
    "badges": [
        {"id": "B-1001", "holder": "H-ALICE", "status": "active"},
        {"id": "B-1002", "holder": "H-BOB", "expires": "2027-01-10"},
        {"id": "B-1003", "holder": "Carol Cleaner", "role": "staff", "groups": ["staff", "employees"],
         "clearance": 2, "expires": "2027-02-01"},
        {"id": "B-1004", "holder": "Dan Server", "role": "admin", "groups": ["admins"], "clearance": 3},
        {"id": "B-1005", "holder": "Eve Expired", "role": "employee", "groups": ["employees"],
         "clearance": 2, "expires": "2026-12-31"},
        {"id": "B-1006", "holder": "Frank Lost", "role": "employee", "groups": ["employees"],
         "clearance": 2, "status": "lost"},
        {"id": "B-1007", "holder": "Grace Suspended", "role": "employee", "groups": ["employees"],
         "clearance": 2, "status": "suspended"},
        {"id": "B-1008", "holder": "Henry Escort", "role": "escort", "groups": ["escorts"], "clearance": 2},
        {"id": "B-1009", "holder": "Ivy Low", "role": "employee", "groups": ["employees"], "clearance": 0},
        {"id": "B-1010", "holder": "Jack Revoked", "role": "employee", "groups": ["employees"],
         "clearance": 2, "status": "revoked"},
        {"id": "B-1011", "holder": "Mona Manager", "role": "admin", "groups": ["admins"],
         "clearance": 3, "escort": "Henry Escort"},
    ],
    "keyholders": [
        {"name": "Kathy Keyholder", "role": "facilities", "phone": "+1-555-0101", "priority": 1,
         "alt_phone": "+1-555-0191"},
        {"name": "Karl Keyholder", "role": "owner", "phone": "+1-555-0102", "priority": 2},
    ],
    "muster_points": [
        {"id": "MP-1", "name": "Front car park", "location": "North side"},
        {"id": "MP-2", "name": "Side lawn"},
    ],
    "modes": {
        "lockdown": {"allow_groups": ["security"], "doors": {"*": "lock"}},
        "after_hours": {"doors": {"*": "after_hours"}, "allow_groups": []},
    },
    "rules": [
        {"id": "forced-door", "on": "door.forced", "severity": "critical", "cooldown_seconds": 60},
        {"id": "held-open", "on": "held_open", "severity": "warning", "cooldown_seconds": 300},
        {"id": "tamper", "on": "tamper", "severity": "critical", "cooldown_seconds": 600},
    ],
    "escalation": {"keyholder_ack_seconds": 30, "next_keyholder_seconds": 45, "authority_call_seconds": 60},
    "visitor_clearance": 0,
}


def write_config(tmp_path: Path, data: dict[str, Any] | None = None, name: str = "site.json") -> Path:
    path = tmp_path / name
    if name.endswith(".json"):
        path.write_text(_json.dumps(SITE if data is None else data), encoding="utf-8")
    else:
        import yaml

        path.write_text(yaml.safe_dump(SITE if data is None else data, sort_keys=False), encoding="utf-8")
    return path


def import_site(host: Any, tmp_path: Path, data: dict[str, Any] | None = None, *, now: str = NOW,
                name: str = "site.json") -> Any:
    path = write_config(tmp_path, data, name)
    return host.call_tool("office_import", {"path": str(path), "now": now})


def swipe(host: Any, badge: str, door: str, *, when: str = MON_0900, direction: str | None = None) -> Any:
    arguments: dict[str, Any] = {"badge": badge, "door": door, "now": when}
    if direction is not None:
        arguments["direction"] = direction
    return host.call_tool("office_badge_swipe", arguments)


@pytest.fixture()
def plugin_module():
    return load_plugin()


@pytest.fixture()
def fake_http():
    return FakeHttp()


@pytest.fixture()
def site_config():
    return copy.deepcopy(SITE)


@pytest.fixture(scope="session")
def schema_template(tmp_path_factory):
    """One migrated database created once per run; each test host starts from a copy.

    Building the schema is a 0.3-0.5 s disk-bound step on this VM, and every test uses a
    fresh data directory. Production code still migrates its own database (db.connect).
    """
    db = submodule("db")
    target = tmp_path_factory.mktemp("office-schema")
    connection = db.connect(target)
    connection.close()
    return target / db.DB_FILENAME


@pytest.fixture()
def make_host(plugin_module, tmp_path, fake_http, schema_template):
    hosts: list[TestHost] = []

    def factory(*, settings: dict | None = None, secrets: dict | None = None,
                policy: FakePolicy | None = None) -> TestHost:
        services = FakeServices(
            profile_home=tmp_path,
            settings=settings or {},
            secrets=secrets or {},
            http=fake_http,
            policy=policy,
        )
        data_dir = Path(services.data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(schema_template, data_dir / schema_template.name)
        host = TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)
        hosts.append(host)
        return host

    yield factory
    for host in hosts:
        try:
            host.dispose()
        except Exception:
            pass


@pytest.fixture()
def host(make_host):
    instance = make_host()
    instance.__enter__()
    yield instance


@pytest.fixture()
def loaded(host, tmp_path):
    result = import_site(host, tmp_path)
    assert isinstance(result, dict) and result["imported"], result
    return host