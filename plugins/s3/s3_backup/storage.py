"""Boto3-backed storage with overwrite and restore-path safety.

Boto3 is imported lazily inside :func:`_boto3` so importing the plugin never
needs it and a missing package becomes a clear tool error at call time.
Credentials are only passed to the client and masked in every error message.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from .config import Config
from .errors import DependencyMissing, PolicyRefusal, SafetyRefusal

Redactor = Callable[[str], str]


def _boto3():
    try:
        import boto3
    except ModuleNotFoundError as exc:
        raise DependencyMissing(
            "boto3",
            "boto3 is required for S3 backup operations; install the 'boto3' package "
            "(declared in the plugin's pyproject.toml)",
        ) from exc
    return boto3


def make_client(cfg: Config) -> Any:
    """Build the boto3 S3 client for *cfg*; raises ConfigurationError / DependencyMissing."""
    cfg.require_storage()
    boto3 = _boto3()
    kwargs: dict[str, Any] = {
        "aws_access_key_id": cfg.access_key,
        "aws_secret_access_key": cfg.secret_key,
    }
    if cfg.endpoint:
        kwargs["endpoint_url"] = cfg.endpoint
    if cfg.region:
        kwargs["region_name"] = cfg.region
    return boto3.client("s3", **kwargs)


def _redact_text(text: str, cfg: Config | None = None, redact: Redactor | None = None) -> str:
    text = str(text)
    if cfg is not None:
        for secret in (cfg.access_key, cfg.secret_key):
            if secret and len(secret) >= 3:
                text = text.replace(secret, "[REDACTED]")
    if redact is not None:
        try:
            text = redact(text)
        except Exception:  # noqa: BLE001 - redaction never blocks an error report
            pass
    return text


def safe_error(
    exc: Exception,
    cfg: Config | None = None,
    redact: Redactor | None = None,
) -> dict[str, str]:
    """An error dict with configured credentials and host redaction applied."""
    message = _redact_text(str(exc) or type(exc).__name__, cfg, redact)
    return {"type": type(exc).__name__, "message": message or "S3 operation failed"}


def _list_objects(client: Any, bucket: str, prefix: str) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    token: str | None = None
    while True:
        kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
        if token:
            kwargs["ContinuationToken"] = token
        response = client.list_objects_v2(**kwargs)
        for item in response.get("Contents", []) or []:
            if isinstance(item, dict) and isinstance(item.get("Key"), str):
                objects.append(item)
        if not response.get("IsTruncated"):
            return objects
        next_token = response.get("NextContinuationToken")
        if not next_token or next_token == token:
            raise RuntimeError("S3 listing was truncated without a continuation token")
        token = next_token


def _object_exists(client: Any, bucket: str, key: str) -> bool:
    return any(item.get("Key") == key for item in _list_objects(client, bucket, key))


def _local_files(local: str) -> tuple[Path, list[tuple[Path, str]]]:
    root = Path(local).expanduser()
    if root.is_file():
        return root, [(root, root.name)]
    if not root.is_dir():
        raise FileNotFoundError(f"Local source does not exist or is not a file/directory: {local}")
    files: list[tuple[Path, str]] = []
    for path, _, names in os.walk(root, followlinks=False):
        for name in sorted(names):
            candidate = Path(path) / name
            if candidate.is_file():
                files.append((candidate, candidate.relative_to(root).as_posix()))
    files.sort(key=lambda item: item[1])
    return root, files


def _join_key(prefix: str, relative: str) -> str:
    prefix = prefix.rstrip("/")
    return f"{prefix}/{relative}" if prefix else relative


def _policy_path(path: Path) -> str:
    """The absolute path Eva's policy expects, resolving symlinks where possible."""
    try:
        return str(path.resolve())
    except OSError:
        return os.path.abspath(path)


def _read_refusal(policy: Any, path: Path) -> str | None:
    if policy is None:
        return None
    try:
        return policy.check_read(_policy_path(path))
    except Exception as exc:  # noqa: BLE001 - fail closed
        return f"the read policy could not check this path ({type(exc).__name__}: {exc})"


def _write_refusal(policy: Any, path: Path) -> str | None:
    if policy is None:
        return None
    try:
        return policy.check_write(_policy_path(path))
    except Exception as exc:  # noqa: BLE001 - fail closed
        return f"the write policy could not check this path ({type(exc).__name__}: {exc})"


def _put_file(
    client: Any,
    bucket: str,
    key: str,
    path: Path,
    force: bool,
) -> bool:
    """Upload *path* to *key*; return False when an existing object was skipped."""
    if not force:
        if _object_exists(client, bucket, key):
            return False
        try:
            with path.open("rb") as stream:
                client.put_object(Bucket=bucket, Key=key, Body=stream, IfNoneMatch="*")
            return True
        except Exception:  # noqa: BLE001 - stores may reject the conditional
            if _object_exists(client, bucket, key):
                return False
            # Retry unconditionally with a fresh stream: the first attempt may
            # have consumed the file object before failing.
            with path.open("rb") as stream:
                client.put_object(Bucket=bucket, Key=key, Body=stream)
            return True
    with path.open("rb") as stream:
        client.put_object(Bucket=bucket, Key=key, Body=stream)
    return True


def push(
    cfg: Config,
    local: str,
    remote: str,
    force: bool = False,
    *,
    policy: Any = None,
    redact: Redactor | None = None,
) -> dict[str, Any]:
    """Upload a file or directory tree; per-file failures are collected in ``failed``."""
    if not isinstance(remote, str) or not remote:
        raise ValueError("S3 backup remote destination must be a non-empty string")
    root, files = _local_files(local)
    client = make_client(cfg)
    bucket = cfg.bucket
    is_file = root.is_file()
    report: dict[str, Any] = {"files": 0, "bytes": 0, "skipped": 0, "failed": []}
    for path, relative in files:
        key = remote if is_file else _join_key(remote, relative)
        refusal = _read_refusal(policy, path)
        if refusal:
            report["failed"].append({
                "key": key,
                "error": {
                    "type": "PolicyError",
                    "message": _redact_text(refusal, cfg, redact),
                },
            })
            continue
        try:
            if not _put_file(client, bucket, key, path, bool(force)):
                report["skipped"] += 1
                continue
            report["files"] += 1
            report["bytes"] += path.stat().st_size
        except Exception as exc:  # noqa: BLE001 - reported per file
            report["failed"].append({
                "key": key,
                "error": safe_error(exc, cfg, redact),
            })
    report["ok"] = not report["failed"]
    return report


def _restore_path(target: str, key: str, relative: str) -> Path:
    if os.path.isabs(key) or os.path.isabs(relative):
        raise SafetyRefusal(f"Refusing unsafe absolute S3 object key: {key}")
    parts = relative.split("/")
    if any(part in ("..", "") for part in parts):
        raise SafetyRefusal(f"Refusing unsafe S3 object key: {key}")
    target_abs = os.path.abspath(Path(target).expanduser())
    target_real = os.path.realpath(target_abs)
    output = os.path.abspath(os.path.join(target_abs, *parts))
    output_real = os.path.realpath(output)
    try:
        contained = os.path.commonpath((target_real, output_real)) == target_real
        parent_contained = os.path.commonpath(
            (target_real, os.path.realpath(os.path.dirname(output)))
        ) == target_real
    except ValueError:
        contained = parent_contained = False
    if not contained or not parent_contained:
        raise SafetyRefusal(f"Refusing S3 object key outside restore directory: {key}")
    return Path(output)


def _read_body_to_file(body: Any, destination: Path) -> int:
    written = 0
    try:
        with destination.open("wb") as stream:
            if isinstance(body, (bytes, bytearray)):
                stream.write(body)
                return len(body)
            while True:
                chunk = body.read(1024 * 1024)
                if not chunk:
                    return written
                stream.write(chunk)
                written += len(chunk)
    finally:
        close = getattr(body, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - closing a response body must not mask the error
                pass


def pull(
    cfg: Config,
    remote: str,
    local: str,
    *,
    policy: Any = None,
) -> dict[str, Any]:
    """Download an exact object or a prefix; every destination is checked before writing."""
    if not isinstance(remote, str) or not remote:
        raise ValueError("S3 backup remote source must be a non-empty string")
    client = make_client(cfg)
    bucket = cfg.bucket
    listed = _list_objects(client, bucket, remote)
    exact = any(item.get("Key") == remote for item in listed)
    prefix = remote.rstrip("/") + "/"
    if exact:
        selected = [item for item in listed if item.get("Key") == remote]
    else:
        selected = [item for item in listed if str(item.get("Key", "")).startswith(prefix)]
    destinations: list[tuple[dict[str, Any], Path]] = []
    for item in selected:
        key = item["Key"]
        relative = os.path.basename(key) if exact else key[len(prefix):]
        destination = _restore_path(local, key, relative)
        refusal = _write_refusal(policy, destination)
        if refusal:
            raise PolicyRefusal(refusal)
        destinations.append((item, destination))
    report: dict[str, Any] = {"files": 0, "bytes": 0}
    for item, destination in destinations:
        destination.parent.mkdir(parents=True, exist_ok=True)
        response = client.get_object(Bucket=bucket, Key=item["Key"])
        report["bytes"] += _read_body_to_file(response["Body"], destination)
        report["files"] += 1
    return report


def ls(cfg: Config, prefix: str) -> dict[str, Any]:
    """List objects under *prefix* (following continuation tokens)."""
    if not isinstance(prefix, str) or not prefix:
        raise ValueError("S3 backup prefix must be a non-empty string")
    client = make_client(cfg)
    objects: list[dict[str, Any]] = []
    for item in _list_objects(client, cfg.bucket, prefix):
        metadata: dict[str, Any] = {"key": item["Key"]}
        if "Size" in item:
            metadata["size"] = item["Size"]
        if "LastModified" in item:
            value = item["LastModified"]
            metadata["last_modified"] = value.isoformat() if hasattr(value, "isoformat") else str(value)
        objects.append(metadata)
    return {"keys": [item["key"] for item in objects], "objects": objects}


def rm(
    cfg: Config,
    key: str,
    confirm: bool,
    recursive: bool = False,
) -> dict[str, Any]:
    """Delete an exact key, or every key under a prefix when *recursive* is set."""
    if not confirm:
        raise ValueError("Deletion requires confirm=true")
    if not isinstance(key, str) or not key:
        raise ValueError("S3 backup key or prefix must be a non-empty string")
    client = make_client(cfg)
    bucket = cfg.bucket
    if not recursive:
        matching = _list_objects(client, bucket, key)
        if any(item.get("Key") != key for item in matching):
            raise SafetyRefusal("Deleting a prefix requires recursive=true")
        client.delete_object(Bucket=bucket, Key=key)
        return {"files": 1, "deleted": 1}
    objects = _list_objects(client, bucket, key)
    deleted = 0
    for item in objects:
        client.delete_object(Bucket=bucket, Key=item["Key"])
        deleted += 1
    return {"files": deleted, "deleted": deleted}
