"""Offline tests for the S3 plugin (hermes_sdk TestHost + fake boto3 client)."""

from __future__ import annotations

import io
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import boto3
import pytest

from hermes_sdk import CliResult, ToolError
from hermes_sdk.commands import CliCommand, Skill
from hermes_sdk.testing import FakePolicy, FakeRedaction, FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from eva_s3_plugin.s3_backup import config as config_module
from eva_s3_plugin.s3_backup import rules as rules_module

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


class FakeS3:
    """In-memory stand-in for a boto3 S3 client (same keyword-only call shape)."""

    def __init__(self, *, page_size: int = 2) -> None:
        self.objects: dict[str, bytes] = {}
        self.last_modified: dict[str, datetime] = {}
        self.puts: list[str] = []
        self.deletes: list[str] = []
        self.gets = 0
        self.list_calls: list[dict[str, object]] = []
        self.client_calls: list[tuple[str, dict[str, object]]] = []
        self.fail_put: Exception | None = None
        self.fail_get: Exception | None = None
        self.fail_list: Exception | None = None
        self.reject_conditional = False
        self.page_size = page_size

    def put_object(self, *, Bucket, Key, Body, IfNoneMatch=None):
        if self.fail_put is not None:
            raise self.fail_put
        if self.reject_conditional and IfNoneMatch is not None:
            raise RuntimeError("conditional writes are not supported by this store")
        if IfNoneMatch == "*" and Key in self.objects:
            raise RuntimeError("precondition failed")
        data = Body.read() if hasattr(Body, "read") else bytes(Body)
        self.objects[Key] = data
        self.puts.append(Key)

    def get_object(self, *, Bucket, Key):
        self.gets += 1
        if self.fail_get is not None:
            raise self.fail_get
        if Key not in self.objects:
            raise KeyError(Key)
        return {"Body": io.BytesIO(self.objects[Key])}

    def list_objects_v2(self, *, Bucket, Prefix, ContinuationToken=None):
        if self.fail_list is not None:
            raise self.fail_list
        self.list_calls.append({"Bucket": Bucket, "Prefix": Prefix, "ContinuationToken": ContinuationToken})
        keys = sorted(key for key in self.objects if key.startswith(Prefix))
        start = int(ContinuationToken or 0)
        page = keys[start : start + self.page_size]
        end = start + len(page)
        contents = [
            {
                "Key": key,
                "Size": len(self.objects[key]),
                "LastModified": self.last_modified.get(
                    key, datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
                ),
            }
            for key in page
        ]
        result: dict[str, object] = {
            "Contents": contents,
            "IsTruncated": end < len(keys),
        }
        if end < len(keys):
            result["NextContinuationToken"] = str(end)
        return result

    def delete_object(self, *, Bucket, Key):
        self.deletes.append(Key)
        self.objects.pop(Key, None)


@pytest.fixture(autouse=True)
def _clean_backup_env(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def fake_s3(monkeypatch):
    fake = FakeS3()

    def factory(service_name, **kwargs):
        fake.client_calls.append((service_name, kwargs))
        return fake

    monkeypatch.setattr(boto3, "client", factory)
    return fake


def _host(tmp_path, *, secrets=None, policy=None, redaction=None):
    services = FakeServices(
        profile_home=tmp_path,
        secrets=SECRETS if secrets is None else secrets,
        policy=policy,
        redaction=redaction,
    )
    return TestHost(plugin_module.plugin, services=services, plugin_id="s3")


# ── declarations and availability ─────────────────────────────────────────────

def test_plugin_declares_four_tools_cli_and_skill(plugin):
    assert [tool.name for tool in plugin.plugin.tools] == ["s3_push", "s3_pull", "s3_ls", "s3_rm"]
    assert all(tool.toolset == "s3" for tool in plugin.plugin.tools)
    cli = sorted(ext.name for ext in plugin.plugin.extensions if isinstance(ext, CliCommand))
    assert cli == ["s3", "s3 ls", "s3 pull", "s3 push", "s3 rm"]
    skills = [ext for ext in plugin.plugin.extensions if isinstance(ext, Skill)]
    assert [skill.name for skill in skills] == ["s3"]
    assert skills[0].resolve(ROOT) == (ROOT / "skills" / "s3" / "SKILL.md").resolve()


def test_tools_available_only_with_bucket_and_boto3(tmp_path, monkeypatch):
    with TestHost(plugin_module.plugin, services=FakeServices(profile_home=tmp_path, secrets=SECRETS), plugin_id="s3") as host:
        assert host.is_tool_available("s3_push") is True
    no_bucket = {k: v for k, v in SECRETS.items() if k != "S3_BACKUP_BUCKET"}
    with TestHost(plugin_module.plugin, services=FakeServices(profile_home=tmp_path, secrets=no_bucket), plugin_id="s3") as host:
        assert host.is_tool_available("s3_push") is False
    monkeypatch.setitem(sys.modules, "boto3", None)
    with TestHost(plugin_module.plugin, services=FakeServices(profile_home=tmp_path, secrets=SECRETS), plugin_id="s3") as host:
        assert host.is_tool_available("s3_push") is False


# ── push / pull round trip ────────────────────────────────────────────────────

def test_push_pull_round_trip(tmp_path, fake_s3):
    tree = tmp_path / "tree"
    (tree / "nested").mkdir(parents=True)
    (tree / "a").write_bytes(b"alpha")
    (tree / "nested" / "b").write_bytes(b"beta")

    with _host(tmp_path) as host:
        pushed = host.call_tool("s3_push", {"local": str(tree), "remote": "backup"})
        assert pushed == {
            "ok": True, "operation": "push", "files": 2, "bytes": 9, "skipped": 0, "failed": [],
        }
        assert fake_s3.objects == {"backup/a": b"alpha", "backup/nested/b": b"beta"}
        assert fake_s3.client_calls[0] == (
            "s3",
            {
                "aws_access_key_id": ACCESS_KEY,
                "aws_secret_access_key": SECRET_KEY,
                "endpoint_url": "https://s3.example.test",
                "region_name": "us-east-1",
            },
        )

        destination = tmp_path / "restore"
        pulled = host.call_tool("s3_pull", {"remote": "backup", "local": str(destination)})
        assert pulled == {"ok": True, "operation": "pull", "files": 2, "bytes": 9}
        assert (destination / "nested" / "b").read_bytes() == b"beta"
        assert (destination / "a").read_bytes() == b"alpha"


def test_push_single_file_aliases_skip_and_force(tmp_path, fake_s3):
    file = tmp_path / "one.txt"
    file.write_bytes(b"one")
    with _host(tmp_path) as host:
        pushed = host.call_tool("s3_push", {"src": str(file), "dst": "one.txt"})
        assert pushed["files"] == 1 and pushed["bytes"] == 3
        assert fake_s3.objects == {"one.txt": b"one"}

        file.write_bytes(b"changed")
        skipped = host.call_tool("s3_push", {"local": str(file), "remote": "one.txt"})
        assert skipped["files"] == 0 and skipped["skipped"] == 1
        assert fake_s3.objects["one.txt"] == b"one"

        forced = host.call_tool("s3_push", {"local": str(file), "remote": "one.txt", "force": True})
        assert forced["files"] == 1
        assert fake_s3.objects["one.txt"] == b"changed"


def test_push_falls_back_when_store_rejects_conditional_put(tmp_path, fake_s3):
    fake_s3.reject_conditional = True
    file = tmp_path / "payload.bin"
    file.write_bytes(b"payload")
    with _host(tmp_path) as host:
        pushed = host.call_tool("s3_push", {"local": str(file), "remote": "cond/x"})
    assert pushed["ok"] is True and pushed["files"] == 1
    assert fake_s3.objects["cond/x"] == b"payload"


def test_push_respects_read_policy_and_reports_failure(tmp_path, fake_s3):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "allowed.txt").write_bytes(b"ok")
    (tree / "denied.txt").write_bytes(b"no")
    policy = FakePolicy(denied_reads={str(tree / "denied.txt")})
    with _host(tmp_path, policy=policy) as host:
        out = host.call_tool("s3_push", {"local": str(tree), "remote": "backup"})
    assert isinstance(out, ToolError)
    assert out.details["operation"] == "push"
    assert out.details["reason"] == "file_failed"
    assert out.details["files"] == 1 and out.details["bytes"] == 2
    assert out.details["failed"] == 1 and out.details["key"] == "backup/denied.txt"
    assert "backup/denied.txt" in out.message
    assert fake_s3.objects == {"backup/allowed.txt": b"ok"}


# ── pull safety ───────────────────────────────────────────────────────────────

def test_pull_refuses_traversal_absolute_and_symlink_escape(tmp_path, fake_s3):
    destination = tmp_path / "restore"
    destination.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (destination / "link").symlink_to(outside, target_is_directory=True)

    fake_s3.objects["evil/../escape"] = b"bad"
    with _host(tmp_path) as host:
        out = host.call_tool("s3_pull", {"remote": "evil", "local": str(destination)})
    assert isinstance(out, ToolError)
    assert "unsafe" in out.message.lower()
    assert out.details["reason"] == "unsafe"
    assert not (tmp_path / "escape").exists()

    fake_s3.objects.clear()
    fake_s3.objects["evil/link/pwn"] = b"bad"
    with _host(tmp_path) as host:
        out = host.call_tool("s3_pull", {"remote": "evil", "local": str(destination)})
    assert isinstance(out, ToolError) and out.details["reason"] == "unsafe"
    assert not (outside / "pwn").exists()

    fake_s3.objects.clear()
    fake_s3.objects["/abs/path"] = b"bad"
    with _host(tmp_path) as host:
        out = host.call_tool("s3_pull", {"remote": "/abs/path", "local": str(destination)})
    assert isinstance(out, ToolError) and out.details["reason"] == "unsafe"


def test_pull_checks_write_policy_before_writing_anything(tmp_path, fake_s3):
    fake_s3.objects.update({"backup/a": b"a", "backup/b": b"b"})
    destination = tmp_path / "restore"
    policy = FakePolicy(denied_writes={str(destination / "b")})
    with _host(tmp_path, policy=policy) as host:
        out = host.call_tool("s3_pull", {"remote": "backup", "local": str(destination)})
    assert isinstance(out, ToolError)
    assert out.details["reason"] == "policy_refused"
    assert "Write denied" in out.message
    assert not (destination / "a").exists()
    assert not (destination / "b").exists()


def test_pull_prefix_ignores_lookalike_keys(tmp_path, fake_s3):
    fake_s3.objects.update({"backup/a": b"a", "backup2/b": b"b"})
    destination = tmp_path / "restore"
    with _host(tmp_path) as host:
        out = host.call_tool("s3_pull", {"src": "backup", "dst": str(destination)})
    assert out == {"ok": True, "operation": "pull", "files": 1, "bytes": 1}
    assert [p.name for p in destination.iterdir()] == ["a"]


# ── listing and rules ─────────────────────────────────────────────────────────

def test_list_pages_through_continuation_tokens(tmp_path, fake_s3):
    for i in range(5):
        fake_s3.objects[f"backup/{i}"] = bytes([65 + i]) * (i + 1)
    with _host(tmp_path) as host:
        out = host.call_tool("s3_ls", {"prefix": "backup/"})
    assert out["ok"] is True and out["operation"] == "ls"
    assert out["keys"] == [f"backup/{i}" for i in range(5)]
    assert [item["size"] for item in out["objects"]] == [1, 2, 3, 4, 5]
    assert out["objects"][0]["last_modified"] == "2024-01-02T03:04:05+00:00"
    assert [call["ContinuationToken"] for call in fake_s3.list_calls] == [None, "2", "4"]
    assert fake_s3.gets == 0


def test_ls_uses_default_and_override_rules_files(tmp_path, fake_s3):
    fake_s3.objects.update({"snaps/latest/a": b"a", "custom/b": b"b"})
    (tmp_path / "s3-backup.rules.yaml").write_text(
        "snapshots:\n  prefix: snaps/latest\n", encoding="utf-8"
    )
    with _host(tmp_path) as host:
        out = host.call_tool("s3_ls", {"rule": "snapshots"})
    assert out["keys"] == ["snaps/latest/a"]

    custom = tmp_path / "custom-rules.yaml"
    custom.write_text("custom:\n  prefix: custom/\n", encoding="utf-8")
    with _host(tmp_path, secrets={**SECRETS, "S3_BACKUP_RULES": str(custom)}) as host:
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
    assert rules_module.resolve("run-output", "push", path, fixed) == expected
    assert rules_module.resolve("run-output", "pull", path, fixed) == expected

    wrapped = tmp_path / "wrapped.yaml"
    wrapped.write_text("rules:\n  named:\n    prefix: wrapped/out\n", encoding="utf-8")
    assert rules_module.resolve("named", "ls", wrapped)["remote"] == "wrapped/out"


def test_rules_reject_bad_templates_and_unsafe_paths(tmp_path):
    path = tmp_path / "rules.yaml"

    path.write_text("bad:\n  prefix: backups/{nope}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown template"):
        rules_module.load_rules(path)

    path.write_text("bad:\n  prefix: backups/{date:>10}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported formatting"):
        rules_module.load_rules(path)

    path.write_text("bad:\n  prefix: /absolute\n", encoding="utf-8")
    with pytest.raises(ValueError, match="must be relative"):
        rules_module.load_rules(path)

    path.write_text("bad:\n  prefix: backups/../escape\n", encoding="utf-8")
    with pytest.raises(ValueError, match="must not contain"):
        rules_module.load_rules(path)

    path.write_text("ok:\n  prefix: good/\n", encoding="utf-8")
    with pytest.raises(KeyError, match="not found"):
        rules_module.resolve("missing", "push", path)

    with pytest.raises(RuntimeError, match="not found"):
        rules_module.load_rules(tmp_path / "missing.yaml")


# ── rm ────────────────────────────────────────────────────────────────────────

def test_rm_guards_and_deletes(tmp_path, fake_s3):
    fake_s3.objects.update({"old/a": b"a", "old/b": b"bb", "one.txt": b"one"})
    with _host(tmp_path) as host:
        out = host.call_tool("s3_rm", {"key": "one.txt"})
        assert isinstance(out, ToolError)
        assert out.details["reason"] == "confirmation_required"

        out = host.call_tool("s3_rm", {"key": "one.txt", "prefix": "old", "confirm": True})
        assert isinstance(out, ToolError) and out.details["reason"] == "invalid_argument"

        out = host.call_tool("s3_rm", {"prefix": "old", "confirm": True})
        assert isinstance(out, ToolError) and out.details["reason"] == "unsafe"

        out = host.call_tool("s3_rm", {"key": "old", "confirm": True})
        assert isinstance(out, ToolError) and out.details["reason"] == "unsafe"
        assert fake_s3.deletes == []

        out = host.call_tool("s3_rm", {"prefix": "old", "confirm": True, "recursive": True})
        assert out == {"ok": True, "operation": "rm", "files": 2, "deleted": 2}
        assert "old/a" not in fake_s3.objects and "old/b" not in fake_s3.objects
        assert "one.txt" in fake_s3.objects

        out = host.call_tool("s3_rm", {"key": "one.txt", "confirm": True})
        assert out == {"ok": True, "operation": "rm", "files": 1, "deleted": 1}
        assert "one.txt" not in fake_s3.objects


# ── configuration, dependencies, redaction ────────────────────────────────────

def test_missing_credentials_and_bucket_are_clear_tool_errors(tmp_path, fake_s3):
    bucket_only = {"S3_BACKUP_BUCKET": "backups"}
    with _host(tmp_path, secrets=bucket_only) as host:
        out = host.call_tool("s3_ls", {"prefix": "backup/"})
    assert isinstance(out, ToolError)
    assert out.details["operation"] == "ls"
    assert out.details["reason"] == "configuration"
    assert "S3_BACKUP_ACCESS_KEY" in out.message
    assert "S3_BACKUP_SECRET_KEY" in out.message
    assert "S3_BACKUP_BUCKET" not in out.message

    credentials_only = {k: v for k, v in SECRETS.items() if k != "S3_BACKUP_BUCKET"}
    with _host(tmp_path, secrets=credentials_only) as host:
        out = host.call_tool("s3_push", {"local": str(tmp_path), "remote": "x"})
    assert isinstance(out, ToolError)
    assert out.details["reason"] == "configuration"
    assert "S3_BACKUP_BUCKET" in out.message


def test_config_does_not_require_endpoint_or_region():
    cfg = config_module.Config(
        endpoint=None,
        region=None,
        bucket="backups",
        access_key=ACCESS_KEY,
        secret_key=SECRET_KEY,
        rules_path="/tmp/rules.yaml",
    )
    assert cfg.is_usable is True
    assert cfg.missing_storage_values() == []
    assert cfg.has_credentials is True


def test_config_reads_env_and_secrets_win(tmp_path, fake_s3, monkeypatch):
    monkeypatch.setenv("S3_BACKUP_ENDPOINT", "https://env.example.test")
    monkeypatch.setenv("S3_BACKUP_REGION", "eu-west-1")
    monkeypatch.setenv("S3_BACKUP_BUCKET", "env-bucket")
    monkeypatch.setenv("S3_BACKUP_ACCESS_KEY", "env-access")
    monkeypatch.setenv("S3_BACKUP_SECRET_KEY", "env-secret-value")
    fake_s3.objects["k"] = b"v"

    with _host(tmp_path, secrets={}) as host:
        out = host.call_tool("s3_ls", {"prefix": "k"})
    assert out["keys"] == ["k"]
    assert fake_s3.list_calls[0]["Bucket"] == "env-bucket"
    assert fake_s3.client_calls[0][1] == {
        "aws_access_key_id": "env-access",
        "aws_secret_access_key": "env-secret-value",
        "endpoint_url": "https://env.example.test",
        "region_name": "eu-west-1",
    }

    fake_s3.list_calls.clear()
    fake_s3.client_calls.clear()
    with _host(tmp_path) as host:
        out = host.call_tool("s3_ls", {"prefix": "k"})
    assert out["keys"] == ["k"]
    assert fake_s3.list_calls[0]["Bucket"] == "backups"
    assert fake_s3.client_calls[0][1]["aws_access_key_id"] == ACCESS_KEY


def test_missing_boto3_and_pyyaml_are_clear_tool_errors(tmp_path, monkeypatch):
    (tmp_path / "s3-backup.rules.yaml").write_text("r:\n  prefix: x/\n", encoding="utf-8")

    monkeypatch.setitem(sys.modules, "boto3", None)
    with _host(tmp_path) as host:
        out = host.call_tool("s3_ls", {"prefix": "backup/"})
    assert isinstance(out, ToolError)
    assert out.details["reason"] == "missing_dependency"
    assert out.details["missing"] == "boto3"
    assert "boto3" in out.message

    monkeypatch.setitem(sys.modules, "yaml", None)
    with _host(tmp_path) as host:
        out = host.call_tool("s3_ls", {"rule": "r"})
    assert isinstance(out, ToolError)
    assert out.details["reason"] == "missing_dependency"
    assert out.details["missing"] == "PyYAML"
    assert "PyYAML" in out.message


def test_errors_are_redacted(tmp_path, fake_s3):
    extra_secret = "opaque-token-123456"
    fake_s3.fail_put = RuntimeError(
        f"put denied for {ACCESS_KEY} / {SECRET_KEY} / {extra_secret}"
    )
    file = tmp_path / "secret.txt"
    file.write_bytes(b"x")
    redaction = FakeRedaction(secrets=[extra_secret])
    with _host(tmp_path, redaction=redaction) as host:
        pushed = host.call_tool("s3_push", {"local": str(file), "remote": "x"})
    assert isinstance(pushed, ToolError)
    assert pushed.details["reason"] == "file_failed"
    assert pushed.details["files"] == 0 and pushed.details["failed"] == 1
    text = pushed.message + json.dumps(dict(pushed.details))
    assert ACCESS_KEY not in text
    assert SECRET_KEY not in text
    assert extra_secret not in text
    assert "[REDACTED]" in text

    fake_s3.fail_put = None
    fake_s3.fail_list = RuntimeError(f"list failed with {SECRET_KEY} and {extra_secret}")
    with _host(tmp_path, redaction=redaction) as host:
        out = host.call_tool("s3_ls", {"prefix": "x/"})
    assert isinstance(out, ToolError)
    assert SECRET_KEY not in out.message
    assert ACCESS_KEY not in out.message
    assert extra_secret not in out.message
    assert "[REDACTED]" in out.message


# ── CLI and argument validation ───────────────────────────────────────────────

def test_cli_round_trip_and_flags(tmp_path, fake_s3):
    file = tmp_path / "cli.txt"
    file.write_bytes(b"cli-data")
    (tmp_path / "s3-backup.rules.yaml").write_text(
        "out:\n  prefix: rules/out\n", encoding="utf-8"
    )
    with _host(tmp_path) as host:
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
        assert fake_s3.objects["flags/x.txt"] == b"cli-data"

        ruled = host.run_command("s3 push", ["--local", str(file), "--rule", "out"])
        assert ruled.status == 0
        assert fake_s3.objects["rules/out"] == b"cli-data"

        refused = host.run_command("s3 rm", ["cli/one.txt"])
        assert refused.status == 1
        body = json.loads(refused.text)
        assert body["ok"] is False and body["reason"] == "confirmation_required"

        deleted = host.run_command("s3 rm", ["cli/one.txt", "--confirm"])
        assert deleted.status == 0
        assert "cli/one.txt" not in fake_s3.objects

        recursive = host.run_command("s3 rm", ["rules/out", "--confirm", "--recursive"])
        assert recursive.status == 0
        assert "rules/out" not in fake_s3.objects


def test_tool_arguments_are_validated(tmp_path, fake_s3):
    with _host(tmp_path) as host:
        with pytest.raises(ArgumentError):
            host.call_tool("s3_rm", {"confirm": "yes"})
        with pytest.raises(ArgumentError):
            host.call_tool("s3_ls", {"prefix": "x", "bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("s3_push", {"local": ""})


def test_missing_arguments_sources_and_rules_are_tool_errors(tmp_path, fake_s3):
    with _host(tmp_path) as host:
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
