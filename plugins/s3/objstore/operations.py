"""Transfer operations: walk a local tree up, or restore a prefix down.

Push never overwrites silently: an existing key is skipped unless forced,
and a store that refuses the conditional write is retried plainly only
when the key still does not exist (the race the condition was guarding).
Pull plans every destination first — traversal, symlink containment and
Eva's write policy — and writes nothing until the whole plan is clean.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from .errors import PolicyBlocked, StoreFailure, UnsafePath
from .settings import StoreSettings
from .store import ObjectStore

Redactor = Callable[[str], str]


def _absolute(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:
        return os.path.abspath(path)


def _read_refusal(policy: Any, path: Path) -> str | None:
    if policy is None:
        return None
    try:
        return policy.check_read(_absolute(path))
    except Exception as exc:  # noqa: BLE001 - fail closed
        return f"the read policy could not check this path ({type(exc).__name__}: {exc})"


def _write_refusal(policy: Any, path: Path) -> str | None:
    if policy is None:
        return None
    try:
        return policy.check_write(_absolute(path))
    except Exception as exc:  # noqa: BLE001 - fail closed
        return f"the write policy could not check this path ({type(exc).__name__}: {exc})"


def _describe_failure(exc: Exception, settings: StoreSettings, redact: Redactor | None) -> dict[str, str]:
    text = str(exc) or type(exc).__name__
    for secret in (settings.access_key, settings.secret_key):
        if secret and len(secret) >= 3:
            text = text.replace(secret, "[REDACTED]")
    if redact is not None:
        try:
            text = redact(text)
        except Exception:  # noqa: BLE001 - masking must not hide the failure
            pass
    return {"type": type(exc).__name__, "message": text or "S3 operation failed"}


def _tree_files(local: str) -> tuple[Path, list[tuple[Path, str]]]:
    root = Path(local).expanduser()
    if root.is_file():
        return root, [(root, root.name)]
    if not root.is_dir():
        raise FileNotFoundError(f"Local source does not exist or is not a file/directory: {local}")
    collected: list[tuple[Path, str]] = []
    for dirpath, _dirs, names in os.walk(root, followlinks=False):
        for name in sorted(names):
            candidate = Path(dirpath) / name
            if candidate.is_file():
                collected.append((candidate, candidate.relative_to(root).as_posix()))
    collected.sort(key=lambda item: item[1])
    return root, collected


def _join(prefix: str, relative: str) -> str:
    head = prefix.rstrip("/")
    return f"{head}/{relative}" if head else relative


def _upload_one(store: ObjectStore, key: str, data: bytes, force: bool) -> bool:
    """Store *data* at *key*; False means an existing object won and was kept."""
    if force:
        store.upload(key, data)
        return True
    if store.exists(key):
        return False
    try:
        store.upload(key, data, only_if_absent=True)
        return True
    except StoreFailure as exc:
        if exc.status == 412:  # created between the check and the conditional put
            return False
        if store.exists(key):
            return False
        store.upload(key, data)  # the store rejected the condition itself; retry plainly
        return True


def upload_path(
    store: ObjectStore,
    settings: StoreSettings,
    local: str,
    remote: str,
    force: bool = False,
    *,
    policy: Any = None,
    redact: Redactor | None = None,
) -> dict[str, Any]:
    if not isinstance(remote, str) or not remote:
        raise ValueError("S3 backup remote destination must be a non-empty string")
    root, files = _tree_files(local)
    single = root.is_file()
    report: dict[str, Any] = {"files": 0, "bytes": 0, "skipped": 0, "failed": []}
    for path, relative in files:
        key = remote if single else _join(remote, relative)
        refusal = _read_refusal(policy, path)
        if refusal:
            report["failed"].append(
                {"key": key, "error": {"type": "PolicyError", "message": _describe_failure(Exception(refusal), settings, redact)["message"]}}
            )
            continue
        try:
            data = path.read_bytes()
            if not _upload_one(store, key, data, bool(force)):
                report["skipped"] += 1
                continue
            report["files"] += 1
            report["bytes"] += len(data)
        except Exception as exc:  # noqa: BLE001 - reported per file, uploads so far stay
            report["failed"].append({"key": key, "error": _describe_failure(exc, settings, redact)})
    report["ok"] = not report["failed"]
    return report


def _destination_for(target: str, key: str, relative: str) -> Path:
    if os.path.isabs(key) or os.path.isabs(relative):
        raise UnsafePath(f"Refusing unsafe absolute S3 object key: {key}")
    parts = relative.split("/")
    if any(part in ("..", "") for part in parts):
        raise UnsafePath(f"Refusing unsafe S3 object key: {key}")
    root_abs = os.path.abspath(Path(target).expanduser())
    root_real = os.path.realpath(root_abs)
    output = os.path.abspath(os.path.join(root_abs, *parts))
    try:
        inside = os.path.commonpath((root_real, os.path.realpath(output))) == root_real
        parent_inside = (
            os.path.commonpath((root_real, os.path.realpath(os.path.dirname(output)))) == root_real
        )
    except ValueError:
        inside = parent_inside = False
    if not inside or not parent_inside:
        raise UnsafePath(f"Refusing S3 object key outside restore directory: {key}")
    return Path(output)


def download_prefix(
    store: ObjectStore,
    remote: str,
    local: str,
    *,
    policy: Any = None,
) -> dict[str, Any]:
    if not isinstance(remote, str) or not remote:
        raise ValueError("S3 backup remote source must be a non-empty string")
    listed = store.list_entries(remote)
    exact = any(entry.get("Key") == remote for entry in listed)
    prefix = remote.rstrip("/") + "/"
    if exact:
        chosen = [entry for entry in listed if entry.get("Key") == remote]
    else:
        chosen = [entry for entry in listed if str(entry.get("Key", "")).startswith(prefix)]

    planned: list[tuple[str, Path]] = []
    for entry in chosen:
        key = str(entry["Key"])
        relative = os.path.basename(key) if exact else key[len(prefix):]
        destination = _destination_for(local, key, relative)
        refusal = _write_refusal(policy, destination)
        if refusal:
            raise PolicyBlocked(refusal)
        planned.append((key, destination))

    report: dict[str, Any] = {"files": 0, "bytes": 0}
    for key, destination in planned:
        data = store.download(key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        report["files"] += 1
        report["bytes"] += len(data)
    return report


def list_prefix(store: ObjectStore, prefix: str) -> dict[str, Any]:
    if not isinstance(prefix, str) or not prefix:
        raise ValueError("S3 backup prefix must be a non-empty string")
    objects: list[dict[str, Any]] = []
    for entry in store.list_entries(prefix):
        item: dict[str, Any] = {"key": entry["Key"]}
        if "Size" in entry:
            item["size"] = entry["Size"]
        if "LastModified" in entry:
            item["last_modified"] = entry["LastModified"]
        objects.append(item)
    return {"keys": [item["key"] for item in objects], "objects": objects}


def delete_objects(store: ObjectStore, key: str, recursive: bool = False) -> dict[str, Any]:
    if not isinstance(key, str) or not key:
        raise ValueError("S3 backup key or prefix must be a non-empty string")
    if not recursive:
        matching = store.list_entries(key)
        if any(entry.get("Key") != key for entry in matching):
            raise UnsafePath("Deleting a prefix requires recursive=true")
        store.delete(key)
        return {"files": 1, "deleted": 1}
    removed = 0
    for entry in store.list_entries(key):
        store.delete(str(entry["Key"]))
        removed += 1
    return {"files": removed, "deleted": removed}
