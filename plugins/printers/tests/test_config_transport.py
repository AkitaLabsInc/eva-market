"""Offline tests for printer configuration, URL building and transport selection."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from hermes_sdk import HttpError


def _write_file(fakes, payload):
    data = Path(fakes.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    (data / "printers.json").write_text(
        payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8"
    )


def test_printers_json_is_loaded_with_defaults(sub, make_fakes):
    svc = sub("printers_service")
    fakes = make_fakes(
        printers=[
            {"name": "voron", "kind": "Moonraker", "url": "http://voron.local:7125"},
            {
                "name": "mk3",
                "kind": "octoprint",
                "url": "https://abc123.octoeverywhere.com/",
                "api_key": "secret",
                "verify_tls": False,
            },
        ]
    )
    services = fakes.to_services()
    rows = svc.load_printers(services)
    assert [row["name"] for row in rows] == ["voron", "mk3"]
    assert rows[0] == {
        "name": "voron",
        "kind": "moonraker",
        "url": "http://voron.local:7125",
        "api_key": "",
        "verify_tls": True,
    }
    assert rows[1]["api_key"] == "secret" and rows[1]["verify_tls"] is False
    listed = svc.list_printers(services)
    assert listed["count"] == 2 and listed["source"] == "file"
    assert all("api_key" not in row for row in listed["printers"])
    assert listed["printers"][1] == {
        "name": "mk3",
        "kind": "octoprint",
        "url": "https://abc123.octoeverywhere.com",
        "api_key_set": True,
        "verify_tls": False,
    }


def test_setting_string_overrides_printers_file(sub, make_fakes):
    svc = sub("printers_service")
    fakes = make_fakes(
        printers=[{"name": "file-printer", "kind": "octoprint", "url": "http://octopi.local"}],
        settings={
            "printers": json.dumps(
                [
                    {
                        "name": "setting-printer",
                        "kind": "moonraker",
                        "url": "http://voron.local:7125",
                        "api_key": "",
                        "verify_tls": True,
                    }
                ]
            )
        },
    )
    services = fakes.to_services()
    rows = svc.load_printers(services)
    assert [row["name"] for row in rows] == ["setting-printer"]
    listed = svc.list_printers(services)
    assert listed["source"] == "setting" and listed["count"] == 1


def test_setting_accepts_a_list_value(sub, make_fakes):
    svc = sub("printers_service")
    fakes = make_fakes(
        settings={
            "printers": [
                {"name": "voron", "kind": "moonraker", "url": "http://voron.local:7125"}
            ]
        }
    )
    listed = svc.list_printers(fakes.to_services())
    assert listed["source"] == "setting"
    assert listed["printers"][0]["name"] == "voron"


def test_missing_configuration_lists_empty(sub, make_fakes):
    svc = sub("printers_service")
    services = make_fakes().to_services()
    assert svc.load_printers(services) == []
    assert svc.list_printers(services) == {"printers": [], "count": 0, "source": "none"}


def test_invalid_json_file_raises_config_error(sub, make_fakes):
    svc = sub("printers_service")
    fakes = make_fakes()
    _write_file(fakes, "{not json")
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.load_printers(fakes.to_services())
    assert excinfo.value.reason == "config"
    assert "printers.json is not valid JSON" in str(excinfo.value)


def test_invalid_setting_json_raises_config_error(sub, make_fakes):
    svc = sub("printers_service")
    services = make_fakes(settings={"printers": "{not json"}).to_services()
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.load_printers(services)
    assert excinfo.value.reason == "config"
    assert "setting 'printers' is not valid JSON" in str(excinfo.value)


@pytest.mark.parametrize(
    ("payload", "needle"),
    [
        ({"name": "not-a-list"}, "must be a JSON list"),
        ([{"name": "voron", "kind": "klipper", "url": "http://voron.local"}], "kind must be"),
        ([{"name": "", "kind": "moonraker", "url": "http://voron.local"}], "name must be"),
        ([{"name": "a", "kind": "moonraker", "url": "ftp://voron.local"}], "http:// or https://"),
        ([{"name": "a", "kind": "moonraker", "url": "http://user:pw@voron.local"}], "credentials"),
        ([{"name": "a", "kind": "moonraker", "url": "http://voron.local/#frag"}], "fragment"),
        ([{"name": "a", "kind": "moonraker", "url": "http://voron.local", "verify_tls": "yes"}], "verify_tls"),
        ([{"name": "a", "kind": "moonraker", "url": "http://voron.local", "api_key": 7}], "api_key"),
        (
            [
                {"name": "a", "kind": "moonraker", "url": "http://a.local"},
                {"name": "A", "kind": "moonraker", "url": "http://b.local"},
            ],
            "Duplicate printer name",
        ),
        (["not-an-object"], "must be an object"),
    ],
)
def test_invalid_printer_entries_are_rejected(sub, make_fakes, payload, needle):
    svc = sub("printers_service")
    fakes = make_fakes(printers=payload if isinstance(payload, list) else None)
    if not isinstance(payload, list):
        _write_file(fakes, payload)
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.load_printers(fakes.to_services())
    assert excinfo.value.reason == "config"
    assert needle in str(excinfo.value)


def test_resolve_printer_selection(sub, make_fakes, octoprint_printer, moonraker_printer):
    svc = sub("printers_service")
    services = make_fakes(printers=[octoprint_printer]).to_services()
    assert svc.resolve_printer(services)["name"] == "mk3"
    assert svc.resolve_printer(services, "MK3")["name"] == "mk3"
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.resolve_printer(services, "nope")
    assert excinfo.value.reason == "not_found" and "mk3" in str(excinfo.value)

    both = make_fakes(printers=[octoprint_printer, moonraker_printer]).to_services()
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.resolve_printer(both)
    assert excinfo.value.reason == "invalid_arguments"
    assert "mk3" in str(excinfo.value) and "voron" in str(excinfo.value)
    assert svc.resolve_printer(both, "voron")["kind"] == "moonraker"


def test_add_and_remove_printer_writes_private_file(sub, make_fakes):
    svc = sub("printers_service")
    fakes = make_fakes()
    services = fakes.to_services()
    added = svc.add_printer(
        services,
        name="mk3",
        kind="octoprint",
        url="https://abc999.octoeverywhere.com/",
        api_key="super-secret-key",
        verify_tls=False,
    )
    assert added["replaced"] is False and added["count"] == 1
    assert added["printer"] == {
        "name": "mk3",
        "kind": "octoprint",
        "url": "https://abc999.octoeverywhere.com",
        "api_key_set": True,
        "verify_tls": False,
    }
    assert "super-secret-key" not in json.dumps(added)
    path = Path(added["path"])
    assert path == Path(services.data_dir) / "printers.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored == [
        {
            "name": "mk3",
            "kind": "octoprint",
            "url": "https://abc999.octoeverywhere.com/",
            "api_key": "super-secret-key",
            "verify_tls": False,
        }
    ]

    replaced = svc.add_printer(
        services,
        name="MK3",
        kind="octoprint",
        url="http://octopi.local",
        api_key="other-key",
        verify_tls=True,
    )
    assert replaced["replaced"] is True and replaced["count"] == 1
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored[0]["name"] == "MK3" and stored[0]["api_key"] == "other-key"

    removed = svc.remove_printer(services, "mk3")
    assert removed["count"] == 0 and removed["removed"]["name"] == "MK3"
    assert json.loads(path.read_text(encoding="utf-8")) == []
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.remove_printer(services, "mk3")
    assert excinfo.value.reason == "not_found"


def test_add_and_remove_refuse_when_setting_overrides(sub, make_fakes):
    svc = sub("printers_service")
    services = make_fakes(
        settings={
            "printers": json.dumps(
                [{"name": "setting-one", "kind": "moonraker", "url": "http://voron.local:7125"}]
            )
        }
    ).to_services()
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.add_printer(services, name="mk3", kind="octoprint", url="http://octopi.local")
    assert excinfo.value.reason == "config"
    assert "setting 'printers' overrides printers.json" in str(excinfo.value)
    with pytest.raises(svc.PrinterError):
        svc.remove_printer(services, "setting-one")


@pytest.mark.parametrize(
    ("base", "path", "query", "expected"),
    [
        ("http://octopi.local", "/api/job", None, "http://octopi.local/api/job"),
        ("http://octopi.local/", "/api/job", None, "http://octopi.local/api/job"),
        (
            "https://abc123.octoeverywhere.com",
            "/api/files/local",
            {"recursive": "true"},
            "https://abc123.octoeverywhere.com/api/files/local?recursive=true",
        ),
        (
            "https://host.example/octoprint",
            "/api/files/local",
            None,
            "https://host.example/octoprint/api/files/local",
        ),
        (
            "https://abc123.octoeverywhere.com?token=s3cr3t",
            "/api/files/local",
            {"recursive": "true"},
            "https://abc123.octoeverywhere.com/api/files/local?token=s3cr3t&recursive=true",
        ),
        (
            "http://voron.local:7125",
            "/printer/objects/query",
            "webhooks&print_stats&extruder",
            "http://voron.local:7125/printer/objects/query?webhooks&print_stats&extruder",
        ),
        (
            "http://voron.local:7125/?token=abc",
            "/printer/print/start",
            {"filename": "calibration/flow tower.gcode"},
            "http://voron.local:7125/printer/print/start?token=abc&filename=calibration%2Fflow+tower.gcode",
        ),
    ],
)
def test_join_url_preserves_prefix_and_query(sub, base, path, query, expected):
    svc = sub("printers_service")
    assert svc.join_url(base, path, query) == expected


def test_public_url_hides_query_string(sub):
    svc = sub("printers_service")
    assert (
        svc.public_url("https://abc123.octoeverywhere.com/shared?token=secret")
        == "https://abc123.octoeverywhere.com/shared"
    )
    assert svc.public_url("http://voron.local:7125/") == "http://voron.local:7125"


def test_request_uses_api_key_header_and_timeout_setting(
    sub, make_fakes, make_http, octoprint_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http(
        [
            ("GET", "/api/job", 200, fixtures("octoprint_job_printing.json")),
            ("GET", "/api/printer", 200, fixtures("octoprint_printer_printing.json")),
        ]
    )
    services = make_fakes(
        http=fake, printers=[octoprint_printer], settings={"timeout_seconds": 7}
    ).to_services()
    info = svc.status(services)
    assert info["state"] == "printing"
    assert len(fake.calls) == 2
    for call in fake.calls:
        assert call["headers"]["X-Api-Key"] == "octo-key-for-tests"
        assert call["headers"]["User-Agent"].startswith("EvaPrinters/")
        assert call["timeout"] == 7.0
        assert call["method"] == "GET"


def test_request_without_api_key_omits_header(
    sub, make_fakes, make_http, moonraker_printer, fixtures
):
    svc = sub("printers_service")
    printer = {**moonraker_printer, "api_key": ""}
    fake = make_http(
        [
            ("GET", "/printer/info", 200, fixtures("moonraker_info_ready.json")),
            ("GET", "/printer/objects/query", 200, fixtures("moonraker_objects_printing.json")),
        ]
    )
    services = make_fakes(http=fake, printers=[printer]).to_services()
    assert svc.status(services)["state"] == "printing"
    assert all("X-Api-Key" not in call["headers"] for call in fake.calls)


def test_private_url_refusal_includes_allow_private_hint(
    sub, make_fakes, make_http, octoprint_printer
):
    svc = sub("printers_service")
    refusal = HttpError(
        "Blocked: URL is not public http(s), or resolves to a private or internal address",
        "refused",
    )
    fake = make_http([("GET", "/api/job", 0, refusal)])
    services = make_fakes(http=fake, printers=[octoprint_printer]).to_services()
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.status(services)
    message = str(excinfo.value)
    assert excinfo.value.reason == "refused"
    assert "security.allow_private_urls" in message
    assert "OctoEverywhere" in message
    assert "octo-key-for-tests" not in message


def test_verify_tls_false_https_uses_direct_request(
    sub, make_fakes, make_http, octoprint_printer, fixtures, monkeypatch
):
    svc = sub("printers_service")
    printer = {**octoprint_printer, "url": "https://octopi.local", "verify_tls": False}
    fake = make_http([])  # any SDK http call would raise AssertionError
    direct_calls = []

    def fake_direct(method, url, *, headers=None, body=None, timeout=15.0, verify_tls=True):
        direct_calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers or {}),
                "body": body,
                "timeout": timeout,
                "verify_tls": verify_tls,
            }
        )
        if url.endswith("/api/job"):
            payload = fixtures("octoprint_job_printing.json")
        elif url.endswith("/api/printer"):
            payload = fixtures("octoprint_printer_printing.json")
        else:  # pragma: no cover - unexpected URL
            raise AssertionError(url)
        return 200, {}, json.dumps(payload).encode()

    monkeypatch.setattr(svc.direct_http, "request", fake_direct)
    services = make_fakes(http=fake, printers=[printer]).to_services()
    info = svc.status(services)
    assert info["state"] == "printing" and info["url"] == "https://octopi.local"
    assert fake.calls == []
    assert [call["url"] for call in direct_calls] == [
        "https://octopi.local/api/job",
        "https://octopi.local/api/printer",
    ]
    for call in direct_calls:
        assert call["verify_tls"] is False
        assert call["headers"]["X-Api-Key"] == "octo-key-for-tests"
        assert call["timeout"] == 15.0


def test_verify_tls_false_http_still_uses_sdk_http(
    sub, make_fakes, make_http, octoprint_printer, fixtures, monkeypatch
):
    svc = sub("printers_service")
    printer = {**octoprint_printer, "verify_tls": False}  # http URL: no TLS involved
    fake = make_http(
        [
            ("GET", "/api/job", 200, fixtures("octoprint_job_printing.json")),
            ("GET", "/api/printer", 200, fixtures("octoprint_printer_printing.json")),
        ]
    )

    def fail_direct(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("direct transport must not be used for http://")

    monkeypatch.setattr(svc.direct_http, "request", fail_direct)
    services = make_fakes(http=fake, printers=[printer]).to_services()
    assert svc.status(services)["state"] == "printing"
    assert len(fake.calls) == 2


def test_verify_tls_false_honours_fetch_policy(
    sub, make_fakes, make_http, octoprint_printer, monkeypatch
):
    from hermes_sdk.testing import FakePolicy

    svc = sub("printers_service")
    printer = {**octoprint_printer, "url": "https://octopi.local", "verify_tls": False}
    fake = make_http([])

    def fail_direct(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("direct transport must not bypass policy")

    monkeypatch.setattr(svc.direct_http, "request", fail_direct)
    services = make_fakes(
        http=fake, printers=[printer], policy=FakePolicy(blocked_hosts={"octopi.local"})
    ).to_services()
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.status(services)
    assert excinfo.value.reason == "refused"
    assert "Blocked host: octopi.local" in str(excinfo.value)


def test_direct_request_refused_when_policy_check_fails(
    sub, make_fakes, make_http, octoprint_printer, monkeypatch
):
    from hermes_sdk.testing import FakePolicy

    svc = sub("printers_service")
    printer = {**octoprint_printer, "url": "https://octopi.local", "verify_tls": False}
    fake = make_http([])

    def fail_direct(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("direct transport must fail closed")

    def broken_check(url):
        raise RuntimeError("policy engine unavailable")

    policy = FakePolicy()
    monkeypatch.setattr(policy, "check_fetch", broken_check)
    monkeypatch.setattr(svc.direct_http, "request", fail_direct)
    services = make_fakes(http=fake, printers=[printer], policy=policy).to_services()
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.status(services)
    assert excinfo.value.reason == "refused"
    assert "network policy could not be checked" in str(excinfo.value)


def test_direct_request_failure_is_wrapped(
    sub, make_fakes, make_http, octoprint_printer, monkeypatch
):
    svc = sub("printers_service")
    printer = {**octoprint_printer, "url": "https://octopi.local", "verify_tls": False}
    fake = make_http([])

    def failing_direct(*args, **kwargs):
        raise svc.direct_http.DirectRequestError("direct request failed: URLError")

    monkeypatch.setattr(svc.direct_http, "request", failing_direct)
    services = make_fakes(http=fake, printers=[printer]).to_services()
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.status(services)
    message = str(excinfo.value)
    assert excinfo.value.reason == "network"
    assert "Could not reach printer 'mk3'" in message and "octopi.local" in message
    assert "octo-key-for-tests" not in message


def test_http_401_maps_to_auth_error(sub, make_fakes, make_http, octoprint_printer, fixtures):
    svc = sub("printers_service")
    fake = make_http([("GET", "/api/job", 401, fixtures("octoprint_error_invalid_key.json"))])
    services = make_fakes(http=fake, printers=[octoprint_printer]).to_services()
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.status(services)
    message = str(excinfo.value)
    assert excinfo.value.reason == "auth"
    assert "Authentication failed for printer 'mk3' (HTTP 401)" in message
    assert "api_key" in message
    assert "octo-key-for-tests" not in message


def test_error_detail_redacts_api_key(sub, make_fakes, make_http, octoprint_printer):
    svc = sub("printers_service")
    fake = make_http(
        [
            (
                "POST",
                "/api/job",
                409,
                {"error": "Printer is not operational for key octo-key-for-tests"},
            )
        ]
    )
    services = make_fakes(http=fake, printers=[octoprint_printer]).to_services()
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.pause(services)
    message = str(excinfo.value)
    assert excinfo.value.reason == "http"
    assert "HTTP 409" in message
    assert "octo-key-for-tests" not in message
    assert "[redacted]" in message
