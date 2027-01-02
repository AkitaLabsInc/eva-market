"""Offline tests: the plugin runs against an in-memory S3 REST endpoint.

The fake speaks the same wire shape the store expects — ListObjectsV2 XML
with continuation-token paging, PUT/GET/DELETE on objects, XML errors —
behind Eva's ``services.http`` interface, so the signer, the HTTP layer
and the transfer operations all execute for real. No network, no boto3,
no real credentials.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from xml.sax.saxutils import escape

import pytest

from hermes_sdk import CliResult, HttpResponse, ToolError
from hermes_sdk.commands import CliCommand, Skill
from hermes_sdk.testing import FakePolicy, FakeRedaction, FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from eva_s3_plugin.objstore import rules as rules_module
from eva_s3_plugin.objstore import settings as settings_module
from eva_s3_plugin.objstore import signing as signing_module
from eva_s3_plugin.objstore.errors import StoreFailure
from eva_s3_plugin.objstore.store import ObjectStore

ROOT = Path(__file__).resolve().parents[1]
plugin_module = sys.modules["eva_s3_plugin"]

ACCESS_KEY = "test-access-key"
SECRET_KEY = "test-secret-key-value"
SECRETS = {
    "S3_BACKUP_ENDPOINT": "https://s3.example.test",
    "S3_BACKUP_REGION": "us-east-1",
    "S3_BACKUP_BUCKET": "backups",
    "S3_BACKUP_ACCESS_KEY": "test-access-key",
    "S3_BACKUP_SECRET_KEY": "test-secret-key-value",
}
ENV_NAMES = (
    "S3_BACKUP_ENDPOINT",
    "S3_BACKUP_REGION",
    "S3_BACKUP_BUCKET",
    "S3_BACKUP_ACCESS_KEY",
    "S3_BACKUP_SECRET_KEY",
    "S3_BACKUP_RULES",
)
STAMP = "2024-01-02T03:04:05Z"


def _xml_error(status: int, code: str, message: str) -> HttpResponse:
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<Error><Code>{escape(code)}</Code><Message>{escape(message)}</Message></Error>"
    )
    return HttpResponse(status=status, headers={}, body=body.encode("utf-8"))


class FakeStoreHttp:
    """In-memory S3 endpoint behind the Eva HTTP-service request shape."""

    def __init__(self, *, page_size: int = 2) -> None:
        self.objects: dict[str, bytes] = {}
        self.puts: list[str] = []
        self.deletes: list[str] = []
        self.gets = 0
        self.list_tokens: list[str | None] = []
        self.list_buckets: list[str] = []
        self.requests: list[dict[str, object]] = []
        self.fail_put: Exception | None = None
        self.fail_list: Exception | None = None
        self.reject_conditional = False
        self.page_size = page_size

    def request(self, method, url, *, headers=None, json=None, content=None, auth=None, timeout=30.0):
        headers = dict(headers or {})
        self.requests.append(
            {"method": method, "url": url, "headers": headers, "content": content}
        )
        if method == "PUT" and self.fail_put is not None:
            raise self.fail_put
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        raw_path = unquote(parsed.path)
        rest = raw_path[1:] if raw_path.startswith("/") else raw_path
        bucket, _, key = rest.partition("/")

        if method == "GET" and query.get("list-type") == ["2"]:
            if self.fail_list is not None:
                raise self.fail_list
            prefix = query.get("prefix", [""])[0]
            token = query.get("continuation-token", [None])[0]
            self.list_tokens.append(token)
            self.list_buckets.append(bucket)
            keys = sorted(k for k in self.objects if k.startswith(prefix))
            start = int(token or 0)
            page = keys[start : start + self.page_size]
            end = start + len(page)
            contents = "".join(
                "<Contents>"
                f"<Key>{escape(k)}</Key><Size>{len(self.objects[k])}</Size>"
                f"<LastModified>{STAMP}</LastModified>"
                "</Contents>"
                for k in page
            )
            truncated = "true" if end < len(keys) else "false"
            following = (
                f"<NextContinuationToken>{end}</NextContinuationToken>" if end < len(keys) else ""
            )
            body = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                f"{contents}<IsTruncated>{truncated}</IsTruncated>{following}"
                "</ListBucketResult>"
            )
            return HttpResponse(status=200, headers={}, body=body.encode("utf-8"))

        if method == "PUT":
            if self.reject_conditional and "If-None-Match" in headers:
                return _xml_error(501, "NotImplemented", "conditional writes are not supported")
            if headers.get("If-None-Match") == "*" and key in self.objects:
                return _xml_error(412, "PreconditionFailed", "object already exists")
            self.objects[key] = bytes(content or b"")
            self.puts.append(key)
            return HttpResponse(status=200, headers={}, body=b"")

        if method == "GET":
            self.gets += 1
            if key not in self.objects:
                return _xml_error(404, "NoSuchKey", f"no such key: {key}")
            return HttpResponse(status=200, headers={}, body=self.objects[key])

        if method == "DELETE":
            self.deletes.append(key)
            self.objects.pop(key, None)
            return HttpResponse(status=204, headers={}, body=b"")

        raise AssertionError(f"unexpected request: {method} {url}")


@pytest.fixture(autouse=True)
def _clean_backup_env(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def store():
    return FakeStoreHttp()


def _host(tmp_path, store, *, secrets=None, policy=None, redaction=None):
    services = FakeServices(
        profile_home=tmp_path,
        secrets=SECRETS if secrets is None else secrets,
        policy=policy,
        redaction=redaction,
        http=store,
    )
    return TestHost(plugin_module.plugin, services=services, plugin_id="s3")


def _puts(store):
    return [r for r in store.requests if r["method"] == "PUT"]


# ── declarations and availability ─────────────────────────────────────────────

def test_plugin_declares_four_tools_cli_and_skill(plugin):
    assert [tool.name for tool in plugin.plugin.tools] == ["s3_push", "s3_pull", "s3_ls", "s3_rm"]
    assert all(tool.toolset == "s3" for tool in plugin.plugin.tools)
    cli = sorted(ext.name for ext in plugin.plugin.extensions if isinstance(ext, CliCommand))
    assert cli == ["s3", "s3 ls", "s3 pull", "s3 push", "s3 rm"]
    skills = [ext for ext in plugin.plugin.extensions if isinstance(ext, Skill)]
    assert [skill.name for skill in skills] == ["s3"]
    assert skills[0].resolve(ROOT) == (ROOT / "skills" / "s3" / "SKILL.md").resolve()


def test_tools_available_only_when_bucket_configured(tmp_path, store):
    with _host(tmp_path, store) as host:
        assert host.is_tool_available("s3_push") is True
    no_bucket = {k: v for k, v in SECRETS.items() if k != "S3_BACKUP_BUCKET"}
    with _host(tmp_path, store, secrets=no_bucket) as host:
        assert host.is_tool_available("s3_push") is False


def test_no_third_party_packages_are_needed(tmp_path, store, monkeypatch):
    store.objects["x/a"] = b"a"
    (tmp_path / "s3-backup.rules.yaml").write_text("r:\n  prefix: x/\n", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "boto3", None)
    monkeypatch.setitem(sys.modules, "yaml", None)
    with _host(tmp_path, store) as host:
        assert host.is_tool_available("s3_ls") is True
        out = host.call_tool("s3_ls", {"rule": "r"})
    assert out["keys"] == ["x/a"]


# ── signing ───────────────────────────────────────────────────────────────────

def test_signer_canonical_form_and_signature():
    payload_hash = hashlib.sha256(b"").hexdigest()
    signed = signing_module.sign_call(
        "GET",
        host="s3.example.test",
        raw_path="/backups/backup/a b",
        query=[("prefix", "backup/"), ("list-type", "2")],
        access_key=ACCESS_KEY,
        secret_key=SECRET_KEY,
        region="us-east-1",
        moment=datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
    )
    expected_canonical = (
        "GET\n"
        "/backups/backup/a%20b\n"
        "list-type=2&prefix=backup%2F\n"
        "host:s3.example.test\n"
        f"x-amz-content-sha256:{payload_hash}\n"
        "x-amz-date:20240102T030405Z\n"
        "\n"
        "host;x-amz-content-sha256;x-amz-date\n"
        f"{payload_hash}"
    )
    assert signed.canonical_request == expected_canonical

    string_to_sign = (
        "AWS4-HMAC-SHA256\n"
        "20240102T030405Z\n"
        "20240102/us-east-1/s3/aws4_request\n"
        + hashlib.sha256(expected_canonical.encode("utf-8")).hexdigest()
    )
    assert signed.string_to_sign == string_to_sign

    def mac(key: bytes, text: str) -> bytes:
        return hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()

    key = mac(("AWS4" + SECRET_KEY).encode("utf-8"), "20240102")
    key = mac(key, "us-east-1")
    key = mac(key, "s3")
    key = mac(key, "aws4_request")
    signature = hmac.new(key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    assert signed.headers["Authorization"].endswith(f"Signature={signature}")
    assert signed.headers["x-amz-date"] == "20240102T030405Z"
    assert signed.headers["x-amz-content-sha256"] == payload_hash


def test_signer_signature_covers_the_body():
    common = dict(
        host="s3.example.test",
        raw_path="/backups/k",
        access_key=ACCESS_KEY,
        secret_key=SECRET_KEY,
        region="us-east-1",
        moment=datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
    )
    first = signing_module.sign_call("PUT", body=b"one", **common)
    second = signing_module.sign_call("PUT", body=b"two", **common)
    assert first.headers["Authorization"] != second.headers["Authorization"]
    assert first.headers["x-amz-content-sha256"] == hashlib.sha256(b"one").hexdigest()


def test_store_surfaces_xml_errors_with_status_and_code(tmp_path, store):
    settings = settings_module.read_settings(
        FakeServices(profile_home=tmp_path, secrets=SECRETS, http=store).to_services()
    )
    client = ObjectStore(settings, store)
    with pytest.raises(StoreFailure) as caught:
        client.download("missing-key")
    assert caught.value.status == 404
    assert caught.value.code == "NoSuchKey"


# ── push / pull round trip ────────────────────────────────────────────────────

def test_push_pull_round_trip(tmp_path, store):
    tree = tmp_path / "tree"
    (tree / "nested").mkdir(parents=True)
    (tree / "a").write_bytes(b"alpha")
    (tree / "nested" / "b").write_bytes(b"beta")

    with _host(tmp_path, store) as host:
        pushed = host.call_tool("s3_push", {"local": str(tree), "remote": "backup"})
        assert pushed == {
            "ok": True, "operation": "push", "files": 2, "bytes": 9, "skipped": 0, "failed": [],
        }
        assert store.objects == {"backup/a": b"alpha", "backup/nested/b": b"beta"}

        put = _puts(store)[0]
        assert str(put["url"]).startswith("https://s3.example.test/backups/backup/a")
        authorization = put["headers"]["Authorization"]
        assert authorization.startswith(f"AWS4-HMAC-SHA256 Credential={ACCESS_KEY}/")
        assert "/us-east-1/s3/aws4_request" in authorization
        assert "host" in authorization and "x-amz-date" in authorization
        assert store.list_buckets and set(store.list_buckets) == {"backups"}

        destination = tmp_path / "restore"
        pulled = host.call_tool("s3_pull", {"remote": "backup", "local": str(destination)})
        assert pulled == {"ok": True, "operation": "pull", "files": 2, "bytes": 9}
        assert (destination / "nested" / "b").read_bytes() == b"beta"
        assert (destination / "a").read_bytes() == b"alpha"


def test_push_single_file_aliases_skip_and_force(tmp_path, store):
    file = tmp_path / "one.txt"
    file.write_bytes(b"one")
    with _host(tmp_path, store) as host:
        pushed = host.call_tool("s3_push", {"src": str(file), "dst": "one.txt"})
        assert pushed["files"] == 1 and pushed["bytes"] == 3
        assert store.objects == {"one.txt": b"one"}

        file.write_bytes(b"changed")
        skipped = host.call_tool("s3_push", {"local": str(file), "remote": "one.txt"})
        assert skipped["files"] == 0 and skipped["skipped"] == 1
        assert store.objects["one.txt"] == b"one"

        forced = host.call_tool("s3_push", {"local": str(file), "remote": "one.txt", "force": True})
        assert forced["files"] == 1
        assert store.objects["one.txt"] == b"changed"


def test_push_falls_back_when_store_rejects_conditional_put(tmp_path, store):
    store.reject_conditional = True
    file = tmp_path / "payload.bin"
    file.write_bytes(b"payload")
    with _host(tmp_path, store) as host:
        pushed = host.call_tool("s3_push", {"local": str(file), "remote": "cond/x"})
    assert pushed["ok"] is True and pushed["files"] == 1
    assert store.objects["cond/x"] == b"payload"


def test_push_respects_read_policy_and_reports_failure(tmp_path, store):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "allowed.txt").write_bytes(b"ok")
    (tree / "denied.txt").write_bytes(b"no")
    policy = FakePolicy(denied_reads={str(tree / "denied.txt")})
    with _host(tmp_path, store, policy=policy) as host:
        out = host.call_tool("s3_push", {"local": str(tree), "remote": "backup"})
    assert isinstance(out, ToolError)
    assert out.details["operation"] == "push"
    assert out.details["reason"] == "file_failed"
    assert out.details["files"] == 1 and out.details["bytes"] == 2
    assert out.details["failed"] == 1 and out.details["key"] == "backup/denied.txt"
    assert "backup/denied.txt" in out.message
    assert store.objects == {"backup/allowed.txt": b"ok"}


# ── pull safety ───────────────────────────────────────────────────────────────

def test_pull_refuses_traversal_absolute_and_symlink_escape(tmp_path, store):
    destination = tmp_path / "restore"
    destination.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (destination / "link").symlink_to(outside, target_is_directory=True)

    store.objects["evil/../escape"] = b"bad"
    with _host(tmp_path, store) as host:
        out = host.call_tool("s3_pull", {"remote": "evil", "local": str(destination)})
    assert isinstance(out, ToolError)
    assert "unsafe" in out.message.lower()
    assert out.details["reason"] == "unsafe"
    assert not (tmp_path / "escape").exists()

    store.objects.clear()
    store.objects["evil/link/pwn"] = b"bad"
    with _host(tmp_path, store) as host:
        out = host.call_tool("s3_pull", {"remote": "evil", "local": str(destination)})
    assert isinstance(out, ToolError) and out.details["reason"] == "unsafe"
    assert not (outside / "pwn").exists()

    store.objects.clear()
    store.objects["/abs/path"] = b"bad"
    with _host(tmp_path, store) as host:
        out = host.call_tool("s3_pull", {"remote": "/abs/path", "local": str(destination)})
    assert isinstance(out, ToolError) and out.details["reason"] == "unsafe"


def test_pull_checks_write_policy_before_writing_anything(tmp_path, store):
    store.objects.update({"backup/a": b"a", "backup/b": b"b"})
    destination = tmp_path / "restore"
    policy = FakePolicy(denied_writes={str(destination / "b")})
    with _host(tmp_path, store, policy=policy) as host:
        out = host.call_tool("s3_pull", {"remote": "backup", "local": str(destination)})
    assert isinstance(out, ToolError)
    assert out.details["reason"] == "policy_refused"
    assert "Write denied" in out.message
    assert not (destination / "a").exists()
    assert not (destination / "b").exists()


def test_pull_prefix_ignores_lookalike_keys(tmp_path, store):
    store.objects.update({"backup/a": b"a", "backup2/b": b"b"})
    destination = tmp_path / "restore"
    with _host(tmp_path, store) as host:
        out = host.call_tool("s3_pull", {"src": "backup", "dst": str(destination)})
    assert out == {"ok": True, "operation": "pull", "files": 1, "bytes": 1}
    assert [p.name for p in destination.iterdir()] == ["a"]


# ── listing and rules ─────────────────────────────────────────────────────────

def test_list_pages_through_continuation_tokens(tmp_path, store):
    for i in range(5):
        store.objects[f"backup/{i}"] = bytes([65 + i]) * (i + 1)
    with _host(tmp_path, store) as host:
        out = host.call_tool("s3_ls", {"prefix": "backup/"})
    assert out["ok"] is True and out["operation"] == "ls"
    assert out["keys"] == [f"backup/{i}" for i in range(5)]
    assert [item["size"] for item in out["objects"]] == [1, 2, 3, 4, 5]
    assert out["objects"][0]["last_modified"] == "2024-01-02T03:04:05+00:00"
    assert store.list_tokens == [None, "2", "4"]
    assert store.gets == 0


def test_ls_uses_default_and_override_rules_files(tmp_path, store):
    store.objects.update({"snaps/latest/a": b"a", "custom/b": b"b"})
    (tmp_path / "s3-backup.rules.yaml").write_text(
        "snapshots:\n  prefix: snaps/latest\n", encoding="utf-8"
    )
    with _host(tmp_path, store) as host:
        out = host.call_tool("s3_ls", {"rule": "snapshots"})
    assert out["keys"] == ["snaps/latest/a"]

    custom = tmp_path / "custom-rules.yaml"
    custom.write_text("custom:\n  prefix: custom/\n", encoding="utf-8")
    with _host(tmp_path, store, secrets={**SECRETS, "S3_BACKUP_RULES": str(custom)}) as host:
        out = host.call_tool("s3_ls", {"rule": "custom"})
    assert out["keys"] == ["custom/b"]


def test_rules_render_templates_and_top_level_wrapper(tmp_path):
    path = tmp_path / "rules.yaml"
    path.write_text(
        "run-output:\n  prefix: backups/{date}/{year}/{month}/{day}/{ts}\n  source: ~/reports\n",
        encoding="utf-8",
    )
    fixed = datetime(2024, 2, 3, 4, 5, 6, tzinfo=timezone.utc)
    expected = {
        "local": os.path.expanduser("~/reports"),
        "remote": "backups/2024-02-03/2024/02/03/2024-02-03T04:05:06+00:00",
    }
    assert rules_module.expand_rule("run-output", "push", path, fixed) == expected
    assert rules_module.expand_rule("run-output", "pull", path, fixed) == expected

    wrapped = tmp_path / "wrapped.yaml"
    wrapped.write_text("rules:\n  named:\n    prefix: wrapped/out\n", encoding="utf-8")
    assert rules_module.expand_rule("named", "ls", wrapped)["remote"] == "wrapped/out"


def test_rules_reject_bad_templates_and_unsafe_paths(tmp_path):
    path = tmp_path / "rules.yaml"

    path.write_text("bad:\n  prefix: backups/{nope}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown template"):
        rules_module.load_rule_book(path)

    path.write_text("bad:\n  prefix: backups/{date:>10}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported formatting"):
        rules_module.load_rule_book(path)

    path.write_text("bad:\n  prefix: /absolute\n", encoding="utf-8")
    with pytest.raises(ValueError, match="must be relative"):
        rules_module.load_rule_book(path)

    path.write_text("bad:\n  prefix: backups/../escape\n", encoding="utf-8")
    with pytest.raises(ValueError, match="must not contain"):
        rules_module.load_rule_book(path)

    path.write_text("ok:\n  prefix: good/\n", encoding="utf-8")
    with pytest.raises(KeyError, match="not found"):
        rules_module.expand_rule("missing", "push", path)

    with pytest.raises(RuntimeError, match="not found"):
        rules_module.load_rule_book(tmp_path / "missing.yaml")


# ── rm ────────────────────────────────────────────────────────────────────────

def test_rm_guards_and_deletes(tmp_path, store):
    store.objects.update({"old/a": b"a", "old/b": b"bb", "one.txt": b"one"})
    with _host(tmp_path, store) as host:
        out = host.call_tool("s3_rm", {"key": "one.txt"})
        assert isinstance(out, ToolError)
        assert out.details["reason"] == "confirmation_required"

        out = host.call_tool("s3_rm", {"key": "one.txt", "prefix": "old", "confirm": True})
        assert isinstance(out, ToolError) and out.details["reason"] == "invalid_argument"

        out = host.call_tool("s3_rm", {"prefix": "old", "confirm": True})
        assert isinstance(out, ToolError) and out.details["reason"] == "unsafe"

        out = host.call_tool("s3_rm", {"key": "old", "confirm": True})
        assert isinstance(out, ToolError) and out.details["reason"] == "unsafe"
        assert store.deletes == []

        out = host.call_tool("s3_rm", {"prefix": "old", "confirm": True, "recursive": True})
        assert out == {"ok": True, "operation": "rm", "files": 2, "deleted": 2}
        assert "old/a" not in store.objects and "old/b" not in store.objects
        assert "one.txt" in store.objects

        out = host.call_tool("s3_rm", {"key": "one.txt", "confirm": True})
        assert out == {"ok": True, "operation": "rm", "files": 1, "deleted": 1}
        assert "one.txt" not in store.objects


# ── configuration and redaction ───────────────────────────────────────────────

def test_missing_credentials_and_bucket_are_clear_tool_errors(tmp_path, store):
    bucket_only = {"S3_BACKUP_BUCKET": "backups"}
    with _host(tmp_path, store, secrets=bucket_only) as host:
        out = host.call_tool("s3_ls", {"prefix": "backup/"})
    assert isinstance(out, ToolError)
    assert out.details["operation"] == "ls"
    assert out.details["reason"] == "configuration"
    assert "S3_BACKUP_ACCESS_KEY" in out.message
    assert "S3_BACKUP_SECRET_KEY" in out.message
    assert "S3_BACKUP_BUCKET" not in out.message

    credentials_only = {k: v for k, v in SECRETS.items() if k != "S3_BACKUP_BUCKET"}
    with _host(tmp_path, store, secrets=credentials_only) as host:
        out = host.call_tool("s3_push", {"local": str(tmp_path), "remote": "x"})
    assert isinstance(out, ToolError)
    assert out.details["reason"] == "configuration"
    assert "S3_BACKUP_BUCKET" in out.message


def test_settings_do_not_require_endpoint_or_region():
    settings = settings_module.StoreSettings(
        endpoint=None,
        region=None,
        bucket="backups",
        access_key=ACCESS_KEY,
        secret_key=SECRET_KEY,
        rules_path="/tmp/rules.yaml",
    )
    assert settings.ready is True
    assert settings.absent() == []
    assert settings.has_keys is True
    assert settings.signing_region == "us-east-1"


def test_settings_read_env_and_secrets_win(tmp_path, store, monkeypatch):
    monkeypatch.setenv("S3_BACKUP_ENDPOINT", "https://env.example.test")
    monkeypatch.setenv("S3_BACKUP_REGION", "eu-west-1")
    monkeypatch.setenv("S3_BACKUP_BUCKET", "env-bucket")
    monkeypatch.setenv("S3_BACKUP_ACCESS_KEY", "env-access")
    monkeypatch.setenv("S3_BACKUP_SECRET_KEY", "env-secret-value")
    store.objects["k"] = b"v"

    with _host(tmp_path, store, secrets={}) as host:
        out = host.call_tool("s3_ls", {"prefix": "k"})
    assert out["keys"] == ["k"]
    assert store.list_buckets[0] == "env-bucket"
    first = store.requests[0]
    assert str(first["url"]).startswith("https://env.example.test/env-bucket?")
    assert "Credential=env-access/" in first["headers"]["Authorization"]
    assert "/eu-west-1/s3/aws4_request" in first["headers"]["Authorization"]

    store.requests.clear()
    store.list_buckets.clear()
    with _host(tmp_path, store) as host:
        out = host.call_tool("s3_ls", {"prefix": "k"})
    assert out["keys"] == ["k"]
    assert store.list_buckets[0] == "backups"
    assert f"Credential={ACCESS_KEY}/" in store.requests[0]["headers"]["Authorization"]


def test_errors_are_redacted(tmp_path, store):
    extra_secret = "opaque-token-123456"
    store.fail_put = RuntimeError(f"put denied for {ACCESS_KEY} / {SECRET_KEY} / {extra_secret}")
    file = tmp_path / "secret.txt"
    file.write_bytes(b"x")
    redaction = FakeRedaction(secrets=[extra_secret])
    with _host(tmp_path, store, redaction=redaction) as host:
        pushed = host.call_tool("s3_push", {"local": str(file), "remote": "x"})
    assert isinstance(pushed, ToolError)
    assert pushed.details["reason"] == "file_failed"
    assert pushed.details["files"] == 0 and pushed.details["failed"] == 1
    text = pushed.message + json.dumps(dict(pushed.details))
    assert ACCESS_KEY not in text
    assert SECRET_KEY not in text
    assert extra_secret not in text
    assert "[REDACTED]" in text

    store.fail_put = None
    store.fail_list = RuntimeError(f"list failed with {SECRET_KEY} and {extra_secret}")
    with _host(tmp_path, store, redaction=redaction) as host:
        out = host.call_tool("s3_ls", {"prefix": "x/"})
    assert isinstance(out, ToolError)
    assert SECRET_KEY not in out.message
    assert ACCESS_KEY not in out.message
    assert extra_secret not in out.message
    assert "[REDACTED]" in out.message


# ── CLI and argument validation ───────────────────────────────────────────────

def test_cli_round_trip_and_flags(tmp_path, store):
    file = tmp_path / "cli.txt"
    file.write_bytes(b"cli-data")
    (tmp_path / "s3-backup.rules.yaml").write_text(
        "out:\n  prefix: rules/out\n", encoding="utf-8"
    )
    with _host(tmp_path, store) as host:
        root = host.run_command("s3", [])
        assert isinstance(root, CliResult) and root.status == 0 and "push" in root.text

        pushed = host.run_command("s3 push", [str(file), "cli/one.txt"])
        assert isinstance(pushed, CliResult) and pushed.status == 0
        assert json.loads(pushed.text)["files"] == 1

        listed = host.run_command("s3 ls", ["cli/"])
        assert listed.status == 0
        assert json.loads(listed.text)["keys"] == ["cli/one.txt"]

        destination = tmp_path / "pulled"
        pulled = host.run_command("s3 pull", ["cli/one.txt", str(destination)])
        assert pulled.status == 0
        assert (destination / "one.txt").read_bytes() == b"cli-data"

        flagged = host.run_command("s3 push", ["--local", str(file), "--remote", "flags/x.txt"])
        assert flagged.status == 0
        assert store.objects["flags/x.txt"] == b"cli-data"

        ruled = host.run_command("s3 push", ["--local", str(file), "--rule", "out"])
        assert ruled.status == 0
        assert store.objects["rules/out"] == b"cli-data"

        refused = host.run_command("s3 rm", ["cli/one.txt"])
        assert refused.status == 1
        body = json.loads(refused.text)
        assert body["ok"] is False and body["reason"] == "confirmation_required"

        deleted = host.run_command("s3 rm", ["cli/one.txt", "--confirm"])
        assert deleted.status == 0
        assert "cli/one.txt" not in store.objects

        recursive = host.run_command("s3 rm", ["rules/out", "--confirm", "--recursive"])
        assert recursive.status == 0
        assert "rules/out" not in store.objects


def test_tool_arguments_are_validated(tmp_path, store):
    with _host(tmp_path, store) as host:
        with pytest.raises(ArgumentError):
            host.call_tool("s3_rm", {"confirm": "yes"})
        with pytest.raises(ArgumentError):
            host.call_tool("s3_ls", {"prefix": "x", "bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("s3_push", {"local": ""})


def test_missing_arguments_sources_and_rules_are_tool_errors(tmp_path, store):
    with _host(tmp_path, store) as host:
        out = host.call_tool("s3_push", {})
        assert isinstance(out, ToolError) and out.details["reason"] == "invalid_argument"

        out = host.call_tool("s3_push", {"local": str(tmp_path / "nope"), "remote": "x"})
        assert isinstance(out, ToolError) and out.details["reason"] == "not_found"

        out = host.call_tool("s3_ls", {})
        assert isinstance(out, ToolError) and out.details["reason"] == "invalid_argument"

        out = host.call_tool("s3_rm", {})
        assert isinstance(out, ToolError) and out.details["reason"] == "invalid_argument"

        (tmp_path / "s3-backup.rules.yaml").write_text("x:\n  prefix: y/\n", encoding="utf-8")
        out = host.call_tool("s3_ls", {"rule": "nope"})
        assert isinstance(out, ToolError)
        assert out.details["reason"] == "rule_not_found"
        assert "not found" in out.message
