# Agenda

Agenda gives your Eva agent its own running todo list. Open items due within 24 hours are brought up in conversation each turn; everything else is one `agenda list` away — via the tool or the `eva agenda` CLI.

## Install

Once listed in the Eva Market:

```bash
eva plugins install agenda --enable
```

Until then, copy this directory into `$HERMES_HOME/plugins/agenda` and run `eva plugins enable agenda`.

Settings live under `plugins.entries.agenda.settings`; set them with `eva config set --force plugins.entries.agenda.settings.<key> <value>`:

| Key | Default | What it does |
| --- | --- | --- |
| `user_name` | `the user` | What the agent calls you. Empty means `the user`. |
| `timezone` | empty | IANA timezone for item times, e.g. `Asia/Tokyo`. Empty uses the machine's local timezone. |
| `max_tokens` | `300` | Cap on the per-turn injection (about 4 chars per token). Only items due within 24h are injected, at most 5. |
| `reminders` | `wake` | Hard-deadline reminders: `wake`, `cron` or `off`. See [Reminders](#reminders). |
| `cron_deliver` | `local` | Where `cron` reminders go, e.g. `telegram`, `discord`, `bot-chat` or `local`. |

Snooze and the per-turn list work with none of these set.

## What it does

- One `agenda` tool with the actions `list`, `add`, `done`, `drop`, `snooze`, `edit` and `search` (toolset `agenda`), mirrored by the CLI below.
- Every item has a `when` (today, tomorrow, this week, next week, a date or a time) and a `context` line saying why it matters, where it came from and the next step.
- Each turn, the `pre_llm_call` hook (`turn.before_start`) adds only items due within 24 hours to the turn as context: at most 5, one line each, capped by `max_tokens`. Overdue items also get their context line. When nothing is due — or items are only in the future, snoozed, or already done — it adds nothing. `agenda list` shows the rest.
- Snooze hides an item until a time. It then comes back into the list and the agent raises it the next time you talk, so no alarm is needed.
- Every change is timestamped. Done and dropped items move to an append-only archive the agent can search later.
- Hard deadlines (`remind_at`) can reach you even when you are not chatting. See [Reminders](#reminders).
- `max_tokens` (default 300) caps what gets added per turn. Item text is limited to 120 characters and context to 300.
- The full list is re-shown on the first turn of a chat, when it changes, or at most hourly; between those the hook sends a short "unchanged since last shown" line instead of repeating everything. Subagent turns get nothing.

## CLI

The same actions are available without the model:

```bash
eva agenda list
eva agenda add "File the report" +1h --context "Boss asked; attach the annexes."
eva agenda add "Flight check-in" 2027-03-01 --context "Opens 24h before departure" --remind-at "2027-02-28 09:00"
eva agenda snooze <id> --until +2h
eva agenda edit <id> --when tomorrow --context "Updated: annexes attached"
eva agenda done <id> --note "filed"
eva agenda drop <id> --note "no longer needed"
eva agenda search filed
```

`eva agenda` with no subcommand prints usage. CLI failures (a missing item, an invalid add) print the same message the tool returns and exit non-zero.

## Reminders

Hard-deadline reminders are one-shot jobs in Eva's own cron store, created through the SDK cron service (`services.cron.create` / `services.cron.remove`) under the name `agenda-reminder`:

- `reminders: wake` (default) — delivered to the chat where the item was set, when that chat can receive it (a messaging platform chat, or the Desktop/Web inbox). A local CLI/TUI session has no live-delivery channel, so a job created there runs and saves its output only.
- `reminders: cron` — delivered to `cron_deliver` (default `local`, which saves the output only).
- `reminders: off` — no reminder is scheduled.

Inside a cron run, creating a job needs `cron.allow_agent_scheduling`; without it the tool says the reminder was not set and the item is still saved (the due-item injection still brings it up next time you talk). Cancelling a reminder (done, drop, snooze, or a new `remind_at` on edit) removes the plugin's own job from Eva's cron list. No shell subprocess is started at all.

`remind_at` is only for hard deadlines that must fire even if the user is silent. The per-turn injection and snooze need no reminder at all.

## Disclosures

- `pre_llm_call` runs on every turn and adds up to `max_tokens` of due items, or nothing. Subagent turns get nothing.
- Data is stored in plaintext in the profile's plugin data directory for `agenda` (`services.data_dir`, normally `$HERMES_HOME/plugin-data/agenda/`): `open.json` for open items, `archive.jsonl` for closed ones (append-only) and `seen.json`, which records what each chat was last shown. No message text is stored.
- Hard-deadline reminders create/remove plugin-owned one-shot jobs in Eva's cron store (`agenda-reminder`) through `services.cron`; Eva's scheduler runs them like `eva cron` jobs. Nothing is created when `reminders: off`, and nothing is created inside a cron run unless `cron.allow_agent_scheduling` is on.
- No network calls, credentials, telemetry, subprocesses or background processes.

## Platforms and tests

Stdlib only (plus the SDK's own `pydantic`), no platform gates: works on NetBSD, FreeBSD and Linux. Time handling uses timezone-aware datetimes via stdlib `zoneinfo`.

Offline tests use `hermes_sdk.testing.TestHost` / `FakeServices` and a small fake cron service; run them from an Eva checkout with the populated runtime venv:

```bash
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done)
cd /srv/eva-agent
UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" python -m pytest /srv/eva-market/plugins/agenda/tests -q
```

## Implementation

Original Eva-first implementation: a typed entry record with a small file store (open list, append-only archive, per-chat seen cache), shared action handlers behind both the model tool and the `eva agenda` CLI, a due-digest renderer for the turn hook, and reminder scheduling through `services.cron`. The persisted row keys are kept stable so agendas written by earlier builds keep loading.
