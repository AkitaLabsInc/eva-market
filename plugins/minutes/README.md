# Minutes for Eva

Minutes is the deterministic meeting and event minutes studio for Eva (wave 3, meetings & comms). The agent supplies the content and the reasoning; Minutes structures it, renders it, exports it, turns it into a mindmap, emails it and translates it — reliably and offline-first, without calling a model itself.

It is deliberately **not** an AI summariser. You pass a title, date/time, attendees, a transcript / chat log / raw notes, and the agenda, decisions, actions, risks, questions and next steps you (the agent) worked out. Minutes parses speaker turns and timestamps, assigns `D1`/`A1`/`R1`/`Q1` ids, merges speakers found in the source into the attendee list, renders a complete Markdown document and canonical `eva.minutes/1` JSON — and never invents decisions or action items. A count-based summary is derived only when no summary is given, and that fact is flagged in `warnings`.

---

## Install and enable

```bash
eva plugins install <catalog-name> --enable          # from the Eva Market catalog
eva plugins validate /path/to/minutes --require-sdk
eva plugins doctor /path/to/minutes
```

In the first-party monorepo, validate from the plugin directory:

```bash
eva plugins validate /srv/eva-market/plugins/minutes --require-sdk
eva plugins manifest /srv/eva-market/plugins/minutes --check
eva plugins doctor /srv/eva-market/plugins/minutes
```

Pure standard-library Python plus the SDK (`hermes_sdk`); no third-party dependencies, no subprocesses, no background work, no telemetry, no self-updating. Works on NetBSD 11.1, FreeBSD, Linux and Adamantium (no OS-specific code).

---

## Tools (toolset `minutes`)

| Tool | Purpose |
| --- | --- |
| `minutes_build` | Structure a title, date/time, attendees and transcript/chat log/notes plus optional agenda, decisions, actions, risks, questions and next steps into canonical minutes JSON and Markdown |
| `minutes_mindmap` | Return Mermaid `mindmap` source, an indented Markdown outline and a self-contained offline collapsible HTML mindmap |
| `minutes_export` | Write minutes as Markdown, print-ready HTML or a pure-stdlib PDF to a path (and return the content inline) |
| `minutes_email` | Send the minutes via SMTP with Markdown and/or PDF attachments |
| `minutes_translate` | Translate minutes fields or Markdown text via LibreTranslate or DeepL, preserving Markdown structure, with a SQLite cache |

Every tool returns plain JSON on success; expected failures come back as `{"error": "...", "reason": "..."}` (a `ToolError` with a stable `reason`). Tool arguments are strict: unknown keys and wrong types are refused before the handler runs.

### `minutes_build`

| Argument | Type | Default | Meaning |
| --- | --- | --- | --- |
| `title` | string | — | Meeting or event title (required) |
| `date` | string | — | `YYYY-MM-DD`; `YYYY-MM-DDTHH:MM` or `YYYY-MM-DD HH:MM` also accepted (the time fills `time` when that is omitted) |
| `time`, `end_time` | string | — | `HH:MM` 24-hour or `H:MM AM/PM` |
| `timezone` | string | — | Label such as `Europe/Berlin` or `UTC` |
| `location`, `service`, `organizer` | string | — | Room/venue, platform (Zoom, Meet, Teams, …), organizer |
| `attendees` | list / string / object | — | Names, `"Name <email>"`, `"Name (Role)"`, `{name, email, role}` objects, or a name→email map; JSON/YAML text accepted |
| `transcript` | string | — | Transcript text (see formats below) |
| `chat_log` | string | — | Chat export text (clock timestamps) |
| `notes` | string | — | Raw notes; speaker turns are parsed if present, otherwise kept as a Notes section |
| `summary` | string | derived | Agent-written summary; omit to get a deterministic count-based summary (flagged in `warnings`) |
| `agenda` | list / JSON / YAML | — | Strings or `{item, presenter, duration_minutes}` |
| `decisions` | list / JSON / YAML | — | Strings or `{decision, rationale, owner}` |
| `actions` | list / JSON / YAML | — | `{action, owner, due, status}` or `"Owner: action by YYYY-MM-DD"` strings |
| `risks` | list / JSON / YAML | — | Strings or `{risk, impact, likelihood, mitigation, owner}` |
| `questions` | list / JSON / YAML | — | Strings or `{question, owner, status, answer}` |
| `next_steps` | list / JSON / YAML | derived | Strings or `{step, owner, due}`; derived from open action items when omitted |

Structured fields may be YAML text, JSON text, Python lists or objects. A field wrapped in its own key (`decisions: [...]` or YAML `decisions:` at the top) is unwrapped. For actions, the string form `"Bob Jones: Brief the sales team by 2027-02-20"` is split into owner `Bob Jones`, action `Brief the sales team`, due `2027-02-20`; a plain string stays an unowned, undated action.

Returns:

* `title`, `minutes` — the canonical document (schema `eva.minutes/1`), ready to pass to the other minutes tools.
* `markdown` — the full document: header (`Date`, `Time`, `Location`, `Service`, `Organizer`), `Attendees`, `Summary`, `Agenda`, `Decisions`, `Action items` (a table with ID, Action, Owner, Due, Status), `Risks`, `Open questions`, `Next steps`, and `Timeline` when timestamps exist / `Discussion` for untimed speaker turns / `Notes` for raw notes (a `Notes` section is shown alongside a timeline when you supplied both).
* `counts` — attendees, agenda, decisions, actions, risks, questions, next_steps, timeline.
* `source` — `kinds`, `speaker_turns`, `timestamps_found`, `characters`.
* `warnings` — derived-summary notice, action items missing an owner or due date, empty-source notices.
* `disclosure` — deterministic-generation disclaimer.

Canonical `minutes` shape:

```json
{
  "schema": "eva.minutes/1",
  "title": "Q1 Launch Sync",
  "event": {"date": "2027-01-15", "time": "14:00", "end_time": "15:00", "timezone": "UTC",
            "location": "Room 4", "service": "Zoom", "organizer": "Alice Smith",
            "when": "2027-01-15 14:00–15:00 UTC"},
  "attendees": [{"name": "Alice Smith", "email": "alice@example.com", "role": null,
                 "present": true, "source": "both", "turns": 2}],
  "summary": "…", "summary_source": "provided",
  "agenda": [{"item": "…", "presenter": "Alice Smith", "duration_minutes": 15}],
  "decisions": [{"id": "D1", "decision": "…", "rationale": "…", "owner": "Alice Smith"}],
  "actions": [{"id": "A1", "action": "…", "owner": "Priya Nair", "due": "2027-02-14", "status": "open"}],
  "risks": [{"id": "R1", "risk": "…", "impact": "high", "likelihood": "medium",
             "mitigation": "…", "owner": "Alice Smith"}],
  "questions": [{"id": "Q1", "question": "…", "owner": "Bob Jones", "status": "open", "answer": null}],
  "next_steps": [{"step": "…", "owner": "Alice Smith", "due": "2027-01-20"}],
  "next_steps_source": "provided",
  "timeline": [{"index": 1, "timestamp": "00:00:05", "seconds": 5,
                "speaker": "Alice Smith", "text": "…"}],
  "discussion": {"kind": "transcript", "has_timestamps": true, "turn_count": 3, "notes": null},
  "source": {"kinds": ["transcript"], "speaker_turns": 3, "timestamps_found": 3, "characters": 240},
  "counts": {"attendees": 3, "agenda": 2, "decisions": 1, "actions": 2, "risks": 1,
             "questions": 1, "next_steps": 1, "timeline": 3},
  "warnings": [],
  "generated_at": "2027-01-01T03:00:00Z",
  "generator": "Eva Minutes 0.1.0",
  "disclosure": "…"
}
```

Ids are assigned `D1`, `A1`, `R1`, `Q1` in order when missing; explicit ids are kept (a duplicate gets a fresh auto id). Speakers found in the transcript/chat log are added to attendees with `source: "transcript"` (or `"both"` when they were already listed) and a `turns` count.

#### Transcript, chat-log and notes formats

The parser extracts speaker turns and timestamps when the source has them, joins continuation lines to the current turn, and keeps unparsed text as a speakerless turn (or raw notes when nothing structured was found). It never invents a speaker.

| Shape | Example |
| --- | --- |
| Leading timestamp + speaker (Zoom/Teams/Meet) | `00:01:23 Alice Smith: Welcome.` or `00:01:23 - Alice Smith: Welcome.` |
| Bracketed timestamp | `[00:01:23] Alice: Welcome.` / `[14:02] Alice: Welcome.` |
| Speaker with timestamp in brackets | `Alice (00:01:23): Welcome.` / `Alice [00:01:23] Welcome.` |
| Speaker blocks (Slack/WhatsApp exports) | `Alice  2:03 PM` on its own line, text on the next lines |
| Chat lines with clock time | `[10:05] Alice: Hello` |
| Plain speaker lines | `Alice: Hello` (reserved labels like `Note:`, `Action:`, `Summary:` are never treated as speakers) |
| Timestamp-only lines (YouTube style) | `0:12` on its own line, text on the next line(s) |
| SubRip / WebVTT cues | `00:00:05,000 --> 00:00:08,000` followed by `<v Alice>Hello` or plain text |

Two-part timestamps are read as `MM:SS` elapsed time in transcripts and as `HH:MM` clock time in chat logs; with an `AM`/`PM` marker they are always clock time. `seconds` in the canonical timeline is the numeric reading. The original timestamp string is preserved for display.

### `minutes_mindmap`

| Argument | Type | Default | Meaning |
| --- | --- | --- | --- |
| `minutes` | object / JSON / YAML | — | Canonical minutes, a `minutes_build` result (`{"minutes": …}`), or a raw meeting spec |
| `outline` | string | — | Indented `- item` bullets, optionally under `# Title` / `## Section` headings |
| `title` | string | — | Root title for an outline that has none |
| `max_nodes` | int 2–5000 | setting `mindmap_max_nodes` (200) | Trim the tree; `truncated` and a warning flag when exceeded |

Give `minutes` or `outline`, not both. From minutes the map has Attendees, Summary (up to six sentences), Agenda, Decisions, Action items (`A1 — action (owner, due …)`), Risks, Open questions, Next steps and Timeline/Discussion/Notes (first 25 turns); empty sections are omitted.

Returns:

* `mermaid` — a `mindmap` source: `mindmap`, `root((Title))`, then indented plain labels. Brackets, parentheses, quotes, pipes and backticks are removed from labels so the diagram stays valid; labels are capped at 90 characters.
* `outline` — Markdown with `# Title` and indented `-` bullets.
* `html` — a complete self-contained page: inline CSS and JS, native `<details>/<summary>` collapsible nodes, **Expand all** / **Collapse all** buttons, an offline tree layout, and no CDN, web fonts, images or network requests. All labels are HTML-escaped.
* `title`, `source` (`minutes` / `outline`), `node_count`, `max_nodes`, `truncated`, `warnings`, `disclosure`.

### `minutes_export`

| Argument | Type | Default | Meaning |
| --- | --- | --- | --- |
| `minutes` | object / JSON / YAML | — | Canonical minutes, a `minutes_build` result, or a raw meeting spec |
| `markdown` | string | — | Markdown text to export instead of minutes |
| `format` | `markdown` / `html` / `pdf` | `markdown` | Output format |
| `path` | string | — | Optional file path; checked with Eva's write policy before writing; parent folders are created |
| `page_size` | `A4` / `Letter` | setting `pdf_page_size` (`A4`) | PDF page size and HTML `@page` size |
| `font_size` | float 6–24 | setting `pdf_font_size` (10.5) | PDF body font size |
| `title` | string | — | Title override, mainly with `markdown` input |

Give `minutes` or `markdown`, not both.

Returns `format`, `title`, `source` (`minutes` / `markdown`), `path`, `written`, `size_bytes`, `content` (full text for Markdown and HTML; `null` for PDF), `content_base64` (PDF bytes, for inline use), `encoding` (`utf-8` or `application/pdf`), plus `print_ready: true` for HTML or a `pdf` block for PDF, and `disclosure`.

**HTML** is a single self-contained, print-ready document: semantic sections, inline CSS, `@page { size: A4|Letter; margin: 16mm; }`, `@media print` rules (no background fills, avoid breaking headings/rows/items across pages, no external assets), and no scripts. Markdown input is converted with a small safe reader (headings, lists, tables, code fences, blockquotes, bold/italic/code/links); raw HTML is escaped, never passed through.

**PDF** is written by the plugin's own pure-stdlib PDF 1.4 writer:

* Standard `Helvetica` and `Helvetica-Bold` Type 1 fonts (`WinAnsiEncoding`, no font embedding, no font files), uncompressed content streams.
* Real **selectable/searchable text** (`Tj` text operators) laid out by the plugin: wrapped lines, headings with rules, metadata, bullets, numbered agenda, bold action-item titles with a muted `Owner · Due · Status` detail line, timeline entries, footer and `Page N of M` page numbers.
* Paginated **A4** (595.28 × 841.89 pt) or **Letter** (612 × 792 pt); margin from `pdf_margin_points` (default 54 pt), base size from `pdf_font_size` (default 10.5 pt).
* Characters outside Windows-1252 (for example emoji or CJK) are substituted with `?`; Windows-1252 characters such as `é`, `€`, `—` and `•` are kept. The `pdf.note` field states this in every result.
* No images, no OCR, no compression, no signatures, no tagged PDF/accessibility structure.

Writing to `path` returns a `ToolError` with reason `write_denied` when `services.policy.check_write` refuses the target, or `write_failed` on an OS error. Content is still computed before the write so inline use works without a path.

### `minutes_email`

| Argument | Type | Default | Meaning |
| --- | --- | --- | --- |
| `minutes` | object / JSON / YAML | — | Canonical minutes, a `minutes_build` result, or a raw meeting spec |
| `markdown` | string | — | Markdown text to email instead of minutes |
| `to` | list / string | — | Required recipient address(es); list or comma/semicolon-separated text |
| `cc`, `bcc` | list / string | — | Optional; `Bcc` is envelope-only (never in headers) |
| `subject` | string | `Minutes: <title>` | Single-line subject (newlines refused) |
| `body` | string | cover note | Plain-text body; default is a short cover note with the summary when attachments are on, or the full Markdown when both attachments are off |
| `attach_markdown`, `attach_pdf` | bool | `true` | Attach `minutes-<slug>.md` and/or `minutes-<slug>.pdf` (PDF from the same pure-stdlib writer) |

Give `minutes` or `markdown`, not both. Addresses are validated (a bad address or header newline returns `invalid_arguments` before any SMTP connection).

**SMTP settings** (`eva config set --force plugins.entries.minutes.settings.<key> <value>`):

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `smtp_host` | str | `""` | SMTP server hostname (required) |
| `smtp_port` | int | `587` | SMTP port (465 with `smtp_use_ssl`) |
| `smtp_user` | str | `""` | Login username; leave empty for an unauthenticated relay |
| `smtp_from` | str | `""` | From address (required, plain email) |
| `smtp_use_tls` | bool | `true` | STARTTLS after EHLO (when `smtp_use_ssl` is false) |
| `smtp_use_ssl` | bool | `false` | Implicit TLS (SMTPS); takes precedence over `smtp_use_tls` |
| `smtp_timeout_seconds` | int | `30` | Connect/send timeout, 5–120 s |

Host, port, user and from also fall back to `EVA_MINUTES_SMTP_HOST`, `EVA_MINUTES_SMTP_PORT`, `EVA_MINUTES_SMTP_USER` and `EVA_MINUTES_SMTP_FROM` when the setting is empty. The password is **only** read from the declared secret `EVA_MINUTES_SMTP_PASSWORD` through Eva's secrets service — put it in the profile's `.env`. `smtp_use_ssl` takes precedence if both TLS flags are true.

SMTP runs through Python's `smtplib` directly to the configured host (no other host is contacted). On success returns `sent`, `subject`, `from`, `to`, `cc`, `bcc`, `recipient_count`, `message_id`, `attachments` (`filename`, `content_type`, `size_bytes`), `smtp` (`host`, `port`, `security` = `ssl`/`starttls`/`none`, `authenticated`, `timeout_seconds`), `title`, `size_bytes` and `disclosure`.

Failure reasons:

* `smtp_not_configured` — message names the missing setting or secret (`smtp_host`, `smtp_from`, `EVA_MINUTES_SMTP_PASSWORD`, port/timeout range).
* `smtp_auth_failed` — login was rejected; message names `smtp_user` and `EVA_MINUTES_SMTP_PASSWORD`, never the password.
* `smtp_failed` — connection/timeout/TLS-not-supported/refused-recipient/other SMTP errors; message names host:port and a scrubbed reason. The configured password is replaced with `[redacted]` in every error string before it leaves the plugin.

### `minutes_translate`

| Argument | Type | Default | Meaning |
| --- | --- | --- | --- |
| `minutes` | object / JSON / YAML | — | Canonical minutes, a `minutes_build` result, or a raw meeting spec to translate |
| `text` | string | — | Plain text or Markdown to translate |
| `target` | string | — | Target language code (`es`, `de`, `fr`, `pt-BR`, …) |
| `source` | string | `auto` | Source language code, or `auto` |
| `provider` | `auto` / `libretranslate` / `deepl` | `auto` | Provider override |

Give `minutes` or `text`, not both.

**Provider selection** (settings `translate_provider` default `auto`):

1. `auto` → LibreTranslate when `libretranslate_url` is set, otherwise DeepL when `EVA_MINUTES_DEEPL_API_KEY` is set.
2. Explicit `provider="libretranslate"` requires `libretranslate_url`; explicit `provider="deepl"` requires the key.
3. Nothing configured → `ToolError` with reason `translate_not_configured` naming `libretranslate_url` and `EVA_MINUTES_DEEPL_API_KEY`.

**LibreTranslate-compatible endpoint:** `POST <libretranslate_url>/translate` with JSON `{"q": text, "source": "auto"|code, "target": code, "format": "text"}` through `services.http.request`. No API key is sent, so use a keyless or self-hosted endpoint; a key-protected public instance answers 403 and the error says so. Both `{"translatedText": "..."}` and `{"translations": [{"translatedText": "..."}]}` responses are accepted.

**DeepL:** `POST <deepl_api_url>` (default `https://api.deepl.com/v2/translate`; set `https://api-free.deepl.com/v2/translate` for a Free key) with JSON `{"text": [segments...], "target_lang": "ES"}` and `source_lang` when a source is given, up to 50 segments per request. The key is read from `EVA_MINUTES_DEEPL_API_KEY` via `services.secrets` and sent only as the `Authorization: DeepL-Auth-Key …` header — never in a URL, result or error message. Error mapping covers 403 (credentials), 404 (endpoint), 413 (too large), 429 (rate limit), 456 (quota) and 5xx (unavailable).

**Markdown preservation (text mode):** the translator keeps headings, list markers, blockquote markers, table pipes and separator rows, inline code spans, fenced code blocks, image syntax, URLs, HTML tags and `**bold**` markers, translating only the prose segments and link labels. Line structure and a trailing newline are preserved. Plain text is handled line by line.

**Minutes mode:** translates title, summary, agenda items, decisions + rationale, action items, risks (risk, impact, likelihood, mitigation), questions + answers, next steps and timeline text. Ids, owners, assignees, due dates, statuses, attendees, event fields, speakers, timestamps and structure are copied unchanged; `minutes.translation` records source/detected source, target, provider and translated_at; a translated Markdown document is returned too.

**Cache:** every non-empty segment is keyed by `sha256(provider, source, target, text)` and cached in `translations.sqlite3` under `services.data_dir` (table `translations`: key, provider, source, target, text_hash, translated, created_at). Repeat calls cost no HTTP request and report `cached_segments`. A cache failure is non-fatal: the warning appears in `warnings`, `cache.available` is false, and translation still works.

Returns `mode` (`minutes` / `text`), `provider`, `source`, `source_requested`, `detected_source`, `target`, translated `minutes` + `markdown` (minutes mode) or `text` (text mode), `segments`, `cached_segments`, `translated_segments`, `chars_sent`, `cache` (`path`, `hits`, `writes`, `available`), `warnings` and `disclosure`. Provider/HTTP/malformed-response failures return reason `translate_failed`.

---

## CLI

```text
eva minutes build     [--input SPEC.json|yaml] [--transcript FILE] [--notes TEXT]
                      [--title TEXT] [--date DATE] [--time TIME] [--location TEXT]
                      [--service TEXT] [--summary TEXT] [--format md|json] [--out PATH] [--json]
eva minutes mindmap   (--input MINUTES.json|yaml | --outline FILE | --outline-text TEXT)
                      [--title TEXT] [--format html|outline|mermaid] [--max-nodes N] [--out PATH] [--json]
eva minutes export    (--input MINUTES.json|yaml | --markdown FILE) --format markdown|html|pdf
                      [--out PATH] [--page-size A4|Letter] [--font-size N] [--title TEXT] [--json]
eva minutes email     (--input MINUTES.json|yaml | --markdown FILE) --to ADDR [--to ADDR]...
                      [--cc ADDR]... [--bcc ADDR]... [--subject TEXT] [--body TEXT]
                      [--no-md] [--no-pdf] [--json]
eva minutes translate (--input MINUTES.json|yaml | --text TEXT | --text-file FILE) --to LANG
                      [--from LANG] [--provider auto|libretranslate|deepl] [--out PATH] [--json]
```

* Input files (`--input`, `--transcript`, `--outline`, `--markdown`, `--text-file`) are read only after `services.policy.check_read` allows the path; `--out` writes only after `services.policy.check_write`. Files must be UTF-8 and at most 10 MiB.
* `build` with `--format md` prints Markdown; `--format json` prints canonical minutes JSON; `--json` prints the full tool result. `--transcript`/`--notes`/field flags override or extend the `--input` spec.
* `mindmap` prints the chosen format (`html` by default) or writes it with `--out`.
* `export` defaults to `pdf`; a PDF needs `--out PATH` (or `--json` to print base64).
* `email` prints a one-line delivery summary (or the full result with `--json`).
* `translate` prints translated Markdown (minutes input) or translated text, or writes it with `--out`.
* Every command exits with status 1 and a short message on errors (policy denial, bad input, SMTP/translation failure).

Examples:

```bash
eva minutes build --input ./launch_sync.yaml --out ./launch_sync.md
eva minutes build --transcript ./zoom_transcript.txt --title "Weekly Sync" \
    --summary "Team agreed to ship on May 1." --date 2027-01-15 --format json
eva minutes mindmap --input ./launch_sync.yaml --out ./launch_sync.html
eva minutes mindmap --outline ./outline.md --format mermaid
eva minutes export --input ./launch_sync.yaml --format pdf --out ./launch_sync.pdf --page-size Letter
eva minutes email --input ./launch_sync.yaml --to bob@example.com --cc carol@example.com \
    --subject "Q1 Launch Sync minutes"
eva minutes translate --input ./launch_sync.yaml --to es --out ./launch_sync.es.md
eva minutes translate --text "Hello **team**" --to de
```

Example meeting spec (`launch_sync.yaml`):

```yaml
title: Q1 Launch Sync
date: 2027-01-15
time: 14:00
end_time: 15:00
timezone: UTC
location: Room 4
service: Zoom
organizer: Alice Smith
attendees:
  - Alice Smith <alice@example.com>
  - Bob Jones (Product)
  - Priya Nair <priya@example.com>
summary: |
  The team confirmed the May 1 launch date and assigned the launch checklist.
agenda:
  - item: Review Q1 launch timeline
    presenter: Alice Smith
    duration_minutes: 15
  - Launch checklist and owners
decisions:
  - decision: Launch on May 1
    rationale: Venue and campaign window are confirmed
    owner: Alice Smith
actions:
  - action: Finalise launch checklist
    owner: Priya Nair
    due: 2027-02-14
  - "Bob Jones: Brief the sales team by 2027-02-20"
risks:
  - risk: Venue deposit deadline could slip
    impact: high
    likelihood: medium
    mitigation: Pay deposit this week
    owner: Alice Smith
questions:
  - question: Who signs off the press release?
    owner: Bob Jones
    status: open
next_steps:
  - step: Circulate the updated launch plan
    owner: Alice Smith
    due: 2027-01-20
transcript: |
  00:00:05 Alice Smith: Good morning everyone, thanks for joining the Q1 launch sync.
  00:00:18 Bob Jones: The venue is confirmed for May 1.
  00:01:02 Alice Smith: Let us record that as a decision.
```

The YAML reader is a small dependency-free subset: block mappings and sequences, flow `[a, b]` / `{k: v}` collections, quoted/plain scalars, comments, `---` markers, and literal `|` / folded `>` block scalars with `-`/`+` chomping. Anchors/aliases, tags, tabs for indentation and multi-line flow collections are rejected with a line-numbered error; JSON is accepted everywhere YAML is.

---

## Settings (`config_schema`)

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `smtp_host` | str | `""` | SMTP server hostname |
| `smtp_port` | int | `587` | SMTP port |
| `smtp_user` | str | `""` | SMTP username (empty = no login) |
| `smtp_from` | str | `""` | From address |
| `smtp_use_tls` | bool | `true` | STARTTLS |
| `smtp_use_ssl` | bool | `false` | Implicit TLS (takes precedence) |
| `smtp_timeout_seconds` | int | `30` | SMTP timeout (5–120) |
| `translate_provider` | str | `auto` | `auto`, `libretranslate` or `deepl` |
| `libretranslate_url` | str | `""` | Base URL of a LibreTranslate-compatible endpoint (no key sent) |
| `deepl_api_url` | str | `https://api.deepl.com/v2/translate` | DeepL endpoint (use `api-free.deepl.com` for Free keys) |
| `translate_timeout_seconds` | float | `20.0` | Translation HTTP timeout (5–120) |
| `pdf_page_size` | str | `A4` | Default PDF/HTML page size (`A4` or `Letter`) |
| `pdf_font_size` | float | `10.5` | PDF body font size (6–24) |
| `pdf_margin_points` | float | `54.0` | PDF margin in points (20–120) |
| `mindmap_max_nodes` | int | `200` | Default mindmap node cap (2–5000) |

Set a setting with:

```bash
eva config set --force plugins.entries.minutes.settings.smtp_host smtp.example.com
eva config set --force plugins.entries.minutes.settings.smtp_from minutes@example.com
eva config set --force plugins.entries.minutes.settings.smtp_user evabot
eva config set --force plugins.entries.minutes.settings.libretranslate_url http://localhost:5000
```

## Secrets (`optional_env`)

| Secret | Used by | Notes |
| --- | --- | --- |
| `EVA_MINUTES_SMTP_PASSWORD` | `minutes_email`, `eva minutes email` | Read through `services.secrets`; required only when `smtp_user` is set; never logged, returned or included in errors |
| `EVA_MINUTES_DEEPL_API_KEY` | `minutes_translate`, `eva minutes translate` | Read through `services.secrets`; sent only in the DeepL `Authorization` header |

Put them in the profile's `.env` secrets file (Eva's secrets store); declared `optional_env` names can also be saved through the plugin setup/secrets tooling. The host/port/user/from environment fallbacks (`EVA_MINUTES_SMTP_HOST`, `EVA_MINUTES_SMTP_PORT`, `EVA_MINUTES_SMTP_USER`, `EVA_MINUTES_SMTP_FROM`) are read from the process environment only when the corresponding setting is empty.

---

## Data sources, network and disclosure

* **No model calls.** Minutes never calls an LLM or any Eva core internal — only the public `hermes_sdk` and the standard library.
* **Network:** translation only, via `services.http.request` (POST JSON): to the `libretranslate_url` you configure, or to `api.deepl.com` / `api-free.deepl.com` when DeepL is selected. **Email:** `smtplib` connects only to the `smtp_host` you configure (STARTTLS/SSL/no TLS as configured) and sends the message to the addresses you supply.
* **Files written:** `minutes_export` and CLI `--out` write the file you name, after `services.policy.check_write`. The translation cache (`translations.sqlite3` in `services.data_dir`) is the only file written without a user-supplied path. Nothing else is written; no temp files, no logs, no subprocesses, no background jobs, no self-updating.
* **Files read:** CLI `--input`, `--transcript`, `--outline`, `--markdown`, `--text-file` read local UTF-8 files you name, after `services.policy.check_read` (10 MiB cap).
* **What leaves the machine:** the text you ask to translate (segment by segment; Markdown code blocks and URLs are not sent), and the email message with its attachments. Nothing else. The translation cache stays local.
* **Honesty:** minutes are generated deterministically from the supplied content and are not verified; derived summaries are counts only; PDFs contain selectable text from the standard fonts (no images/OCR, Windows-1252 only); machine translations can drift; email delivery depends on the SMTP server. Nothing here is legal advice.

---

## Storage

`translations.sqlite3` under the plugin data directory (`services.data_dir`):

* `translations` — `key` (sha256 of provider/source/target/text), `provider`, `source`, `target`, `text_hash`, `translated`, `created_at`.

No other state is kept.

---

## Development and tests

The suite is 100% offline: HTTP is served by an in-memory `FakeHttp` wired into `hermes_sdk.testing.FakeServices`, SMTP is a dependency-injected fake installed over `smtplib.SMTP` / `smtplib.SMTP_SSL` (no sockets), and all file work happens in pytest temp directories. Run it from the Eva checkout with the runtime interpreter (do not run `uv sync` or create a venv in `/srv/eva-agent`):

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/c4b83665aad36203/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/minutes/tests -q
```

Fixtures in `tests/fixtures/` are synthetic (made-up names at `@example.com`):

* `sample_spec.yaml`, `sample_spec.json` — full meeting specs (header, attendees, agenda, decisions, actions, risks, questions, next steps, transcript/chat log) in YAML and JSON.
* `sample_transcript.txt` — Zoom-style timestamped transcript.
* `sample_chat_log.txt` — bracketed-clock chat log.
* `sample_notes.txt` — raw notes without speaker structure.
* `sample_outline.md` — indented outline for mindmap tests.

Platform: pure standard-library Python (NetBSD 11.1 primary; FreeBSD, Linux and Adamantium compatible — no OS-specific code, no compiled extensions, no `platform.system()` gates).

---

## Limitations and deliberate scope choices

* **No summarisation, extraction or judgement.** Minutes structures what you give it. It will not find decisions in a transcript or write a narrative summary; pass `summary`, `decisions`, `actions` and the rest explicitly (the calling agent does that reasoning). Without them you get counts and a derived summary flagged in warnings.
* **Conservative transcript parsing.** Heuristic line shapes, not a full ASR diarisation format; unusual exports may fall back to a Discussion/Notes section. Two-part timestamps follow the transcript-vs-chat rule above. It does not convert timezones or compute durations.
* **YAML subset.** Anchors/aliases, tags, multi-line flow collections and tab indentation are rejected; use JSON for anything exotic.
* **PDF scope.** Page sizes A4/Letter, Helvetica/Helvetica-Bold, single column, no tables as grids (action items render as labelled entries), no images, no embedded fonts, no compression, no PDF/A, no tagged accessibility tree, Windows-1252 only (other characters become `?`). HTML export is the richer visual format.
* **PDF text is real text.** It is selectable and searchable in a PDF reader, but it is a plain layout produced from the supplied text — not a scan, not OCR, and not a facsimile of the HTML design.
* **SMTP only.** No OAuth2/XOAUTH2, no sendmail/provider APIs, no scheduling, no reading mailboxes, no bounce handling, no DKIM signing; STARTTLS, implicit TLS, or plain (for trusted local relays). Attachments are limited by your SMTP server's message size.
* **Translation.** LibreTranslate-compatible endpoints without an API key, or DeepL with an API key. No glossary/formality controls, no HTML-attribute translation, no streaming; `source=auto` caching is keyed on `auto` (a later explicit source is a separate cache entry). Machine translation quality varies.
* **Translation cache never expires or is pruned**; delete `translations.sqlite3` under the plugin data directory to reset it.
* **One document at a time.** No batch folders, no conference-recording ingestion (audio/video/PDF), no calendar integration, no multi-language parallel export.
* **Not legal advice.**

---

## Disclaimer

Minutes is a formatting, export, mindmap, email and translation tool. It does not summarise, verify or interpret facts, does not guarantee that minutes are complete or accurate, and does not provide legal, compliance or records-retention advice. You are responsible for reviewing any document, PDF, email or translation before relying on it or sending it.
