# Soul Courier

Courier Eva's sealed **soul archive** to other devices — and pull it back when a new box needs to
become the same Eva.

A soul archive is what `eva profile export --seal` writes: the profile's `config.yaml`, `SOUL.md`,
memories, skills, scripts, cron, sessions and (when exported from a host) the `body/` journal,
sealed with the host's key file. Credentials stay out of it by design. Restoring is core's job:
`eva setup --import <archive>` (fresh box) or `eva profile import <archive> --name <name>`.

Soul Courier adds the courier around it: an archive folder, a key file, named targets and
one command to export-and-send (or pull) over **rsync**, **scp**, **Taildrop** (`tailscale file
cp`), **rclone** or a **local** folder (mounted share, USB disk, Syncthing folder, …).

## Install

From the catalog (once listed):

```bash
eva plugins install soul-courier
```

From a checkout or a git URL:

```bash
eva plugins install <git-url> --ref <40-char-sha>
```

## Commands

```text
eva soul-courier status                 archive folder, last export, targets and their last push
eva soul-courier export                 write a sealed soul archive now
eva soul-courier send [TARGET] [--fresh]
                                        push the newest archive (--fresh exports one first);
                                        no TARGET = every configured target
eva soul-courier target list
eva soul-courier target add NAME KIND DEST [--port N]
eva soul-courier target remove NAME
eva soul-courier pull TARGET            fetch the newest archive from a target into the archive folder
eva soul-courier key [PATH]             show or set the seal key file (a path is remembered in plugin state)
```

`KIND` is one of:

| kind | `DEST` | notes |
|---|---|---|
| `local` | a folder path | mounted share, USB disk, a Syncthing folder |
| `rsync` | `user@host:/path` (or `host:/path`) | SSH key auth; `BatchMode=yes`, optional `--port` |
| `scp` | `user@host:/path` | SSH key auth, optional `--port` |
| `taildrop` | a tailnet device name | needs `tailscale` running and logged in |
| `rclone` | `remote:path` | any rclone remote (S3, WebDAV, Drive, …) |

## Example

```bash
eva soul-courier target add nas rsync backup@nas:/srv/souls --port 2222
eva soul-courier target add usb local /mnt/usb/eva-souls
eva soul-courier target list
eva soul-courier send --fresh              # export, then push to nas + usb
eva soul-courier status
eva soul-courier pull nas                  # on the new box: fetch the newest archive
```

Weekly automation with Eva cron:

```bash
eva cron add "0 5 * * 0" "Run: eva soul-courier send --fresh" --name "Soul Courier"
```

## The key file

`export` seals the archive with `~/.config/eva-soul.key` (created 0600 on first use; override with
`eva soul-courier key PATH` or the plugin setting `key_file`). The path is remembered in plugin
state, so `eva plugins remove` / reinstall keeps it. Keep a copy of the key somewhere safe — **an
archive cannot be restored without it**:

```bash
eva setup --import eva-<host>-<date>-soul.tar.gz     # asks for the passphrase from the key file
```

When prompted, the passphrase is the contents of the key file. On a new box either carry the key
file across or decrypt there:

```bash
openssl enc -d -aes-256-cbc -pbkdf2 -in eva-<host>-<date>-soul.tar.gz -out soul.tar.gz -pass file:eva-soul.key
eva profile import soul.tar.gz --name restored
```

## Files

- Archives: the plugin's data dir under `archives/` (listed by `status`).
- Targets and last-send state: plugin state (JSON), no credentials stored.
- Nothing is uploaded anywhere except the targets you configure.

## License

MIT
