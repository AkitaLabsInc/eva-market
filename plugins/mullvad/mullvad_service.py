"""Mullvad service: official CLI when present, WireGuard backend otherwise.

Two backends behind one interface:

- **CLI backend** — when the ``mullvad`` binary exists (Adamantium ships it via
  its signed catalog), drive the daemon: ``mullvad status -j``, ``account set``,
  ``relay set``, ``connect``/``disconnect``.
- **WireGuard backend** — otherwise generate a WireGuard config the classic
  way: exchange the account number for an access token
  (``POST /auth/v1/token``), register this host's public key as a Mullvad
  device (``POST /accounts/v1/devices``), pick a relay from the public relays
  list, render ``wg-quick`` config, and bring the interface up/down with
  ``wg-quick``.

The account number is the only credential Mullvad uses; it lives in plugin
settings.  Access tokens are used in memory for one setup call and never
stored or printed.  The WireGuard private key lives in a ``0600`` file under
the profile's plugin directory.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

API_BASE = "https://api.mullvad.net"
RELAYS_V2_URL = f"{API_BASE}/public/relays/wireguard/v2"
RELAYS_V1_URL = f"{API_BASE}/public/relays/wireguard/v1"
RELAYS_URL = RELAYS_V2_URL
TOKEN_URL = f"{API_BASE}/auth/v1/token"
DEVICES_URL = f"{API_BASE}/accounts/v1/devices"
_ACCOUNT_RE = re.compile(r"^[0-9]{16}$")
_FALLBACK_BIN_DIRS = ("/usr/sbin", "/sbin", "/usr/local/sbin", "/usr/bin", "/bin", "/usr/local/bin")


class MullvadError(Exception):
    """A configuration, network or command problem (user-facing message)."""


# ── process plumbing ────────────────────────────────────────────────────────


def which(binary: str) -> str | None:
    found = shutil.which(binary)
    if found:
        return found
    for directory in _FALLBACK_BIN_DIRS:
        candidate = os.path.join(directory, binary)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def have(binary: str) -> bool:
    return which(binary) is not None


def run(argv, *, timeout: float = 60.0, input_text: str | None = None):
    if isinstance(argv, str):
        argv = [str(a) for a in argv.split()]
    argv = [str(part) for part in argv]
    resolved = which(argv[0])
    if resolved:
        argv = [resolved, *argv[1:]]
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                              input=input_text, errors="replace")
    except FileNotFoundError as exc:
        raise MullvadError(f"{argv[0]}: command not found") from exc
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        err = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
        return subprocess.CompletedProcess(argv, 124, out or "", (err or "") + f"\n[timed out after {timeout:g}s]")


def fail_text(proc) -> str:
    text = (proc.stderr or "").strip() or (proc.stdout or "").strip() or f"exit status {proc.returncode}"
    return " ".join(text.split())[:500]


def must(proc, what: str):
    if proc.returncode != 0:
        raise MullvadError(f"{what} failed: {fail_text(proc)}")
    return proc


# ── configuration ───────────────────────────────────────────────────────────


@dataclass
class MullvadConfig:
    account_number: str = ""
    country: str = ""
    city: str = ""
    hostname: str = ""
    config_path: str = "/etc/wireguard/mullvad.conf"
    interface: str = "mullvad"
    relay_port: int = 51820
    hijack_dns: bool = False
    timeout: float = 30.0


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    return default


def read_config(services) -> MullvadConfig:
    settings = services.settings

    def get(key: str, default=None):
        try:
            value = settings.get(key, default)
        except Exception:
            value = None
        return default if value is None else value

    account = str(get("account_number", "") or "").replace(" ", "").strip()
    config_path = str(get("config_path", "/etc/wireguard/mullvad.conf") or "/etc/wireguard/mullvad.conf").strip()
    interface = Path(config_path).stem or "mullvad"
    try:
        relay_port = int(get("relay_port", 51820))
    except (TypeError, ValueError):
        relay_port = 51820
    return MullvadConfig(
        account_number=account,
        country=str(get("country", "") or "").strip().lower(),
        city=str(get("city", "") or "").strip().lower(),
        hostname=str(get("hostname", "") or "").strip().lower(),
        config_path=config_path,
        interface=interface,
        relay_port=max(1, min(65535, relay_port)),
        hijack_dns=_as_bool(get("hijack_dns", False), False),
        timeout=30.0,
    )


def _require_account(cfg: MullvadConfig) -> str:
    if not cfg.account_number:
        raise MullvadError(
            "no Mullvad account number set — run: eva config set --force "
            "plugins.entries.mullvad.settings.account_number <16-digit account number>"
        )
    if not _ACCOUNT_RE.match(cfg.account_number):
        raise MullvadError("account_number must be the 16-digit Mullvad account number")
    return cfg.account_number


def _profile_home(services) -> Path:
    home = getattr(services, "profile_home", None)
    if callable(home):
        home = home()
    if home is None:
        raise MullvadError("profile home is unavailable")
    return Path(home)


def _state_dir(services) -> Path:
    directory = _profile_home(services) / "mullvad"
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    return directory


def _state_get(services, key: str, default=None):
    try:
        value = services.state.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _state_set(services, key: str, value: Any) -> None:
    try:
        services.state.set(key, value)
    except Exception:
        pass


# ── HTTP (via the SDK's policy-checked client) ──────────────────────────────


def _request(services, cfg: MullvadConfig, method: str, url: str, *, payload=None, headers=None):
    """One API call; returns (status, parsed_json_or_none). Never echoes secrets."""
    http_client = getattr(services, "http", None)
    if http_client is None:
        raise MullvadError("http service is unavailable in this runtime")
    try:
        response = http_client.request(
            method, url, headers=headers or {}, json=payload, timeout=cfg.timeout
        )
    except Exception as exc:  # HttpError and friends — keep the message credential-free
        raise MullvadError(f"{method} {url} failed: {type(exc).__name__}") from exc
    try:
        data = response.json()
    except Exception:
        data = None
    return response.status, data


def _normalize_relays(data: Any) -> list[dict[str, Any]]:
    """Normalize the v2 (flat list) and v1 (nested countries) relay payloads into one shape."""
    out: list[dict[str, Any]] = []
    if not isinstance(data, dict):
        return out
    wireguard = data.get("wireguard")
    if isinstance(wireguard, dict) and isinstance(wireguard.get("relays"), list):
        locations = data.get("locations") or {}
        for relay in wireguard["relays"]:
            if not isinstance(relay, dict) or not relay.get("public_key"):
                continue
            location = str(relay.get("location") or "")
            country_code, _, city_code = location.partition("-")
            place = locations.get(location) or {}
            out.append({
                "hostname": relay.get("hostname", ""),
                "country_code": country_code.lower(),
                "city_code": city_code.lower(),
                "country_name": place.get("country", ""),
                "city_name": place.get("city", ""),
                "ipv4_addr_in": relay.get("ipv4_addr_in", ""),
                "ipv6_addr_in": relay.get("ipv6_addr_in", ""),
                "public_key": relay.get("public_key", ""),
                "active": bool(relay.get("active", True)),
                "include_in_country": bool(relay.get("include_in_country", True)),
            })
        return out
    for country in data.get("countries", []) or []:
        if not isinstance(country, dict):
            continue
        for city in country.get("cities", []) or []:
            if not isinstance(city, dict):
                continue
            for relay in city.get("relays", []) or []:
                if not isinstance(relay, dict) or not relay.get("public_key"):
                    continue
                out.append({
                    "hostname": relay.get("hostname", ""),
                    "country_code": str(country.get("code", "")).lower(),
                    "city_code": str(city.get("code", "")).lower(),
                    "country_name": country.get("name", ""),
                    "city_name": city.get("name", ""),
                    "ipv4_addr_in": relay.get("ipv4_addr_in", ""),
                    "ipv6_addr_in": relay.get("ipv6_addr_in", ""),
                    "public_key": relay.get("public_key", ""),
                    "active": bool(relay.get("active", True)),
                    "include_in_country": True,
                })
    return out


def fetch_relays(services, *, refresh: bool = False) -> dict[str, Any]:
    """Mullvad's public WireGuard relay list (v2, falling back to v1), cached normalized."""
    cfg = read_config(services)
    if not refresh:
        cached = _state_get(services, "relays")
        if isinstance(cached, dict) and isinstance(cached.get("data"), dict) and cached["data"].get("relays") is not None:
            return cached["data"]
    errors: list[str] = []
    for url, api in ((RELAYS_V2_URL, "v2"), (RELAYS_V1_URL, "v1")):
        status, data = _request(services, cfg, "GET", url)
        relays = _normalize_relays(data)
        if status == 200 and relays:
            normalized = {"relays": relays, "api": api}
            _state_set(services, "relays", {
                "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "data": normalized})
            return normalized
        errors.append(f"{api} HTTP {status}")
    raise MullvadError(f"fetching the Mullvad relay list failed ({', '.join(errors)})")


def server_summary(services, *, refresh: bool = False) -> list[dict[str, Any]]:
    data = fetch_relays(services, refresh=refresh)
    countries: dict[str, dict[str, Any]] = {}
    for relay in data.get("relays", []):
        if not relay.get("active"):
            continue
        country = countries.setdefault(relay["country_code"], {
            "code": relay["country_code"], "name": relay["country_name"], "cities": {}})
        city = country["cities"].setdefault(relay["city_code"], {
            "code": relay["city_code"], "name": relay["city_name"], "relays": 0})
        city["relays"] += 1
    out = [
        {"code": c["code"], "name": c["name"],
         "cities": [c["cities"][k] for k in sorted(c["cities"])]}
        for c in (countries[k] for k in sorted(countries))
    ]
    return out


def pick_relay(data: dict[str, Any], cfg: MullvadConfig) -> dict[str, Any]:
    """Choose a relay by hostname, else city, else country, else the first active one."""
    relays = [r for r in data.get("relays", []) if r.get("active") and r.get("public_key")]

    def matches(relay, *, honor_country_flag: bool) -> bool:
        if cfg.hostname:
            return relay["hostname"].lower() == cfg.hostname
        if cfg.city:
            return (not cfg.country or relay["country_code"] == cfg.country) and relay["city_code"] == cfg.city
        if cfg.country:
            if relay["country_code"] != cfg.country:
                return False
            return relay.get("include_in_country", True) or not honor_country_flag
        return True

    for relay in relays:
        if matches(relay, honor_country_flag=True):
            return {"relay": relay, "country_code": relay["country_code"], "city_code": relay["city_code"]}
    raise MullvadError("no active relay matches the configured country/city/hostname")


# ── WireGuard backend ───────────────────────────────────────────────────────


def _keypair(services) -> tuple[str, str]:
    """Load or generate the host's WireGuard keypair (private key stays in a 0600 file)."""
    if not have("wg"):
        raise MullvadError("wg (wireguard-tools) not found — install wireguard-tools or the Mullvad app")
    key_file = _state_dir(services) / "wg.key"
    if key_file.is_file():
        private = key_file.read_text(encoding="utf-8").strip()
    else:
        private = run(["wg", "genkey"], timeout=30).stdout.strip()
        if not private:
            raise MullvadError("wg genkey returned no key")
        _atomic_write(key_file, private + "\n", 0o600)
    proc = run(["wg", "pubkey"], timeout=30, input_text=private + "\n")
    must(proc, "wg pubkey")
    public = (proc.stdout or "").strip()
    if not public:
        raise MullvadError("wg pubkey returned no key")
    return private, public


def _atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-eva")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise MullvadError(f"could not write {path}: {exc} (WireGuard config paths need root)") from exc


def _obtain_token(services, cfg: MullvadConfig) -> str:
    status, data = _request(services, cfg, "POST", TOKEN_URL, payload={"account_number": cfg.account_number})
    if status != 200 or not isinstance(data, dict) or not data.get("access_token"):
        raise MullvadError(f"Mullvad token exchange failed (HTTP {status}) — check the account number")
    return str(data["access_token"])


def _register_device(services, cfg: MullvadConfig, public_key: str) -> dict[str, Any]:
    """Register (or reuse) this host's Mullvad device; returns its addresses. Token never stored."""
    existing = _state_get(services, "device")
    if isinstance(existing, dict) and existing.get("pubkey") == public_key and existing.get("ipv4_address"):
        return existing
    token = _obtain_token(services, cfg)
    status, data = _request(
        services, cfg, "POST", DEVICES_URL,
        payload={"pubkey": public_key, "hijack_dns": cfg.hijack_dns},
        headers={"Authorization": f"Bearer {token}"},
    )
    if status != 201 or not isinstance(data, dict) or not data.get("ipv4_address"):
        detail = ""
        if isinstance(data, dict):
            detail = str(data.get("detail") or data.get("message") or "")[:200]
        raise MullvadError(f"Mullvad device registration failed (HTTP {status})" + (f": {detail}" if detail else ""))
    record = {
        "name": data.get("name", ""),
        "pubkey": public_key,
        "ipv4_address": data.get("ipv4_address", ""),
        "ipv6_address": data.get("ipv6_address", ""),
        "hijack_dns": bool(data.get("hijack_dns", cfg.hijack_dns)),
    }
    _state_set(services, "device", record)
    return record


def _render_config(cfg: MullvadConfig, private_key: str, device: dict[str, Any], relay: dict[str, Any]) -> str:
    lines = [
        "[Interface]",
        f"PrivateKey = {private_key}",
        f"Address = {device['ipv4_address']}, {device['ipv6_address']}".rstrip(", "),
    ]
    if cfg.hijack_dns:
        lines.append("DNS = 10.64.0.1")
    lines += [
        "",
        "[Peer]",
        f"PublicKey = {relay['public_key']}",
        "AllowedIPs = 0.0.0.0/0, ::/0",
        f"Endpoint = {relay['ipv4_addr_in']}:{cfg.relay_port}",
        "PersistentKeepalive = 25",
    ]
    return "\n".join(lines) + "\n"


def _setup_wireguard(services, cfg: MullvadConfig, overrides: dict[str, Any]) -> dict[str, Any]:
    if not have("wg-quick"):
        raise MullvadError("wg-quick not found — install wireguard-tools or the Mullvad app")
    _require_account(cfg)
    private, public = _keypair(services)
    device = _register_device(services, cfg, public)
    data = fetch_relays(services)
    picked = pick_relay(data, cfg)
    relay = picked["relay"]
    config_text = _render_config(cfg, private, device, relay)
    path = Path(cfg.config_path)
    _atomic_write(path, config_text)
    return {
        "backend": "wireguard",
        "config": str(path),
        "interface": cfg.interface,
        "device_name": device.get("name", ""),
        "relay": relay.get("hostname", ""),
        "country": picked["country_code"],
        "city": picked["city_code"],
        "endpoint": f"{relay.get('ipv4_addr_in')}:{cfg.relay_port}",
        "overrides": overrides,
    }


# ── CLI backend ─────────────────────────────────────────────────────────────


def _parse_json_object(text: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text or ""):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
        except (ValueError, json.JSONDecodeError):
            continue
        if isinstance(value, dict):
            return value
    raise MullvadError("could not read the Mullvad CLI's JSON output")


def _cli_status() -> dict[str, Any]:
    proc = run(["mullvad", "status", "-j"], timeout=30)
    if proc.returncode != 0:
        fallback = run(["mullvad", "status"], timeout=30)
        text = fallback.stdout or ""
        return {"backend": "cli", "state": "unknown", "detail": " ".join(text.split())[:300]}
    data = _parse_json_object(proc.stdout or "")
    state = data.get("connection_state") or ""
    if isinstance(data.get("tunnel_state"), dict):
        state = state or str(data["tunnel_state"].get("state") or "")
    location: dict[str, Any] = {}
    tunnel = data.get("tunnel_state") if isinstance(data.get("tunnel_state"), dict) else {}
    endpoint = (tunnel or {}).get("endpoint") or {}
    if isinstance(endpoint, dict):
        location = {
            "country": endpoint.get("country", ""),
            "city": endpoint.get("city", ""),
            "hostname": endpoint.get("hostname", ""),
            "address": endpoint.get("address", ""),
        }
    return {"backend": "cli", "state": state, "location": location}


def _setup_cli(services, cfg: MullvadConfig, overrides: dict[str, Any]) -> dict[str, Any]:
    actions: list[str] = []
    if cfg.account_number:
        _require_account(cfg)
        must(run(["mullvad", "account", "set", cfg.account_number], timeout=60), "mullvad account set")
        actions.append("account set")
    if cfg.country:
        must(run(["mullvad", "relay", "set", "country", cfg.country], timeout=60), "mullvad relay set country")
        actions.append(f"country {cfg.country}")
    if cfg.city:
        must(run(["mullvad", "relay", "set", "city", cfg.city], timeout=60), "mullvad relay set city")
        actions.append(f"city {cfg.city}")
    if cfg.hostname:
        must(run(["mullvad", "relay", "set", "hostname", cfg.hostname], timeout=60), "mullvad relay set hostname")
        actions.append(f"hostname {cfg.hostname}")
    return {"backend": "cli", "actions": actions, "overrides": overrides}


# ── public operations ───────────────────────────────────────────────────────


def backend_name() -> str:
    return "cli" if have("mullvad") else "wireguard"


def _apply_overrides(cfg: MullvadConfig, overrides: dict[str, Any] | None) -> MullvadConfig:
    if not overrides:
        return cfg
    merged = dict(vars(cfg))
    for key in ("country", "city", "hostname"):
        if overrides.get(key):
            merged[key] = str(overrides[key]).strip().lower()
    return MullvadConfig(**merged)


def setup(services, *, country: str | None = None, city: str | None = None, hostname: str | None = None) -> dict[str, Any]:
    cfg = read_config(services)
    overrides = {k: v for k, v in {"country": country, "city": city, "hostname": hostname}.items() if v}
    cfg = _apply_overrides(cfg, overrides)
    if backend_name() == "cli":
        return _setup_cli(services, cfg, overrides)
    return _setup_wireguard(services, cfg, overrides)


def up(services) -> dict[str, Any]:
    if backend_name() == "cli":
        must(run(["mullvad", "connect"], timeout=120), "mullvad connect")
        return {"backend": "cli", "up": True}
    cfg = read_config(services)
    if not Path(cfg.config_path).is_file():
        raise MullvadError(f"no WireGuard config at {cfg.config_path} — run mullvad_setup first")
    if not have("wg-quick"):
        raise MullvadError("wg-quick not found — install wireguard-tools or the Mullvad app")
    must(run(["wg-quick", "up", cfg.config_path], timeout=120), "wg-quick up")
    return {"backend": "wireguard", "up": True, "interface": cfg.interface}


def down(services) -> dict[str, Any]:
    if backend_name() == "cli":
        must(run(["mullvad", "disconnect"], timeout=120), "mullvad disconnect")
        return {"backend": "cli", "up": False}
    cfg = read_config(services)
    if not have("wg-quick"):
        raise MullvadError("wg-quick not found — install wireguard-tools or the Mullvad app")
    proc = run(["wg-quick", "down", cfg.config_path], timeout=120)
    if proc.returncode != 0 and "does not exist" not in (proc.stderr or "") and "not found" not in (proc.stderr or ""):
        must(proc, "wg-quick down")
    return {"backend": "wireguard", "up": False, "interface": cfg.interface}


def _wg_show(cfg: MullvadConfig) -> dict[str, Any] | None:
    if not have("wg"):
        return None
    proc = run(["wg", "show", cfg.interface], timeout=20)
    if proc.returncode != 0:
        return None
    info: dict[str, Any] = {"interface": cfg.interface}
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        for key, field in (("endpoint:", "endpoint"), ("latest handshake:", "latest_handshake"),
                           ("transfer:", "transfer"), ("peer:", "peer")):
            if line.startswith(key):
                info[field] = line[len(key):].strip()
    return info


def status(services) -> dict[str, Any]:
    cfg = read_config(services)
    if backend_name() == "cli":
        out = _cli_status()
        out["account_set"] = bool(cfg.account_number)
        return out
    device = _state_get(services, "device")
    shown = _wg_show(cfg)
    masked = ""
    if isinstance(device, dict) and device.get("name"):
        masked = str(device["name"])
    return {
        "backend": "wireguard",
        "configured": Path(cfg.config_path).is_file(),
        "config_path": cfg.config_path,
        "interface": cfg.interface,
        "up": shown is not None,
        "wg_show": shown,
        "device_name": masked,
        "account_set": bool(cfg.account_number),
        "country": cfg.country,
        "city": cfg.city,
        "hostname": cfg.hostname,
    }


def servers(services, *, refresh: bool = False) -> list[dict[str, Any]]:
    if backend_name() == "cli" and not refresh:
        # The CLI backend can still list relays from the public endpoint.
        pass
    return server_summary(services, refresh=refresh)
