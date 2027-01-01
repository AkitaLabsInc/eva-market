# Tailscale

**Tailscale for Eva** — tailnet control through the official `tailscale` CLI. The plugin
stores no state of its own: tailscaled owns the configuration, and every state change is read
back from `tailscale status --json`.

The tools and CLI are hidden/unavailable when no `tailscale` binary is installed.

## Install

From the Eva Market (first-party, `AkitaLabsInc/eva-market`):

```bash
eva plugins install tailscale --enable
```

Or from a local checkout for development:

```bash
eva plugins validate ./plugins/tailscale --require-sdk
eva plugins doctor ./plugins/tailscale
```

Get the CLI on the host (one-time, root):

```bash
pkgin install tailscale    # NetBSD
pkg install tailscale      # FreeBSD
```

Make sure `tailscaled` is running (`service tailscaled start` on BSD, `systemctl start
tailscaled` on Linux) and the host is logged in (`tailscale up` once, interactively or with
an auth key).

## Settings

Set with `eva config set --force plugins.entries.tailscale.settings.<key> <value>`.

| Setting | Default | What it does |
|---|---|---|
| `hostname` | `""` | `--hostname` passed to `up` when set (empty = leave unchanged) |
| `accept_routes` | `false` | Pass `--accept-routes` on `up` |
| `exit_node` | `""` | Default exit node for `up` (hostname, IP or `auto:any`) |
| `exit_node_allow_lan_access` | `false` | Pass `--exit-node-allow-lan-access` on `up` |
| `advertise_exit_node` | `false` | Offer this node as an exit node (`--advertise-exit-node`) |
| `advertise_routes` | `""` | Comma-separated CIDR routes to advertise, e.g. `10.0.0.0/8,192.168.0.0/24` |
| `advertise_tags` | `""` | Comma-separated ACL tags, e.g. `tag:server,tag:prod` |
| `ssh` | `false` | Run the Tailscale SSH server (`--ssh`) |
| `shields_up` | `false` | Refuse incoming connections (`--shields-up`) |
| `up_timeout_seconds` | `30` | How long `up` waits for `Running` (1–300 s) |
| `ping_count` | `4` | Default pings for `tailscale_ping` (1–100) |
| `ping_timeout_seconds` | `5.0` | Default per-ping timeout (0.5–60 s) |
| `socket_path` | `""` | Non-default tailscaled socket (`--socket=<path>`) |

### Auth key

Non-interactive `up` uses an auth key from the optional secret **`EVA_TAILSCALE_AUTHKEY`**
(declared `optional_env`, prompted and stored in the profile's secret store). Legacy
`TAILSCALE_AUTHKEY` / `TS_AUTHKEY` environment variables are honoured as a fallback when the
Eva secret is unset.

The key is written to a `0600` temporary file and handed to `tailscale up` as
`--auth-key=file:<path>` so it never appears in process arguments, tool results or error
messages; the file is deleted as soon as the command returns. Set the secret with the plugin
prompt or `eva plugins configure tailscale` (or your usual secret workflow).

## Tools (toolset `tailscale`)

| Tool | Arguments | Returns |
|---|---|---|
| `tailscale_status` | — | `{installed, version, backend_state, online, hostname, dns_name, ips, os, relay, tags, tailnet, healthy, health, exit_node, peer_count, peers_online, auth_url, error}`. Never raises for a missing binary or stopped daemon — `error` is set instead. |
| `tailscale_devices` | `online_only?`, `tag?`, `include_self?` (true), `query?` | `{count, total, devices: [{id, hostname, dns_name, os, ips, ipv4, ipv6, online, active, is_self, relay, cur_addr, tags, exit_node, exit_node_option, last_seen}]}` |
| `tailscale_ping` | `target` (required), `count?`, `timeout_seconds?`, `until_direct?` (true) | `{target, ok, pongs, direct, via, latency_ms, best_latency_ms, results: [{node, ip, via, direct, latency_ms}], error, output}`. `ok=false` on no reply (not a ToolError). |
| `tailscale_serve` | `action?` (`status`\|`serve`\|`reset`), `target?`, `mode?` (`https`\|`http`), `port?`, `set_path?` | status: `{action, configured, entries, tcp, config}`; serve: `{action, served, target, mode, port, set_path, output}`; reset: `{action, reset}` |
| `tailscale_up` | `hostname?`, `accept_routes?`, `exit_node?`, `advertise_exit_node?`, `advertise_routes?`, `advertise_tags?`, `ssh?`, `shields_up?`, `exit_node_allow_lan_access?`, `reset?`, `timeout_seconds?` | `{up, daemon_started, hostname, flags, auth_key_used, backend_state, online, dns_name, ips, exit_node, auth_url}` (+ `status_error` if read-back failed) |
| `tailscale_down` | — | `{down, backend_state, online}` (+ `status_error`) |
| `tailscale_exit_node` | `action?` (`list`\|`use`\|`clear`), `target?`, `allow_lan_access?` | list: `{action, current, exit_nodes: [...], count}`; use/clear: `{action, changed, exit_node, allow_lan_access?, current, verified}` |
| `tailscale_send` | `path` (required), `device` (required) | `{sent, path, device, size_bytes, output}` |

Tool arguments are strict (`ToolParams`): unknown keys are rejected before the handler runs.
Service errors surface as `ToolError`.

## CLI

```bash
eva tailscale status [--json]                         # exit 1 when missing/stopped
eva tailscale devices [--online] [--tag TAG] [--no-self] [--query Q] [--json]
eva tailscale ping TARGET [--count N] [--timeout SEC] [--no-until-direct] [--json]
eva tailscale serve [status|reset|TARGET] [--https PORT] [--http PORT] [--set-path PATH] [--json]
eva tailscale up [--hostname H] [--accept-routes] [--exit-node NODE]
                 [--advertise-exit-node] [--advertise-routes CIDRS] [--advertise-tags TAGS]
                 [--ssh] [--shields-up] [--exit-node-allow-lan-access] [--reset]
                 [--timeout SEC] [--json]
eva tailscale down [--json]
eva tailscale exit-node [list|use TARGET|clear] [--allow-lan-access|--no-allow-lan-access] [--json]
eva tailscale send PATH DEVICE [--json]
```

`eva tailscale serve 3000` publishes `127.0.0.1:3000` over HTTPS 443 **within the tailnet**
(background; `--bg --yes`). `eva tailscale serve status` lists handlers; `... serve reset`
clears them. Funnel (public internet exposure) is deliberately not offered.

## Data sources and disclosure

- **Commands run:** the `tailscale` binary (`which` + usual system bin dirs) with argv arrays
  only — never a shell — as root, or through `sudo -n` when Eva is not root (if passwordless
  sudo is unavailable the operation fails with a clear message). `up` probes
  `tailscale status --json` and, when the daemon is unreachable, starts tailscaled with
  `systemctl start tailscaled` (Linux) or `service tailscaled start` / `/etc/rc.d/tailscaled
  start` (BSD).
- **Local socket:** the default tailscaled socket, or `socket_path` when set (`--socket=`).
- **State-changing actions:** `up`, `down`, `serve` (add/reset), `exit-node use|clear`, and
  `send` (an outbound file transfer over the tailnet). `serve` exposes a local target to
  every device in the tailnet; `exit-node use` routes this host's internet traffic through
  that node; `send` transmits the file's bytes to the target device with `tailscale file cp`.
- **Auth key:** read from `EVA_TAILSCALE_AUTHKEY` (or legacy env `TAILSCALE_AUTHKEY` /
  `TS_AUTHKEY`), written to a `0600` temp file, passed as `--auth-key=file:<path>`, deleted
  immediately, and scrubbed from any error message. Never stored by the plugin.
- **Network:** the plugin makes no HTTP requests of its own; all network traffic is
  tailscaled's. No telemetry, no state files, no background jobs. Nothing is written except
  the short-lived auth-key temp file.
- **`tailscale up` flag rule:** tailscale refuses to change settings unless every
  non-default flag is mentioned; the plugin passes exactly the flags you ask for and passes
  tailscale's error through. Use `reset=true` to reset unspecified settings to defaults, or
  manage individual preferences with `exit-node use|clear` (`tailscale set`).

## Platform notes

- Works on Linux, FreeBSD and NetBSD, including Akita Labs Adamantium. On NetBSD the
  `tailscale` package provides both `tailscale` and `tailscaled`; the rc.d script is
  `/etc/rc.d/tailscaled`.
- BSD `tailscale status` reports the NetBSD tun device as a userspace TUN (`TUN: false`);
  this plugin does not depend on kernel TUN details.
- `tailscale version` runs without root; everything else normally needs root or an operator
  configured on the tailscaled side. The plugin prefers root/sudo over asking the operator to
  reconfigure tailscaled.

## Tests

Offline (strict fake `tailscale` CLI — no subprocesses, no network):

```bash
cd /srv/eva-agent
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done)
UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" \
  python -m pytest /srv/eva-market/plugins/tailscale/tests -q
```

18 tests: status summary/CLI/tool, missing binary and stopped daemon, device filters,
ping direct/DERP/no-reply and validation, serve lifecycle and validation, up flags from
settings and arguments, auth-key temp file + secret scrubbing + legacy env fallback, daemon
autostart, down, exit-node list/use/clear, file send, sudo prefix + socket flag, platform
service-start argv, strict tool schema, and full tool/CLI registration.
