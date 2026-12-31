# MQTT as an Eva platform

Connects [Eva](https://github.com/AkitaLabsInc/eva) to an MQTT broker as a first-class
platform: one subscription, a per-topic policy, and a reply topic. The client ships inside
the plugin — standard library only, MQTT 3.1.1 and 5.0 over TCP or TLS — so nothing needs
to be installed and nothing is lost when an image update replaces the venv. It runs the
same on NetBSD, FreeBSD, Linux, macOS and Windows (no platform gates, no compiled
dependencies).

Adapted from [`JasonSwindle/hermes-mqtt`](https://github.com/JasonSwindle/hermes-mqtt)
(MIT) for the Eva plugin SDK. See `LICENSE` for the original copyright and permission
notice.

- **Inbound routes** — every message is matched to a policy: `deliver` renders the
  envelope into text and publishes it on the reply topic, `agent` starts an Eva turn,
  `job` fires an existing cron job via `eva cron run`, `drop` counts it. Anything
  unmatched is dropped, never escalated.
- **Outbound** — replies are published as JSON envelopes to `publish_topic` (default
  `eva/out`), deliberately outside the consumed namespace so a reply can never be
  re-consumed by this adapter.
- **No dependencies** — CONNECT/SUBSCRIBE/PUBLISH at QoS 0–1, keepalive, reconnect, TLS
  (`mqtts://`, verified by default, optional private CA and mTLS), and the v5 limits a
  broker actually enforces (Receive Maximum, Maximum Packet Size, Maximum QoS, Retain
  Available).

## At a glance

| | |
|---|---|
| Plugin name | `mqtt` |
| Registered platform | `mqtt` — the key under `platforms:` |
| Kind | `platform` — one gateway adapter: no tools, no hooks |
| Eva | 1.1.0 or newer (`requires_hermes` floor) |
| Dependencies | none — standard library only |
| Protocols | MQTT 3.1.1 (level 4) and 5.0 (level 5), QoS 0–1 |
| Transport | TCP, or TLS (`mqtts://`, TLS 1.2+) with system/custom CA verification and optional mTLS |
| Platforms | NetBSD, FreeBSD, Linux, macOS, Windows (pure Python 3.11+) |
| Licence | MIT — original © Jason Swindle; Eva adaptation © Akita Labs |

## Install

From the Eva Market catalog (once listed):

```bash
eva plugins install mqtt --enable
```

Or from the monorepo checkout:

```bash
eva plugins install file:///path/to/eva-market --ref <40-char-sha> --enable
```

A manual copy into `$HERMES_HOME/plugins/mqtt` followed by `eva plugins enable mqtt` works
too. You also need a reachable broker (Mosquitto, EMQX, HiveMQ, …) and a dedicated user
for Eva.

## Configuration

Broker and routing settings live in the plugin's own settings
(`plugins.entries.mqtt.settings`, described by `config_schema` in `plugin.yaml`); the
password and other secrets live in the profile `.env` via `optional_env`. Settings can be
edited in the dashboard or with `eva config set`:

```bash
eva config set --force plugins.entries.mqtt.settings.url "mqtts://mqtt.example.com:8883"
eva config set --force plugins.entries.mqtt.settings.username "eva"
eva config set --force plugins.entries.mqtt.settings.subscribe "events/#"
eva config set --force plugins.entries.mqtt.settings.publish_topic "eva/out"
```

Environment variables still work and override plugin settings (they are seeded into
`platforms.mqtt.extra`); the old `MQTT_HERMES_*` names remain supported as deprecated
aliases:

```bash
EVA_MQTT_URL=mqtts://mqtt.example.com:8883
EVA_MQTT_USER=eva
EVA_MQTT_PASSWORD=***                  # secret: profile .env / EVA_MQTT_PASSWORD
EVA_MQTT_ALLOWED_USERS=mqtt            # REQUIRED for inbound agent turns (see Disclosure)
# optional:
MQTT_SUBSCRIBE=events/#                # topic filter (default events/#)
EVA_MQTT_PROTOCOL=auto                 # auto (v5 then 3.1.1) | 5 | 3.1.1
MQTT_PUBLISH_TOPIC=eva/out             # reply topic
EVA_MQTT_HOME_CHANNEL=<chat-id>        # default chat id for cron deliver=mqtt
# TLS (only used when the url scheme is mqtts://):
EVA_MQTT_TLS_CA_FILE=/etc/eva/mqtt-ca.pem     # private CA bundle; omit for system trust
EVA_MQTT_TLS_CERT_FILE=/etc/eva/mqtt-client.pem  # mutual TLS, optional
EVA_MQTT_TLS_KEY_FILE=/etc/eva/mqtt-client.key
EVA_MQTT_TLS_KEY_PASSWORD=***          # only for an encrypted client key
# EVA_MQTT_TLS_SERVER_NAME=mqtt.internal  # cert name/SNI override (IP or proxy alias)
# EVA_MQTT_TLS_INSECURE=true            # UNSAFE: disables verification
```

The equivalent `platforms.mqtt.extra` keys (`url`, `username`, `subscribe`,
`publish_topic`, `protocol`, `accept_retained`, `topics`, `default`, `max_concurrent`,
`max_packet_bytes`, `max_render_chars`, `tls_*`) are also read, and win over plugin
settings.

Example routing table in plugin settings (YAML shown; `topics` and `default` are dicts):

```yaml
plugins:
  entries:
    mqtt:
      settings:
        url: mqtts://mqtt.example.com:8883
        username: eva
        subscribe: events/#
        publish_topic: eva/out
        protocol: auto
        accept_retained: false
        topics:
          "sensors.": {mode: deliver, deliver: mqtt, chat_id: home}
          "alerts.":  {mode: agent}
          "job.":     {mode: job, job_id: <cron job id or name>}
          # burst coalescing — agent/job only, opt-in:
          # "cloud.": {mode: agent, coalesce: 60, coalesce_max: 25}
        default: {mode: drop}
        max_concurrent: 4
        max_packet_bytes: 16777216
        max_render_chars: 65536
        tls_ca_file: /etc/eva/mqtt-ca.pem
        tls_cert_file: /etc/eva/mqtt-client.pem
        tls_key_file: /etc/eva/mqtt-client.key
        tls_server_name: mqtt.internal
        tls_insecure: false
```

Plugin settings values can also be set with `eva config set --force
plugins.entries.mqtt.settings.<key> <value>`; use the dashboard for the nested `topics`
and `default` policy mappings.

### Disclosure and trust boundary

- **One outbound broker connection** per gateway process, to the configured `url:port`
  (TCP or TLS). The plugin also makes a short-lived connection for `cron deliver=mqtt`
  (`standalone_send`). CA/certificate/key files are read from disk when configured.
- **Inbound authorization.** The broker authenticates the connection; the publisher is
  the bus, not a person. The Eva plugin SDK has no `trusted_inbound` flag, so the
  gateway's own sender allowlist gates turns: **set `EVA_MQTT_ALLOWED_USERS=mqtt`**
  (the synthetic sender id this adapter uses). While the allowlist is empty the gateway
  refuses every sender; `allowlist_suppresses_pairing` keeps unknown senders from
  pairing. Any publisher the broker ACL admits can therefore start agent turns for
  topics routed to `agent` — scope the broker account with an `acl_file` and keep the
  routing table tight. Nothing in the payload is trusted for authorization; agent events
  set `allow_gateway_control=False`, so payload text such as `/update` stays
  conversational.
- **job mode** spawns `eva cron run <job_id>` (falling back to `hermes`, then
  `python -m hermes_cli.main`) as a subprocess with `HERMES_HOME` set to the serving
  profile. The rendered event context is not forwarded: the SDK exposes no cron-trigger
  seam and a plugin cannot see cron jobs it did not create. The job's own prompt, skills
  and delivery settings apply.
- **deliver mode** cannot cross to another messaging platform: the SDK exposes no
  adapter-to-adapter send or home-channel lookup. `deliver: mqtt` publishes the rendered
  text on `publish_topic` as a normal reply envelope; any other target is reported as an
  unsupported configuration error.
- **No telemetry, no other network targets**: only the configured MQTT broker.

### TLS (`mqtts://`)

The scheme decides the transport — `mqtts://` (aliases `tls://`, `ssl://`) uses TLS on
port 8883 by default; `tcp://`/`mqtt://` stay plaintext on 1883. There is no flag to
enable TLS on a plaintext URL and no fallback from a failed handshake to plaintext.

- **Verification is on by default**: certificate chain against the system trust store, or
  against `tls_ca_file` **as the only trust anchor** when set, plus hostname checking
  against the URL host. Certificate/hostname failures are reported as `mqtt_tls_failed`;
  on a first connect they are fatal, on a reconnect they stay retryable so a rotated
  cert/CA can recover.
- **`tls_server_name`** sets the certificate name and SNI when the URL host is an IP or a
  proxy alias but the certificate is for a DNS name.
- **`tls_insecure: true`** turns verification off. It is a last-resort lab option: it logs
  a warning once per adapter and marks every connect log line as `TLS (verification
  disabled)`. It is never enabled implicitly.
- A TLS peer that closes cleanly *before CONNACK* after a good handshake is treated as a
  lost CONNACK, not a broken TLS stack: the MQTT protocol ladder may still try 3.1.1. If
  every level ends that way it is reported as `mqtt_tls_failed` and kept retryable.
  Record-level TLS alerts never fall back and never downgrade to plaintext.

### Modes — pick the cheapest one that works

| mode | what happens | cost |
| --- | --- | --- |
| `deliver` | renders the message to text and publishes it on `publish_topic` (`deliver: mqtt`; optional `chat_id` rides as `reply_to`) | **$0** — no agent, no tokens |
| `agent` | starts a real Eva turn with the rendered message as the prompt | one turn |
| `job` | fires an existing cron job (`job_id:`) through `eva cron run` | $0 (no agent context forwarded) |
| `drop` | counts it, logs once per topic | $0 |

**Unmatched topics are dropped**, never escalated.

### Keys are prefixes, longest wins

`"sensors."` matches `sensors.temp` and `sensors.temp.kitchen`. `"sensors.temp"` also
matches `sensors.temp.kitchen` — a prefix has no path boundary, so end the key with the
separator (`.`) when you mean one. Ties break toward the longer key; nothing matches →
`default`.

Matching uses the envelope's `topic` first (the producer's own name, e.g.
`sensors.temp`), then the wire topic (`events/sensors.temp`), then the wire topic with the
subscription prefix stripped.

### Templates

Default for `deliver`: `{topic}: {summary}`. Default for `agent`:
`MQTT event on {mqtt_topic} from {source} at {occurred_at}:\n{json}`. Default for `job` is
the same text as `deliver`: `{topic}: {summary}`.

Available: `{topic}`, `{mqtt_topic}`, `{source}`, `{event_id}`, `{occurred_at}`,
`{summary}`, `{json}` (producer payload, compact). Unknown keys render empty rather than
raising — a typo in a template must not lose an event.

### Bursts and cost

Every inbound message becomes its own action unless a policy opts into coalescing.
For `deliver` and `drop` that action is cheap; for `agent` and `job` it is not:

**Coalescing is opt-in, per policy, for `agent` and `job` only.** Messages matched to the
same prefix collect in one bucket, and one action receives the whole batch:

```yaml
topics:
  "cloud.":  {mode: job, job_id: c9efb999c13b, coalesce: 60, coalesce_max: 25}
  "alerts.": {mode: agent, coalesce: 15}
```

- `coalesce` — window in seconds, counted from the first message of the current batch.
  Absent or `0` leaves every message on the per-message path. Clamped to 0–3600.
- `coalesce_max` — flush early at this many messages; default 25, clamped to 2–1000,
  ignored when `coalesce` is absent or 0.
- Both keys are per policy — a `default:` policy included. `deliver` and `drop` ignore
  both keys; their messages are never batched.

A batch is one action:

- **One bucket per matched prefix**, not per leaf topic: `cloud.github.push` and
  `cloud.github.review` share a `cloud.` batch. Arrival order is preserved, duplicates are
  filtered before buffering, and an accepted retained message joins the bucket like any
  other. A `default:` policy has no prefix, so its bucket and log lines say `default`.
- **Flush** when the window elapses, when the batch reaches `coalesce_max` (a fresh window
  then starts), on `disconnect()` before the adapter reports disconnected, and on the
  fatal reconnect path. At most 256 buckets are live at once; creating the 257th flushes
  the oldest bucket immediately instead of dropping it.
- **One rendered string** per action — a header, then each event with the existing
  template for the mode (or the policy's `template`):

  ```
  N events on <prefix> in <window>s
  <rendered event 1>

  <rendered event 2>
  ```

  The total is capped at `max_render_chars`; a batch that does not fit is truncated with
  `… truncated: N more events not shown` and still dispatched. An `agent` gets one
  inbound message whose id is the first event's `event_id`.

**Counters count actions.** `_counts.agent` and `_counts.job` increment once per batch;
`coalesced_messages` counts the messages that entered a bucket, and a failed flush
increments `errors` once per batch.

## Behaviour

- **Dedupe** on `event_id`, 1 h / 4096 entries. MQTT is at-least-once; producers retry.
  Events without an `event_id` are all delivered — a content fingerprint would wrongly
  silence a periodic producer that publishes an identical body. Oversized ids are hashed
  before they reach the cache.
- **Own-topic guard**: only `publish_topic` and its descendants are ignored inbound, so a
  widened subscription can never consume this adapter's own replies — and a sibling topic
  such as `eva/state` is still routed normally.
- **Backpressure with counted drops**: inbound messages land in a bounded queue;
  `max_concurrent` worker slots cap concurrent actions. A full queue drops with a warning
  and a counter. QoS 1 is PUBACKed only after the message is queued (so an ack never
  promises a message the adapter threw away) and the keepalive runs in its own task, so a
  slow consumer cannot silence PINGREQ. A packet larger than `max_packet_bytes` (default
  16 MiB) ends the session instead of being buffered, and rendered text is capped at
  `max_render_chars` (default 64 KiB) with an explicit truncation marker.
- **Reconnect** with 2/5/15/30/60 s backoff and jitter. A refused credential, a refused
  subscription, or a permanent CONNACK refusal is fatal and reported to the gateway — it
  will not spin. A missing SUBACK or a dropped socket is transient and keeps retrying. A
  credential failure on a *reconnect* is reported retryable, so the gateway keeps
  watching for a fixed `.env`.
- **Protocol negotiation**: `auto` tries 5.0 then 3.1.1 over TCP or TLS, and falls back not
  just on CONNACK `0x84` but also when a 3.1.1-only broker answers with its own v3 CONNACK
  or just closes the socket.
- **Inbound validation**: a malformed packet ends the session instead of being routed —
  truncated frames, non-minimal lengths, invalid UTF-8/U+0000 topics, wildcard or empty
  PUBLISH topics, QoS 3 flag bits, unsupported topic aliases, duplicate CONNACK properties,
  session-present after Clean Start, and invalid fixed-header flags on control packets.
- **Agent session identity** comes from configuration, never the payload: a policy's
  `chat_id:` or the matched topic prefix (e.g. `alerts.`) keys the conversation, so a
  producer cannot create unbounded sessions by varying its topic. The inbound sender id
  is `mqtt` (the allowlist entry).
- **Offline gaps**: every connection is Clean Start with Session Expiry 0, so events the
  broker publishes while Eva is disconnected are not queued for it (retained publishes
  still replay unless `accept_retained` is false). Producers that cannot tolerate gaps
  should retain their messages.

## The client

`mqtt_client.py` is a self-contained client (stdlib only) that speaks **MQTT 3.1.1 (level
4)** and **MQTT 5.0 (level 5)**: CONNECT/CONNACK, SUBSCRIBE/SUBACK, PUBLISH/PUBACK at QoS
0–1, PINGREQ/PINGRESP, reconnect. `protocol: auto` (the default) tries 5.0 first and falls
back to 3.1.1 when the broker answers CONNACK `0x84`, answers with a v3 CONNACK, or
closes before CONNACK; pin it with `protocol: "5"` or `protocol: "3.1.1"`. A password
without a username is legal on 5.0 (3.1.1 still requires a username). On 5.0 it enforces
the broker's Receive Maximum, Maximum Packet Size, Maximum QoS and Retain Available, and
treats invalid limits (Receive Maximum 0, Maximum Packet Size 0, Maximum QoS above 1) as
protocol errors. It subscribes with Retain Handling 2 so retained messages never replay,
and malformed packets end the session instead of being routed. It also speaks TLS
(`mqtts://`, TLS 1.2+ with certificate and hostname verification, optional custom
CA/mTLS/insecure opt-in). Still no will, no QoS 2. The wire codecs live in
`mqtt_codec.py`; the session keeps the socket, TLS context, pump and keepalive.

## Tests

Offline tests (stdlib + fake broker on a loopback socket) run from the Eva checkout:

```bash
cd /srv/eva-agent
uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/mqtt/tests -q
```

On NetBSD, use the Eva install venv's site-packages via `PYTHONPATH` and ask `uv` only
for pytest (pydantic-core has no NetBSD 3.14 wheel):

```bash
SP=$(ls -d /srv/eva-home/installs/*/environments/*/venv/lib/python3.14/site-packages | head -1)
PYTHONPATH=/srv/eva-agent:$SP uv run --python /usr/pkg/bin/python3.14 --with pytest \
  pytest -q /srv/eva-market/plugins/mqtt/tests
```

The suite covers the wire codecs, the stdlib client against an independent fake broker,
routing/coalescing, TLS with throwaway fixture certificates (mTLS, encrypted key,
verification failures), an end-to-end broker→router leg, and the plugin manifest/SDK
declaration.

## Security

The client speaks **TCP or TLS**. Prefer `mqtts://` whenever the network is not fully
trusted: certificates and hostnames are verified by default, with an optional private CA,
mutual TLS, and an explicit `tls_insecure` opt-out that logs a warning. Plain `tcp://` is
still supported for a trusted LAN/loopback listener, and the broker account should be
scoped with an ACL rather than broker-wide rights. Inbound payloads are data, never
commands: agent-mode events cannot control the gateway and `/update` is disabled for this
platform. Inbound packets above `max_packet_bytes` are refused before allocation.
Set `EVA_MQTT_ALLOWED_USERS=mqtt` so the gateway admits only this platform's synthetic
sender.

## License

MIT — see [LICENSE](LICENSE). Original work Copyright (c) Jason Swindle
(`JasonSwindle/hermes-mqtt`); Eva SDK adaptation by Akita Labs.
