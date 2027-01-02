# Mullvad

**Mullvad VPN** for Eva, two backends behind one interface:

- **CLI backend** — when the official `mullvad` binary is installed (Adamantium ships it in
  its signed catalog), the plugin drives the daemon: account, relay selection, connect /
  disconnect, JSON status.
- **WireGuard backend** — otherwise it generates a `wg-quick` config the classic way:
  exchange the account number for an access token, register this host's WireGuard public key
  as a Mullvad device, pick a relay from Mullvad's public relays list, render the config, and
  bring the interface up/down with `wg-quick`. No app install needed — just `wireguard-tools`.

## Setup

```bash
eva config set --force plugins.entries.mullvad.settings.account_number 1234567890123456
eva config set --force plugins.entries.mullvad.settings.country ca        # optional
eva mullvad servers --country ca
eva mullvad setup        # CLI: sets account + relay · WireGuard: registers device, writes config
eva mullvad up
eva mullvad status
```

Existing installs: the WireGuard backend reuses its registered device and private key on
re-setup (stored `0600` under the profile's `mullvad/` directory), so re-running `setup`
with a different country/city/hostname just re-renders the config.

## CLI

```bash
eva mullvad status                       # backend, state, relay, device
eva mullvad servers [--country ca]       # relay countries/cities with active counts
eva mullvad setup [--country CC] [--city CODE] [--hostname HOST]
eva mullvad up                           # mullvad connect · wg-quick up
eva mullvad down                         # mullvad disconnect · wg-quick down
```

`--json` works on every command.

## Tools (toolset `mullvad`)

| Tool | Purpose |
|---|---|
| `mullvad_status` | Backend, connection state, device, configured relay |
| `mullvad_servers` | Relay countries/cities (cached; `refresh` refetches) |
| `mullvad_setup` | CLI: account + relay · WireGuard: token → device → config |
| `mullvad_up` / `mullvad_down` | Connect/disconnect on either backend |

## Settings

| Setting | Default | What it does |
|---|---|---|
| `account_number` | `""` | 16-digit Mullvad account number (Mullvad's only credential) |
| `country` / `city` / `hostname` | `""` | Preferred relay selection |
| `config_path` | `/etc/wireguard/mullvad.conf` | WireGuard config path (interface = basename) |
| `relay_port` | `51820` | Endpoint port in the generated config |
| `hijack_dns` | `false` | Register with Mullvad DNS hijacking; config sets `DNS = 10.64.0.1` |

## Behaviour & safety

- Access tokens are exchanged in memory for one setup call — never stored, never printed.
- The WireGuard private key lives in a `0600` file under the profile; the rendered config is
  `0600`. Both need root to install (`wg-quick` paths).
- The account number sits in Eva's config (that's how Mullvad works); treat the config file
  as sensitive.
- Kill switches, multihop and DAITA are daemon features: covered when the CLI backend runs,
  out of scope for the generated-config backend (document your firewall rules separately).
- On Adamantium: `sudo adam apps install mullvad` gives the CLI backend; the WireGuard
  backend works with `wireguard-tools` from the same catalog.

## Tests

```bash
uv run --python "$(command -v python3.14)" --with pytest pytest -q tests
```

66 offline tests (fake Mullvad API + fake command runner): relays v2 and v1 fixture
parsing (both shapes, malformed payloads), cache/refresh and v2→v1 fallback, relay
selection (country incl. `include_in_country`, city, hostname precedence, inactive/
keyless skips), WireGuard config generation from fake token-exchange responses
(structural asserts, hijack-DNS, custom relay port, token never stored or printed),
HTTP error mapping over byte bodies, account-number unset/malformed errors, CLI-backend
detection and command construction (status/up/down/connect, JSON + plain-text fallback),
WireGuard up/down/status parsing, and the CLI + tools.
