# CUPS Printers (cups-printers)

Eva plugin for **paper printers through CUPS** — the local Common Unix
Printing System client tools (`lpstat`, `lp`, `lpq`, `lpoptions`, `cancel`,
`cupsenable`, `cupsdisable`). Toolset `cups`, tools `cups_*`, CLI `eva cups …`.

> Not the 3D-printer plugin: [`printers`](../printers) drives OctoPrint /
> Moonraker 3D printers over HTTP (`printer_*` tools, `eva printers …`).
> This plugin never talks to OctoPrint/Moonraker, and the other plugin never
> talks to CUPS. If a job involves paper, labels or a queue, it is this one.

## Tools

| Tool | What it does |
| --- | --- |
| `cups_status` | Whether the CUPS scheduler is reachable (`lpstat -r`), default printer, queue count, which client binaries are present. When CUPS is absent it reports `server_reachable: false` with a hint instead of failing. |
| `cups_list` | Queues from `lpstat -p` (enabled/disabled, idle/printing, current job) with the `lpstat -d` default marked. |
| `cups_info` | One queue: `lpstat -l -p` long form plus parsed `lpoptions -p` defaults (make/model, `media` paper default, `sides`, URI, …) and the choice lists from `lpoptions -l`. |
| `cups_print` | `lp [-d printer] [-n copies] [-o k=v …] file` — **requires `confirm=true`**. Copies 1–99; options are allowlisted (see below); the file must be under the plugin data dir, profile home or workspace. |
| `cups_jobs` | Queued jobs from `lpstat -o` (falling back to `lpq -a`): job id, printer, owner, size, submitted/rank. Optional `printer` filter. |
| `cups_cancel` | `cancel <job-id>` or `cancel -a <printer>` — **requires `confirm=true`**. CUPS owns who may cancel whose job; its stderr is returned verbatim. |
| `cups_enable` / `cups_disable` | `cupsenable` / `cupsdisable <printer>` — **require `confirm=true`**; may need CUPS privileges, and any CUPS stderr is surfaced verbatim. |
| `cups_set_default` | `lpoptions -d <printer>` — **requires `confirm=true`**. |

Printer names are validated against `lpstat -p` output whenever CUPS
answers (an unknown queue is rejected instead of being handed to `lp`).
When the CUPS client tools are missing or the scheduler does not answer,
that check is skipped and the underlying CUPS error is reported honestly.

### Print options allowlist

Only these `lp -o` keys pass validation (values are restricted to a safe
character set; anything else is rejected before `lp` runs):
`media`, `sides`, `fit-to-page`, `scaling`, `number-up`,
`orientation-requested`, `print-quality`, `quality`, `print-color-mode`,
`ColorModel`, `Duplex`, `Paper`, `media-type`, `MediaType`, `InputSlot`,
`output-bin`, `job-hold-until`, `job-priority`, `page-ranges`, `mirror`,
`printer-resolution`, `Resolution`.

Typical values: `media=iso_a4_210x297mm` (or the printer's own paper name —
check `cups_info` choices), `sides=one-sided|two-sided-long-edge|two-sided-short-edge`,
`fit-to-page=true`, `number-up=2`.

## CLI

```sh
eva cups status [--json]
eva cups list [--json]
eva cups info PRINTER [--json]
eva cups print FILE [--printer P] [--copies N] [--options k=v,k=v] --confirm [--json]
eva cups jobs [--printer P] [--json]
eva cups cancel (--job ID [--printer P] | --printer P --all) --confirm [--json]
eva cups enable PRINTER --confirm [--json]
eva cups disable PRINTER --confirm [--json]
eva cups set-default PRINTER --confirm [--json]
```

Mutating commands without `--confirm` print an explanation and exit 1 —
they do not invoke CUPS at all.

## Installing CUPS

This plugin only drives the CUPS client tools; it does not install CUPS,
start `cupsd`, or create queues.

### NetBSD (pkgsrc)

```sh
pkgin install cups-base   # provides cupsd, lpstat, lp, cancel, cupsenable, …
```

- Config lives in `/usr/pkg/etc/cups` (the directory is created by the
  package; an empty one with no `cupsd.conf`/printers means CUPS is not
  set up yet).
- Enable and start the daemon with the pkgsrc rc.d script:
  `cupsd=YES` in `/etc/rc.conf`, then `/usr/pkg/etc/rc.d/cupsd start`
  (or `/etc/rc.d/cupsd …` if your rc.d path includes pkgsrc).
- CUPS binaries land in `/usr/pkg/bin`. **Mind the base-system namesakes:**
  NetBSD base ships `/usr/bin/lp` and `/usr/bin/lpq` from the old LPD
  spooler — those are *not* CUPS. Make sure `/usr/pkg/bin` precedes
  `/usr/bin` in `PATH` for the Eva process, or CUPS `lp` calls may go to
  the LPD client instead. (`cups_status` reports which binaries it found;
  a `lp` at `/usr/bin/lp` with no `lpstat` next to it means you are seeing
  the base-system tools.)

That split is exactly what this host showed at build time: `/usr/bin/lp`
and `/usr/bin/lpq` present, `lpstat`/`cancel`/`cupsenable`/`cupsdisable`/
`lpoptions` missing, `/usr/pkg/etc/cups` present but empty, and no `cupsd`
running — so `eva cups status` honestly reports CUPS unreachable until
`cups-base` is installed and the queue configured.

### Linux / macOS

Install the distro CUPS packages (`cups`, `cups-client`) and start
`cupsd` (systemd on most Linux distros; CUPS is built into macOS and
starts on demand). The client tools are then on `PATH`
(`/usr/bin/lpstat`, `/usr/sbin/cupsenable`, …).

### Adding a printer / discovering network printers

Adding queues (web UI at `http://localhost:631`, `lpadmin`, or the
distro print settings) is an operator task outside this plugin. For
driverless IPP printers on the LAN, CUPS ships discovery helpers —
`driverless` (Avahi/mDNS) and `ipptool` — which print a `lpadmin -p …`
command for a found printer. Discovery is intentionally **not** part of
this plugin's v1 tool surface; use those tools (or the CUPS web UI) to
create the queue first, then manage it here.

### USB printers

A USB paper printer needs the host to see the device: on NetBSD that
means the kernel USB stack plus the `usblp(4)`/`ulpt(4)` driver (or USB
passthrough into a VM/jail that runs CUPS), then a CUPS USB-backend
queue. This plugin can then print to it like any other queue; it does not
do USB passthrough or device claiming.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `timeout_seconds` | 15 | Per-command timeout for CUPS client tools (1–120). |

## Disclosure

- Runs the CUPS client binaries `lpstat`, `lp`, `lpq`, `lpoptions`,
  `cancel`, `cupsenable`, `cupsdisable` as **argv subprocesses — never a
  shell** (`shell=True` is not used anywhere).
- **Printing sends exactly the chosen file to exactly the chosen CUPS
  queue, and only on an explicitly confirmed call** (`confirm=true` /
  `--confirm`). CUPS itself then delivers the job to the printer over its
  own backend (USB/network); the plugin makes no network connections of
  its own beyond what CUPS does with that one job.
- Cancel/enable/disable/set-default change CUPS queue state, again only on
  confirmed calls. CUPS stderr — including permission failures such as
  cancelling another user's job — is returned verbatim.
- No files are written by the plugin, no credentials are stored, no
  telemetry, no background work, no self-updating.

## Tests (offline)

The lpstat/lpq/lpoptions parsers run against captured fixtures, and all
service/tool/CLI behaviour runs against an in-memory fake CUPS runner —
no `cupsd`, printer or spooler needed, and nothing is ever printed:

```sh
cd /srv/eva-agent
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done)
UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" python -m pytest /srv/eva-market/plugins/cups-printers/tests -q
```
