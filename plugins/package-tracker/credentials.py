"""Reading declared carrier/aggregator credentials through Eva's secrets service."""

from __future__ import annotations

from typing import Any

from .carriers import CARRIER_BY_ID, CarrierSpec

AGGREGATOR_ENV = "TRACKING_API_KEY"


def read_secret(services: Any, name: str) -> str:
    """Read one declared secret, returning "" when absent or unavailable.

    Only names declared in plugin.yaml's optional_env are readable through Eva secrets;
    an undeclared name must never crash a lookup.
    """
    secrets = getattr(services, "secrets", None)
    if secrets is None:
        return ""
    try:
        value = secrets.get(name)
    except Exception:  # noqa: BLE001 - an undeclared/unavailable secret is simply unset
        return ""
    return str(value or "").strip()


def missing_env(services: Any, spec: CarrierSpec) -> list[str]:
    """Declared environment names for this carrier that currently have no value."""
    return [name for name in spec.env if not read_secret(services, name)]


def carrier_configured(services: Any, spec: CarrierSpec) -> bool:
    """True when the carrier can be queried directly (keyless carriers are always ready)."""
    if not spec.credentials_required:
        return True
    return not missing_env(services, spec)


def not_configured_message(spec: CarrierSpec, missing: list[str] | None = None) -> str:
    """Honest, actionable message for a carrier without its credentials."""
    names = " and ".join(missing if missing is not None else spec.env)
    message = (
        f"{spec.label} is not configured: set {names} in the profile .env "
        f"(or use Eva's plugin secret settings)."
    )
    if spec.aggregator_id:
        message += (
            f" Alternatively set {AGGREGATOR_ENV} to use the Shipment Tracking API "
            f"aggregator for {spec.label}."
        )
    return message


def require_carrier_credentials(services: Any, carrier_id: str) -> dict[str, str]:
    """Return {env_name: value} for a carrier, or raise a not-configured error."""
    from .errors import ParcelError

    spec = CARRIER_BY_ID[carrier_id]
    if not spec.credentials_required:
        return {}
    missing = missing_env(services, spec)
    if missing:
        raise ParcelError(
            not_configured_message(spec, missing),
            reason="not_configured",
            carrier=carrier_id,
            provider=carrier_id,
        )
    return {name: read_secret(services, name) for name in spec.env}


def aggregator_key(services: Any) -> str:
    return read_secret(services, AGGREGATOR_ENV)
