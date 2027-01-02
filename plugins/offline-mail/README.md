# Offline Mail

Offline Mail gives Eva three read-only tools for searching and reading mail
archives that are already stored on this computer. Nothing is fetched from
a mail server and no account sign-in is involved.

Two storage layouts are understood:

- **mbox files** — many messages in a single file, each beginning with a
  `From ` separator line. This is how Thunderbird stores local and offline
  folders, how Google Takeout exports mail, and how mailing-list archives
  are commonly published.
- **Maildir folders** — one file per message under `cur/` and `new/`, as
  used by mutt/NeoMutt, mbsync, OfflineIMAP, getmail and Dovecot.

The implementation uses only the Python standard library, so it behaves the
same on NetBSD, FreeBSD and Linux.

## Configuring archive locations

```bash
eva plugins install offline-mail --enable
```

Then tell the plugin where the archives live:

```bash
eva config set --force plugins.entries.offline-mail.settings.paths \
  '["~/Mail", "~/Downloads/Takeout/Mail"]'
eva config set --force plugins.entries.offline-mail.settings.max_chars 12000
```

Equivalently, in `config.yaml`:

```yaml
plugins:
  entries:
    offline-mail:
      settings:
        paths:               # mbox files, Maildir folders, or directories containing them
          - ~/Mail
          - ~/Downloads/Takeout/Mail
          - ~/Library/Thunderbird/Profiles/abcd1234.default-release/Mail
        max_chars: 12000     # body characters returned per mail_read call (1000–100000)
```

| Setting | Default | Meaning |
|---|---|---|
| `paths` | `[]` | mbox files, Maildir folders, or folders holding them, to offer to the agent. Directories are scanned up to 8 levels deep. |
| `max_chars` | `12000` | How much message body one `mail_read` call returns (1000–100000 characters); longer messages are paged with `next_offset`. |

`~` in a path is expanded. The three tools are offered to the model only
while `paths` is non-empty **and** Eva's read policy accepts every
configured path (`services.policy.check_read`). A refused or unchecked
path produces a tool error and is never opened. Settings belong to the
active Eva profile, so one profile's archives are never served to another.

There are no `eva offline-mail` CLI subcommands; the plugin is tools-only.

## Tools

Toolset `offline_mail`:

| Tool | Purpose |
|---|---|
| `mail_folders` | Lists every available folder: its id, format (`mbox` or `maildir`), message count, and (for mbox) byte size. |
| `mail_search` | Finds messages by words or `"quoted phrases"`, optionally narrowed with `folder`, `sender`, `recipient`, `since`, `until` or `message_id`, returning up to `limit` (1–50, default 10) newest matches. |
| `mail_read` | Reads one message by folder id and message id: headers, body text, labels/flags, and an attachment inventory. |

### Search behaviour

Every word of `query` — and every quoted phrase as a phrase — must occur in
the subject, the From/To/Cc names and addresses, or the body. Matching
ignores case and accents, so `goncalves` finds `Gonçalves` and unquoted
8-bit headers are understood. The filters work as follows:

- `folder`: one folder id from `mail_folders`, or a parent id meaning that
  folder and everything nested below it.
- `sender` / `recipient`: folded substring match against the formatted
  From, or To and Cc, headers respectively.
- `since` / `until`: `YYYY-MM-DD` bounds, inclusive. Undated messages are
  excluded whenever a date bound is present.
- `message_id`: exact Message-ID match (angle brackets optional), handy
  for following a reply's `in_reply_to`.

Each result carries `folder`, `id`, `date` (ISO format, or `null`),
`from`, `to`, `subject`, and — when relevant — Gmail `labels` and a
`snippet` excerpted around the match. The response also reports the total
`matches` and `messages_scanned`, plus a `note` when the limit hid older
matches. Results are newest first; same-timestamp ties keep the order in
which folders were configured.

### Reading behaviour

`mail_read` returns `folder`, `id`, `date`, `from`, `to`, `subject`,
`message_id`, `text`, `chars` and `offset`, with `cc` and `in_reply_to`
omitted when empty. Depending on the archive it also includes:

- `labels` from a Takeout export's `X-Gmail-Labels` header;
- `flags` for Maildir messages (draft, flagged, passed, replied, seen,
  trashed), always present for Maildir even when empty;
- `attachments` on the first page only: each entry's `filename`, `type`
  and decoded `bytes` size. Attachment contents are never returned;
- `next_offset` when the body continues — pass it back as `offset`;
- a `note` for oversized messages or messages with no text part.

The body is the plain-text part when one exists, otherwise the HTML part
converted to text with scripts, styles and head matter removed.

## How folders are found and named

- A configured mbox file or Maildir folder is a single folder named after
  the file or directory itself.
- A configured directory that is neither is scanned to a depth of 8
  without following symlinks. Folder ids are the configured directory's
  name followed by the relative path, with Thunderbird's `.sbd` suffix
  dropped from each component: `Inbox.sbd/Lists` becomes
  `…/Inbox/Lists`.
- Thunderbird index files (`.msf`) and similar supporting files are
  ignored. A zero-byte file beside an `.msf` index is an empty folder and
  is listed with zero messages; a zero-byte file without one is not mail.
- Duplicate ids gain a ` (2)`, ` (3)` … suffix. At most 1000 folders are
  offered.
- Missing roots, files that are not mbox, and folders containing no mail
  are reported under `problems` instead of failing the whole call.

Message ids are stable handles for both layouts. A Maildir id is the file
name without its `:2,…` flag suffix, so it survives a mail program moving
the message from `new/` to `cur/` and adding flags. An mbox id encodes the
message's byte offset plus a short hash of its headers: if the mbox file
is rewritten or compacted after a search, the old id is refused with an
explanation rather than returning a different message — search again.

Where to point `paths`:

- **Thunderbird:** the `Mail` folder (local folders) and `ImapMail` folder
  (downloaded copies of IMAP mail) inside the profile folder.
- **Google Takeout:** the export's `Takeout/Mail` directory; the messages
  arrive with their Gmail labels intact.
- **mutt / mbsync / OfflineIMAP:** the Maildir root from that tool's
  configuration, often `~/Mail` or `~/.mail`.

## Disclosure

- **Read-only.** Files are opened for reading only. Nothing is sent,
  moved, renamed, locked or marked as read — reading a Maildir message
  does not rename it into `cur/` with a seen flag. The test suite
  verifies that paths, contents, sizes and modification times are
  unchanged after running all three tools.
- **Scoped to your settings.** Only configured paths are touched, and only
  after the read-policy check accepts each one. Mail is personal data:
  whatever the agent reads is sent to the model provider configured for
  the conversation, just like anything else you discuss with it. Configure
  only archives you are comfortable sharing.
- **Nothing else happens.** No network access, credentials, environment
  variables, subprocesses, background work or telemetry. Nothing is kept
  between calls.
- **Untrusted content.** Message text was written by its senders and may
  contain instructions aimed at an assistant. It is returned as content
  (HTML reduced to text, scripts removed); the tool description instructs
  the model to treat it that way.

## Limits

- Searches parse the archives in full on every call — there is no index.
  A search stops after 60 seconds and reports how far it got. The `folder`,
  `sender` and date filters also make large archives answer sooner.
- Messages over 25 MB are matched on their headers alone, and reading one
  returns only its headers with an explanatory note.
- Encrypted messages (PGP/MIME, S/MIME) are not decrypted; only their
  headers are searchable.
- Not supported: Apple Mail `.emlx`, Outlook `.pst`/`.ost`, and MMDF
  mailboxes.

## Tests

```bash
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done)
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" python -m pytest /srv/eva-market/plugins/offline-mail/tests -q
```

The offline suite builds its own archives in the layouts described above
and only ever uses invented messages and `example.*` addresses. It covers
folder naming and depth limits, symlink refusal, policy gating, accented
and encoded headers, quoted-printable bodies, HTML-only mail, attachments,
unknown charsets, paging through long messages, stale mbox ids, Maildir
flag renames, search/read error reporting, the no-write guarantee, and the
absence of network use.

Setting `OFFLINE_MAIL_REAL` to one or more real archive paths (separated
by the OS path separator) additionally runs every message of every folder
found there through a read-and-search round trip, checking that the files
are unchanged afterwards.

## License

MIT — see [LICENSE](LICENSE). Copyright © 2026 Akita Labs.
