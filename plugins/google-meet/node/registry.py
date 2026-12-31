"""Local JSON registry of approved remote meet nodes.

``<plugin data dir>/meetings/nodes.json``::

    {"nodes": {"<name>": {"url": "ws://host:port", "token": "...", "added_at": <epoch>}}}

A registry opened with ``legacy_path`` still reads nodes approved before the SDK port
(``$HERMES_HOME/workspace/meetings/nodes.json``) until the next write moves them to the new file.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Optional

from .._jsonfile import atomic_json_write, read_json


class NodeRegistry:
    """File-backed registry; single writer assumed (the gateway CLI)."""

    def __init__(self, path: Path, *, legacy_path: Optional[Path] = None) -> None:
        if path is None:
            raise ValueError("NodeRegistry needs a path")
        self.path = Path(path)
        self.legacy_path = Path(legacy_path) if legacy_path is not None else None

    def _load(self) -> dict[str, dict[str, Any]]:
        """The ``nodes`` map (name → entry); empty when the file is missing or malformed."""
        data = None
        if self.path.is_file():
            data = read_json(self.path)
        elif self.legacy_path is not None and self.legacy_path.is_file():
            data = read_json(self.legacy_path)
        nodes = data.get("nodes") if isinstance(data, dict) else None
        return nodes if isinstance(nodes, dict) else {}

    def _save(self, nodes: dict[str, dict[str, Any]]) -> None:
        # Owner-only: each token grants full RPC access to a remote meet node.
        atomic_json_write(self.path, {"nodes": nodes}, mode=0o600)

    def get(self, name: str) -> Optional[dict[str, Any]]:
        entry = self._load().get(name)
        return None if entry is None else {"name": name, **entry}

    def add(self, name: str, url: str, token: str) -> None:
        for label, value in (("node name", name), ("url", url), ("token", token)):
            if not isinstance(value, str) or not value:
                raise ValueError(f"{label} must be a non-empty string")
        nodes = self._load()
        nodes[name] = {"url": url, "token": token, "added_at": time.time()}
        self._save(nodes)

    def remove(self, name: str) -> bool:
        nodes = self._load()
        if name not in nodes:
            return False
        del nodes[name]
        self._save(nodes)
        return True

    def list_all(self) -> list[dict[str, Any]]:
        return [{"name": name, **entry} for name, entry in sorted(self._load().items())]

    def resolve(self, chrome_node: Optional[str]) -> Optional[dict[str, Any]]:
        """Named node's entry, or (``chrome_node`` falsy) the sole registered node; None if unknown
        or when zero / several nodes are registered (ambiguous)."""
        if chrome_node:
            return self.get(chrome_node)
        nodes = self.list_all()
        return nodes[0] if len(nodes) == 1 else None
