# sentinel-bridge

Eva plugin `sentinel-bridge` — Path A post_tool_call hook and Path B SQLite scanner that turn perception app results into Sentinel events with policy filters. See `plugin.yaml`. Tests: `uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/sentinel-bridge/tests -q`.

## Delivery checks

Install Akita Labs’ event queue with `eva plugins install eva-sentinel` and the bridge with `eva plugins install sentinel-bridge`. The event tool is `sentinel_emit`. The catalog name `sentinel` belongs to a separate community app.

Since 0.1.1, the bridge requires an acknowledged event ID, including for duplicates. A rejection, malformed reply or missing ID counts as an unsuccessful attempt. Check `sentinel_bridge_events` for pending and failed rows. A rejected reply does not trigger a second attempt through the CLI. The optional CLI fallback covers an unavailable nested tool call.
