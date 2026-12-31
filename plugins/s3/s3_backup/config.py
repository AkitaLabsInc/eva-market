"""Environment- and secret-driven configuration for the s3 plugin.

Credentials and endpoint settings are read through Eva's declared secrets
(``services.secrets.get``) with a process-environment fallback, so the plugin
also works from a checkout or a plain CLI process. Nothing sensitive is ever
written or logged.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ConfigurationError

ENV_ENDPOINT = "S3_BACKUP_ENDPOINT"
ENV_REGION = "S3_BACKUP_REGION"
ENV_BUCKET = "S3_BACKUP_BUCKET"
ENV_ACCESS_KEY = "S3_BACKUP_ACCESS_KEY"
ENV_SECRET_KEY = "S3_BACKUP_SECRET_KEY"
ENV_RULES = "S3_BACKUP_RULES"

DEFAULT_RULES_FILENAME = "s3-backup.rules.yaml"


@dataclass(frozen=True)
class Config:
    endpoint: str | None
    region: str | None
    bucket: str | None
    access_key: str | None
    secret_key: str | None
    rules_path: str

    @property
    def has_credentials(self) -> bool:
        return bool(self.access_key) and bool(self.secret_key)

    @property
    def is_usable(self) -> bool:
        return bool(self.bucket) and self.has_credentials

    def missing_storage_values(self) -> list[str]:
        values = (
            (ENV_BUCKET, self.bucket),
            (ENV_ACCESS_KEY, self.access_key),
            (ENV_SECRET_KEY, self.secret_key),
        )
        return [name for name, value in values if not value]

    def require_storage(self) -> None:
        missing = self.missing_storage_values()
        if missing:
            raise ConfigurationError(
                "S3 backup configuration is incomplete; set: " + ", ".join(missing)
            )


def _read_value(services: Any, name: str) -> str:
    value = None
    if services is not None:
        try:
            value = services.secrets.get(name)
        except Exception:  # noqa: BLE001 - an undeclared or unavailable secret is simply unset
            value = None
    if not value:
        value = os.environ.get(name)
    return str(value or "").strip()


def default_rules_path(services: Any = None) -> str:
    """Rules YAML inside the serving profile (``<profile home>/s3-backup.rules.yaml``)."""
    profile_home = getattr(services, "profile_home", None) if services is not None else None
    base = Path(profile_home) if profile_home else Path.home() / ".eva"
    return str(base / DEFAULT_RULES_FILENAME)


def load_config(services: Any = None) -> Config:
    rules = _read_value(services, ENV_RULES)
    rules_path = os.path.expanduser(rules) if rules else default_rules_path(services)
    return Config(
        endpoint=_read_value(services, ENV_ENDPOINT) or None,
        region=_read_value(services, ENV_REGION) or None,
        bucket=_read_value(services, ENV_BUCKET) or None,
        access_key=_read_value(services, ENV_ACCESS_KEY) or None,
        secret_key=_read_value(services, ENV_SECRET_KEY) or None,
        rules_path=rules_path,
    )
