"""Fake profile services for the Teams pipeline tests: HTTP (Graph) and transcription."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Callable, Mapping, Sequence

from hermes_sdk import HttpResponse

GRAPH_SECRETS = {"MSGRAPH_TENANT_ID": "tenant", "MSGRAPH_CLIENT_ID": "client", "MSGRAPH_CLIENT_SECRET": "secret"}


def json_response(payload: Any, status: int = 200, headers: Mapping[str, str] | None = None) -> HttpResponse:
    return HttpResponse(status, {"Content-Type": "application/json", **(headers or {})},
                        json.dumps(payload).encode("utf-8"))


def raw_response(body: bytes = b"", status: int = 200, headers: Mapping[str, str] | None = None) -> HttpResponse:
    return HttpResponse(status, dict(headers or {}), body)


def empty_response(status: int = 204, headers: Mapping[str, str] | None = None) -> HttpResponse:
    return HttpResponse(status, dict(headers or {}), b"")


class FakeHttp:
    """Records every request and answers from `routes`: ``(method, url fragment, response or callable)``."""

    def __init__(self, routes: Sequence[tuple[str, str, Any]] | None = None, *,
                 responder: Callable[[dict[str, Any]], HttpResponse] | None = None):
        self.requests: list[dict[str, Any]] = []
        if responder is None and routes is not None:
            responder = self.route_responder(routes)
        self._responder = responder

    @staticmethod
    def route_responder(routes: Sequence[tuple[str, str, Any]]) -> Callable[[dict[str, Any]], HttpResponse]:
        def respond(request: dict[str, Any]) -> HttpResponse:
            for method, fragment, response in routes:
                if request["method"] == method and fragment in request["url"]:
                    return response(request) if callable(response) else response
            raise AssertionError(f"unexpected request: {request['method']} {request['url']}")

        return respond

    def request(self, method: str, url: str, *, headers: Mapping[str, str] | None = None, json: object = None,
                content: bytes | None = None, auth: str | None = None, timeout: float = 30.0) -> HttpResponse:
        record = {"method": method, "url": url, "headers": dict(headers or {}), "json": json,
                  "content": content, "auth": auth, "timeout": timeout}
        self.requests.append(record)
        if self._responder is None:
            raise AssertionError(f"unexpected request: {method} {url}")
        return self._responder(record)

    def graph_requests(self) -> list[dict[str, Any]]:
        """Requests that went to graph.microsoft.com rather than the token endpoint."""
        return [r for r in self.requests if "graph.microsoft.com" in r["url"]]

    def auth_headers(self) -> list[str | None]:
        return [r["headers"].get("Authorization") for r in self.requests]


class GraphHttp(FakeHttp):
    """FakeHttp that answers the client-credentials token endpoint, then Graph routes."""

    def __init__(self, routes: Sequence[tuple[str, str, Any]] = (), *, token: str = "graph-token",
                 token_status: int = 200, token_payload: Mapping[str, Any] | None = None):
        self.token = token
        self.token_status = token_status
        self.token_payload = token_payload
        self.token_calls = 0
        self._graph_routes = list(routes)
        super().__init__(responder=self._respond)

    def _respond(self, request: dict[str, Any]) -> HttpResponse:
        if request["url"].startswith("https://login.microsoftonline.com/"):
            self.token_calls += 1
            if self.token_status != 200:
                return json_response(self.token_payload or {"error": "invalid_client", "error_description": "bad secret"},
                                     status=self.token_status)
            return json_response(self.token_payload or {"access_token": self.token, "expires_in": 3600, "token_type": "Bearer"})
        for method, fragment, response in self._graph_routes:
            if request["method"] == method and fragment in request["url"]:
                return response(request) if callable(response) else response
        raise AssertionError(f"unexpected request: {request['method']} {request['url']}")


class FakeMedia:
    """MediaService stand-in: transcription returns a canned Transcript-like object."""

    def __init__(self, text: str = "", provider: str = "fake-stt", error: Exception | None = None):
        self.text, self.provider, self.error = text, provider, error
        self.calls: list[dict[str, Any]] = []

    def transcribe(self, path: str, *, model: str | None = None) -> Any:
        self.calls.append({"path": path, "model": model})
        if self.error is not None:
            raise self.error
        return SimpleNamespace(text=self.text, provider=self.provider)
