# MCP Serve for Eva

First-party [Eva](https://github.com/AkitaLabsInc/eva) plugin that runs Eva as a stdio MCP server.
Any MCP client (Claude Code, Claude Desktop, Cursor, Codex, your own harness) launches
`eva mcp-serve` and gets this profile's conversations as tools: list them, read their messages and
poll new message events over the MCP wire.

Converted from the retired Hermes official plugin (`mcp-serve` 1.1.0, formerly `hermes mcp serve`
in core) to Eva's plugin SDK. Conversation reads go through Eva's profile services
(`services.sessions`, the profile's `SessionReader`) — the plugin imports no Eva internals, reads
no profile files, runs no subprocesses, makes no network calls and stores no secrets.

**Read the "What is not served" section before installing:** the SDK this conversion targets has
no seam for sending messages, for the channel directory, or for exposing Eva's own tools, so those
parts of the pre-SDK plugin are not in this build.

## Install

From the Eva Market catalog:

```bash
eva plugins install mcp-serve --enable
```

Plugins are installed per profile: use `eva -p <profile> plugins install mcp-serve --enable` for
another profile (the server then serves that profile's conversations). The plugin has no
Python dependencies: the stdio MCP server is a small JSON-RPC 2.0 implementation on the
standard library (MCP revisions 2025-06-18, 2025-03-26 and 2024-11-05), so it installs and
runs the same on NetBSD, FreeBSD, Linux, macOS and Windows.

`eva mcp-serve` needs the default `plugins.isolation: in_process`: a profile set to
`plugins.isolation: host` runs plugin commands in a child process whose stdin is `/dev/null` and
whose stdout is stderr, so the stdio MCP transport cannot work there.

## Connect an MCP client

```json
{
  "mcpServers": {
    "eva": {
      "command": "eva",
      "args": ["mcp-serve"]
    }
  }
}
```

Use `["-p", "<profile>", "mcp-serve"]` to serve another profile's conversations; the plugin must
be installed and enabled in that profile too. The server is stdio only: logs go to stderr, stdout
is the MCP wire.

**Coming from `hermes mcp serve` or `mcp-serve` 1.1.0?** Change `args` from `["mcp", "serve"]` to
`["mcp-serve"]` if you have not already. Conversation IDs are now `session_id` values (see
"Changes from the pre-SDK plugin"); event cursors keep the same `message_id * 1024` encoding, so a
cursor a client saved earlier still names the same message id. If the client fails with an
"invalid JSON" error before the handshake, an Eva notice (such as the stale-gateway update warning)
was printed on stdout — run `eva gateway restart` and retry.

## Tools

| Tool | What it does |
|---|---|
| `conversations_list` | This profile's conversations: `session_id`, platform (source), title, model, message count, last activity, optional preview |
| `conversation_get` | One conversation's details and recorded token usage |
| `messages_read` | Recent user and assistant messages of a conversation, in chronological order |
| `attachments_fetch` | File references (`MEDIA:` tags) in one message's text |
| `events_poll` / `events_wait` | New messages since a cursor, which survives a restart; `events_wait` long-polls |
| `channels_list` | **Not served** — see below |
| `messages_send` | **Not served** — see below |

`conversations_list` takes `platform`, `limit` (1–200) and `search` (title, preview or session ID).
`messages_read` takes `session_id` and `limit` (1–200); content is cut at 2,000 characters per
message, and tool rows and empty rows are not shown. `events_poll` and `events_wait` take
`after_cursor`, an optional `session_id` filter, and `limit` (or `timeout_ms`, up to 5 minutes).

Messages come from the profile's session store through `services.sessions`; headings and history up
to server launch are baselined, so events count from launch. The poller runs once a second, and
only once a client calls `events_poll` or `events_wait` — a client that only lists or reads costs
nothing while idle. Older history is read with `messages_read`. No gateway needs to be running
for any of the tools this build serves.

## What is not served

The pre-SDK plugin exposed three more surfaces. Each needs an Eva internal that the plugin SDK
does not offer; rather than import private modules or fake them, this build leaves them out and
the CLI says so.

| Missing surface | Old behaviour | Why it cannot be served through `hermes_sdk` |
|---|---|---|
| `messages_send` | Send text and up to four Base64 attachments to `platform:chat_id`, through Eva's own outbound sender | `Services` has no send-to-target method. `ctx.session.post(text)` reaches only the chat of the session the current call serves, and an `eva mcp-serve` process serves no session. `services.events.emit` reaches connected Eva clients only. |
| `channels_list` | List send targets from the gateway's `channel_directory.json` / routing index | Not exposed: `SessionReader.list()` returns `SessionInfo` (session ID, source, title, model, times, counts, preview) — no chat ID, chat type, display name or `session_key`. `services.policy.connected_platforms()` answers platform names only. |
| `--tools` / `--tools-only` | Expose Eva's web, vision, image generation, skills and TTS tools to the MCP client | `services.inventory()` lists `RegisteredTool(name, toolset, description)` with no input schema, so the MCP input schemas cannot be built; and `services.tools.call(name, args)` works only inside a running tool call (its grant belongs to that call), so a CLI-hosted server cannot dispatch tools. |

Accepting `--tools` or `--tools-only` prints an explanation and exits with status 1; it does not
start a server with a silently reduced tool list. `--accept-hooks` is accepted for compatibility
and has no effect without `--tools`.

## Options

```bash
eva mcp-serve                 # conversation reads and events over stdio
eva mcp-serve --verbose       # debug logging on stderr
eva mcp-serve --tools         # refused: see "What is not served"
eva mcp-serve --tools-only    # refused: see "What is not served"
```

## Changes from the pre-SDK plugin

- Conversation keys are `session_id` values; the old `session_key`, `chat_type`, `display_name`,
  `chat_name` and `user_name` fields are gone (not on `SessionInfo`).
- `conversations_list` reports `platform` (the session's source, such as `telegram`, `discord`,
  `cli`), `title`, `model`, `message_count`, `preview` and activity times.
- `messages_send` and `channels_list` are not served; `--tools` and `--tools-only` are refused.
- `attachments_fetch` reports `MEDIA:` file references in the message text. Inline image content
  blocks are not part of `SessionMessage`, so a picture sent without a caption does not appear.
- The poller ticks once a second instead of five times a second (every tick opens the profile's
  session store), and it watches the 25 most recently active conversations — which always includes
  any conversation that just received a message. The launch baseline reads the newest rows of the
  five newest conversations.
- No environment variables, settings or files of its own.

## Plugin disclosure

- Reads the serving profile's session store through Eva's `services.sessions` only; writes nothing.
- Runs no subprocesses, opens no sockets and makes no network requests of its own.
- Stores no keys and reads no environment variables (`requires_env` and `optional_env` are empty).
- The stdio MCP server it starts serves whatever file descriptors the client and Eva hand it:
  stdin/stdout are the MCP wire, stderr is logs.

## Development

Offline tests use the SDK `TestHost` with an in-memory `SessionReader`, and drive the MCP server
in memory over its stdio JSON-RPC loop — no `mcp` package, profile, gateway or database is
touched. Run them from an Eva checkout so `hermes_sdk` imports:

```bash
uv run --with pytest --no-project python -m pytest plugins/mcp-serve/tests -q
eva plugins manifest plugins/mcp-serve --check
eva plugins validate plugins/mcp-serve --require-sdk
```

Where `uv --with mcp` cannot build `cryptography` (NetBSD), point `PYTHONPATH` at Eva's own
environment site-packages instead.

## License

MIT. Converted to the Eva SDK from NousResearch's `hermes-official-plugins/mcp-serve` (MIT, formerly
`mcp_serve.py` in Hermes Agent core).
