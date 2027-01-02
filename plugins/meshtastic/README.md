# meshtastic

Eva plugin `meshtastic` — see `plugin.yaml` for the tool list and settings. Local SQLite state lives
under the profile plugin data directory. The simulator transport is the default; no network
traffic happens unless a real transport is explicitly configured.

Tests (offline): run from the Eva checkout with uv:
```sh
uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/meshtastic/tests -q
```
