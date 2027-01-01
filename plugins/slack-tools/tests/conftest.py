"""Shared fixtures and helpers for the slack-tools plugin tests (offline; stubbed HTTP).

The plugin directory is loaded by path under a unique package name, the plugin root is kept
out of pytest package collection, and every Slack Web API call is served by an in-memory
:class:`FakeSlackHttp` wired into ``FakeServices(http=...)``. Fixtures are labelled
documented Slack response shapes (``ok``/``error`` envelopes, ``response_metadata.next_cursor``
pagination, ``Retry-After`` headers); no live token or network is used.
"""

from __future__ import annotations

import importlib
import importlib.util
import json as jsonlib
import sys
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urlparse

import pytest

from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_slack_tools_plugin"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PLUGIN_ID = "slack-tools"

BOT_TOKEN = "xoxb" + "-test-bot-token"
USER_TOKEN = "xoxp" + "-test-user-token"
BOT_ENV = "EVA_SLACK_BOT_TOKEN"
USER_ENV = "EVA_SLACK_USER_TOKEN"

# 2026-12-31T21:00:00Z — fixed clock for generated_at / cache TTL tests.
CLOCK = 1798750800.0

# Message timestamps from the fixtures (UTC).
T1 = "1796115600.000100"      # 2026-12-01 09:00 thread parent (Alice)
T1_REPLY = "1796115720.000200"   # 09:02 (Bob)
T1_REPLY2 = "1796115780.000300"  # 09:03 (Alice)
T2 = "1796115900.000400"      # 2026-12-01 09:05 (Bob)
T3 = "1796116200.000500"      # 2026-12-01 09:10 (Egon)
TNIGHT = "1796175000.000600"  # 2026-12-02 01:30 (Alice) — 2026-12-01 20:30 in America/New_York
T4 = "1796207400.000700"      # 2026-12-02 10:30 (Alice)
T5 = "1796208000.000800"      # 2026-12-02 10:40 (channel_join)

PAGE2_CHANNELS = "channels-page-2"
PAGE2_USERS = "users-page-2"
PAGE2_HISTORY = "hist-page-2"
PAGE2_SEARCH = "search-page-2"

# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could
# shadow core's; keep the plugin root out.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


def _load_package():
    if PACKAGE not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE] = module
        spec.loader.exec_module(module)
    return sys.modules[PACKAGE]


class _RootIsNotATestPackage:
    """Keep pytest from collecting the plugin root (__init__.py) as a Package."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("slack-tools-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "slack-tools-root")


@pytest.fixture(autouse=True)
def _no_ambient_slack_tokens(monkeypatch):
    """Keep host-level Slack tokens from leaking into the offline tests."""
    monkeypatch.delenv(BOT_ENV, raising=False)
    monkeypatch.delenv(USER_ENV, raising=False)


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (service, slack_client, export, ...)."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


def fixture_json(name: str):
    return jsonlib.loads((FIXTURES / name).read_text())


def json_response(payload: Any, status: int = 200, headers: dict[str, str] | None = None) -> HttpResponse:
    merged = {"Content-Type": "application/json; charset=utf-8"}
    merged.update(headers or {})
    body = payload if isinstance(payload, bytes) else jsonlib.dumps(payload, ensure_ascii=False).encode("utf-8")
    return HttpResponse(status=status, headers=merged, body=body)


def text_response(text: str, status: int = 200, content_type: str = "text/plain") -> HttpResponse:
    return HttpResponse(
        status=status, headers={"Content-Type": content_type}, body=text.encode("utf-8")
    )


def rate_limit_response(retry_after: object = 5, body: bytes = b"Too Many Requests") -> HttpResponse:
    return HttpResponse(
        status=429,
        headers={"Retry-After": str(retry_after), "Content-Type": "text/plain"},
        body=body,
    )


class FakeSlackHttp:
    """In-memory ``services.http`` stand-in routed by Slack API method name.

    ``handlers`` maps a Slack method (``conversations.list``, ``chat.postMessage``, …) to a
    response, an exception to raise, or a callable ``(params, body) -> result`` where
    ``params`` is the decoded query dict and ``body`` the posted JSON. Unmatched methods
    raise AssertionError so unexpected traffic fails loud.
    """

    def __init__(self, handlers: dict[str, Any] | None = None) -> None:
        self.handlers = dict(handlers or {})
        self.requests: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Any = None,
        json: Any = None,
        content: Any = None,
        auth: str | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        parsed = urlparse(url)
        api_method = parsed.path.rsplit("/", 1)[-1]
        params = dict(parse_qsl(parsed.query, keep_blank_values=True))
        self.requests.append(
            {
                "http_method": method,
                "method": api_method,
                "url": url,
                "path": parsed.path,
                "query": parsed.query,
                "params": params,
                "headers": {str(k): str(v) for k, v in dict(headers or {}).items()},
                "json": json,
                "content": content,
                "auth": auth,
                "timeout": timeout,
            }
        )
        handler = self.handlers.get(api_method)
        if handler is None:
            raise AssertionError(f"unexpected Slack API call: {api_method} ({method} {url})")
        result = handler(params, json) if callable(handler) else handler
        if isinstance(result, BaseException):
            raise result
        if isinstance(result, HttpResponse):
            return result
        if isinstance(result, dict):
            return json_response(result)
        if isinstance(result, tuple):
            status, extra_headers, payload = result
            if isinstance(payload, (dict, list)):
                return json_response(payload, status, extra_headers)
            body = payload if isinstance(payload, bytes) else str(payload).encode("utf-8")
            return HttpResponse(status=status, headers=extra_headers or {}, body=body)
        raise AssertionError(f"bad fake handler result for {api_method}: {type(result)!r}")

    def calls(self, api_method: str) -> list[dict[str, Any]]:
        return [item for item in self.requests if item["method"] == api_method]

    def count(self, api_method: str) -> int:
        return len(self.calls(api_method))

    def url(self, api_method: str) -> str:
        calls = self.calls(api_method)
        return calls[0]["url"] if calls else ""


def default_handlers() -> dict[str, Any]:
    def conversations_list(params, body):
        name = (
            "conversations_list_page2.json"
            if params.get("cursor") == PAGE2_CHANNELS
            else "conversations_list_page1.json"
        )
        return json_response(fixture_json(name))

    def users_list(params, body):
        name = (
            "users_list_page2.json"
            if params.get("cursor") == PAGE2_USERS
            else "users_list_page1.json"
        )
        return json_response(fixture_json(name))

    def conversations_history(params, body):
        name = (
            "conversations_history_page2.json"
            if params.get("cursor") == PAGE2_HISTORY
            else "conversations_history_page1.json"
        )
        return json_response(fixture_json(name))

    def conversations_replies(params, body):
        return json_response(fixture_json("conversations_replies.json"))

    def search_messages(params, body):
        return json_response(fixture_json("search_messages.json"))

    def chat_post_message(params, body):
        return json_response(fixture_json("chat_post_message.json"))

    return {
        "conversations.list": conversations_list,
        "users.list": users_list,
        "conversations.history": conversations_history,
        "conversations.replies": conversations_replies,
        "search.messages": search_messages,
        "chat.postMessage": chat_post_message,
    }


def slack_http(**overrides: Any) -> FakeSlackHttp:
    handlers = default_handlers()
    handlers.update(overrides)
    return FakeSlackHttp(handlers)


@pytest.fixture
def make_service(plugin_module, tmp_path):
    """Factory: build a SlackService with FakeSlackHttp and FakeServices (offline)."""
    service_mod = submodule("service")
    created: list[FakeServices] = []
    sleeps: list[float] = []

    def _build(
        *,
        http: FakeSlackHttp | None = None,
        secrets: dict[str, str] | None = None,
        settings: dict[str, Any] | None = None,
        policy: FakePolicy | None = None,
        clock: float | Callable[[], float] = CLOCK,
    ):
        fake_http = http if http is not None else slack_http()
        creds = (
            dict(secrets)
            if secrets is not None
            else {BOT_ENV: BOT_TOKEN, USER_ENV: USER_TOKEN}
        )
        fake_services = FakeServices(
            profile_home=tmp_path,
            secrets=creds,
            settings=settings or {},
            http=fake_http,
            policy=policy,
        )
        created.append(fake_services)
        clock_fn = clock if callable(clock) else (lambda: clock)
        service = service_mod.SlackService(
            fake_services.to_services(), clock=clock_fn, sleep=sleeps.append
        )
        return service, fake_http, fake_services, sleeps

    yield _build
    for fake_services in created:
        try:
            fake_services.dispose()
        except Exception:
            pass


@pytest.fixture
def make_host(plugin_module, tmp_path):
    """Factory for a TestHost with the slack-tools plugin and caller-supplied fakes."""
    hosts = []

    def factory(
        *,
        services: FakeServices | None = None,
        secrets: dict[str, str] | None = None,
        settings: dict[str, Any] | None = None,
        http: FakeSlackHttp | None = None,
        policy: FakePolicy | None = None,
    ) -> TestHost:
        if services is None:
            creds = (
                dict(secrets)
                if secrets is not None
                else {BOT_ENV: BOT_TOKEN, USER_ENV: USER_TOKEN}
            )
            services = FakeServices(
                profile_home=tmp_path,
                secrets=creds,
                settings=settings or {},
                http=http if http is not None else slack_http(),
                policy=policy,
            )
        host = TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)
        hosts.append(host)
        return host

    yield factory
    for host in hosts:
        try:
            host.dispose()
        except Exception:
            pass
