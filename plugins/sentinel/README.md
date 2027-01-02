# Eva Sentinel

Install with `eva plugins install eva-sentinel`. Use `eva sentinel status` to check the local store. The `sentinel` catalog entry belongs to a separate community plugin.

Record an event with `sentinel_emit`, review the resulting timeline with `sentinel_events` and inspect incidents with `sentinel_incidents`. Rules can put a notification in a local queue. Delivery requires a separate transport. [Sentinel Bridge](../sentinel-bridge/README.md) can supply events from other Eva apps.

## Upgrading an early Akita Labs copy

Version 0.1.1 gives the plugin its own install name. The CLI and tool names stay the same. If you installed Akita Labs’ original `sentinel` from this repository, back up the profile first and disable that copy before enabling `eva-sentinel`. With Eva stopped and the destination empty, copy only your Akita Labs `sentinel.db` and any SQLite sidecar files from the profile’s `plugin-data/sentinel/` to `plugin-data/eva-sentinel/`. Review settings under the new plugin name and verify the event count before retiring the old copy. Leave unrelated community installations alone.
