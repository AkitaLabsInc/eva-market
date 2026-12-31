# Eva Market — first-party plugins

Plugins built and maintained by AkitaLabs for Eva. Everything here is a normal Eva plugin
directory (`plugin.yaml` + `__init__.py` + `README.md` + `tests/`), installable from the
[Eva Market catalog](https://github.com/AkitaLabsInc/eva/tree/main/plugin-catalog) by name.

| Plugin | What it does | Install |
|---|---|---|
| [Soul Courier](plugins/soul-courier/README.md) | Export Eva's sealed soul archive (`eva-<host>-<date>-soul.tar.gz`) and courier it to other devices over rsync, scp, Taildrop, rclone or a local folder; pull the newest archive back for `eva setup --import`. | `eva plugins install soul-courier` |

## Layout

```
plugins/
  <name>/            one complete Eva plugin (plugin.yaml, __init__.py, README.md, tests/)
scripts/validate_all.sh   run the catalog's validation gate over every plugin here
.github/workflows/validate.yml   the same check on push / pull request
```

## Validate a plugin

The gate is the one catalog CI runs:

```bash
eva plugins validate plugins/<name> --require-sdk
eva plugins validate plugins/<name> --catalog-entry path/to/plugin-catalog/<name>.yaml --require-sdk
scripts/validate_all.sh          # every plugin directory
```

## Publish a change / a new plugin

1. Edit or add the plugin directory, run `scripts/validate_all.sh`.
2. Commit here.
3. In `AkitaLabsInc/eva` add (or update) `plugin-catalog/<name>.yaml`:

   ```yaml
   repo: https://github.com/AkitaLabsInc/eva-market
   subdir: plugins/<name>
   sha: <40-char commit sha in this repo>
   ```

   and open the catalog PR. The entry pins the exact commit — bump `sha` in the same PR as every
   plugin change, exactly like any other catalog entry.

## Scope

First-party (AkitaLabs-owned) plugins live here. Community and third-party plugins keep their own
repositories and get their own catalog entries — see the catalog admission rules.

## License

MIT, unless a plugin's own `plugin.yaml` / `LICENSE` says otherwise.
