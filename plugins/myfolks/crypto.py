"""Lazy access to the AES-256-GCM and scrypt primitives from ``cryptography``.

The plugin imports this module at load time but imports ``cryptography`` only when a store
operation actually needs it, so ``eva plugins manifest/validate/doctor`` and pure search
helpers work on a host where the library is not installed yet.

On NetBSD and FreeBSD the PyPI wheel and source build for ``cryptography`` are unavailable
(its Rust build backend fails with "Unsupported platform"); pkgsrc/ports ships the library
for the system interpreter instead (``pkgin install py314-cryptography`` /
``pkg install py311-cryptography``). Eva's plugin environment does not include the system
site-packages, so on those platforms the existing pkgsrc/ports site-packages directories
are appended to the END of ``sys.path`` (the plugin's own environment keeps priority) and
the import is retried — the same fallback pattern as ``plugins/pdf-shrink``. Nothing is
downloaded or built here.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

__all__ = [
    "MissingDependency",
    "aead",
    "scrypt_class",
    "available",
]

_BSD_SITE_DIRS = (
    "/usr/pkg/lib/python{major}.{minor}/site-packages",
    "/usr/local/lib/python{major}.{minor}/site-packages",
)

_CACHE: dict[str, Any] | None = None


class MissingDependency(RuntimeError):
    """Raised when ``cryptography`` is not installed in this environment."""

    def __init__(self, module: str = "cryptography") -> None:
        self.module = module
        super().__init__(
            f"the {module!r} library is not installed in this environment; install the "
            "plugin's Python dependencies, or on NetBSD `pkgin install py314-cryptography`, "
            "on FreeBSD `pkg install py311-cryptography`, or on Akita Labs Adamantium "
            "`sudo adam apps install py3XX-cryptography`"
        )


def _bsd_site_dirs() -> tuple[str, ...]:
    """Existing pkgsrc/ports site-packages dirs for this interpreter (empty elsewhere)."""
    plat = sys.platform.lower()
    if not (plat.startswith("netbsd") or plat.startswith("freebsd")):
        return ()
    major, minor = sys.version_info.major, sys.version_info.minor
    dirs: list[str] = []
    for pattern in _BSD_SITE_DIRS:
        candidate = pattern.format(major=major, minor=minor)
        if Path(candidate).is_dir() and candidate not in sys.path:
            dirs.append(candidate)
    return tuple(dirs)


def _load() -> dict[str, Any]:
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    try:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    except ModuleNotFoundError as exc:
        if (exc.name or "") != "cryptography":
            raise
        sys.path.extend(_bsd_site_dirs())
        try:
            from cryptography.exceptions import InvalidTag
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
        except ModuleNotFoundError as again:
            if (again.name or "") != "cryptography":
                raise
            raise MissingDependency("cryptography") from None
    _CACHE = {"InvalidTag": InvalidTag, "AESGCM": AESGCM, "Scrypt": Scrypt}
    return _CACHE


def aead() -> tuple[Any, Any]:
    """Return ``(AESGCM, InvalidTag)`` from cryptography."""
    module = _load()
    return module["AESGCM"], module["InvalidTag"]


def scrypt_class() -> Any:
    """Return the ``Scrypt`` KDF class from cryptography."""
    return _load()["Scrypt"]


def available() -> bool:
    """Whether the cryptography primitives can be imported in this process."""
    try:
        _load()
        return True
    except MissingDependency:
        return False
