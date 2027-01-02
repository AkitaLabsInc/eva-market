# Reticulum

Reticulum (RNS/LXMF) off-grid messaging for Eva. Works in a local simulator by default
(`transport: sim`); with the optional `rns` and `lxmf` Python packages and `transport: rns`
it creates/loads a local identity and exchanges LXMF messages over the interfaces you
configure. Every message and known identity is kept in one local SQLite store.

## Install

```sh
eva plugins install reticulum
eva plugins enable reticulum
```

Requires Eva 1.1+. Simulator needs only the Python standard library; real transport needs the
optional `rns` + `lxmf` packages.

## Tools (toolset `reticulum`)

| Tool | Purpose |
|---|---|
| `rns_send` | Send an LXMF message to a hex hash or known identity name; `body` ≤4000 chars, optional `title`, `kind`, `priority` |
| `rns_messages` | List messages filtered by direction, kind, status, since, limit |
| `rns_identities` | `list`, `add` (`identity` hash, `name`, `trusted`), `remove` |
| `rns_announce` | Register the local identity (default name `eva`) and announce it with `transport: rns` |
| `rns_status` | Transport/library availability, local identity hash/name, message counts, DB path |

CLI: `eva reticulum status | announce | send | messages | identities | sim inject | listen`.

## Transports (settings under `plugins.entries.reticulum.settings`)

| Key | Default | Notes |
|---|---|---|
| `transport` | `sim` | `sim` or `rns` |
| `identity_name` | `eva` | Local identity display name |
| `rns_config_dir` | `""` | Reticulum configdir; empty uses the library default |
| `storage_subdir` | `lxmf` | Subdirectory under plugin data for LXMF state |

- **sim**: local store only. Feed inbound with
  `eva reticulum sim inject --from <hash> --body "text" --title "t"`.
- **rns**: creates an identity in plugin data, registers an LXMF delivery destination, sends
  opportunistic LXMF and receives while `eva reticulum listen --seconds N` runs.

Destinations must be hex hashes (16–64 hex chars) or added identity names; unknown names are
rejected rather than guessed. Priorities: `emergency`, `high`, `normal`, `low`; body max 4000
chars, title max 200.

## Practices and Safety

- Never send secrets or personal data over unencrypted or open channels; prefer trusted
  destinations and short specific messages.
- Back up the identity file in plugin data — losing it changes your address.
- Announce sparingly (announces flood the mesh if looped).
- Failures are honest: `status: failed` carries the error; the simulator never pretends a
  message reached a network.

## Storage and Tests

`reticulum.db` (SQLite) under Eva's plugin data directory. Offline tests cover announce,
identities, send by name/hash, dedupe, sim inject and missing-library errors:

```sh
uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/reticulum/tests -q
```

## Related

Skills: `reticulum-ops`, `sentinel-ops`, `meshtastic-ops`. Apps: `sentinel`, `meshtastic`.
