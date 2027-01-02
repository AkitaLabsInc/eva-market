"""Where the bucket lives and how to reach it: names, defaults, validation.

Values come from Eva's declared secrets first and the process environment
second (so a plain checkout keeps working). Nothing read here is written
anywhere, and the rules file path never carries credentials.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import IncompleteSettings

ENDPOINT_VAR = "S3_BACKUP_ENDPOINT"
REGION_VAR = "S3_BACKUP_REGION"
BUCKET_VAR = "S3_BACKUP_BUCKET"
ACCESS_VAR = "S3_BACKUP_ACCESS_KEY"
SECRET_VAR = "S3_BACKUP_SECRET_KEY"
RULES_VAR = "S3_BACKUP_RULES"

RULES_FILENAME = "s3-backup.rules.yaml"
FALLBACK_REGION = "us-east-1"


@dataclass(frozen=True)
class StoreSettings:
    endpoint: str | None
    region: str | None
    bucket: str | None
    access_key: str | None
    secret_key: str | None
    rules_path: str

    @property
    def signing_region(self) -> str:
        return self.region or FALLBACK_REGION

    @property
    def has_keys(self) -> bool:
        return bool(self.access_key) and bool(self.secret_key)

    @property
    def ready(self) -> bool:
        return bool(self.bucket) and self.has_keys

    def absent(self) -> list[str]:
        """Names of the required variables that have no value, in a stable order."""
        required = (
            (BUCKET_VAR, self.bucket),
            (ACCESS_VAR, self.access_key),
            (SECRET_VAR, self.secret_key),
        )
        return [name for name, value in required if not value]

    def demand(self) -> None:
        missing = self.absent()
        if missing:
            raise IncompleteSettings(
                "S3 backup configuration is incomplete; set: " + ", ".join(missing)
            )


def _lookup(services: Any, name: str) -> str:
    found: Any = None
    if services is not None:
        try:
            found = services.secrets.get(name)
        except Exception:  # noqa: BLE001 - an undeclared secret reads as unset
            found = None
    if not found:
        found = os.environ.get(name)
    return str(found or "").strip()


def _default_rules_file(services: Any = None) -> str:
    home = getattr(services, "profile_home", None) if services is not None else None
    base = Path(home) if home else Path.home() / ".eva"
    return str(base / RULES_FILENAME)


def read_settings(services: Any = None) -> StoreSettings:
    chosen_rules = _lookup(services, RULES_VAR)
    return StoreSettings(
        endpoint=_lookup(services, ENDPOINT_VAR) or None,
        region=_lookup(services, REGION_VAR) or None,
        bucket=_lookup(services, BUCKET_VAR) or None,
        access_key=_lookup(services, ACCESS_VAR) or None,
        secret_key=_lookup(services, SECRET_VAR) or None,
        rules_path=os.path.expanduser(chosen_rules) if chosen_rules else _default_rules_file(services),
    )
