"""Minutes for Eva — the deterministic meeting and event minutes studio.

Five tools (toolset ``minutes``):

- ``minutes_build``      structure a title, date/time, attendees, location/service, a
                         transcript, chat log or raw notes (speaker turns and timestamps
                         parsed when present) and optional agenda/decisions/actions/risks/
                         questions into canonical minutes JSON and Markdown
- ``minutes_mindmap``    Mermaid ``mindmap`` source, indented Markdown outline and a
                         self-contained offline collapsible HTML mindmap from minutes or
                         an outline
- ``minutes_export``     write Markdown, print-ready HTML or a pure-stdlib PDF to a path
                         (plus content inline)
- ``minutes_email``      send the minutes over SMTP with Markdown and/or PDF attachments
- ``minutes_translate``  translate minutes or Markdown text via LibreTranslate or DeepL,
                         preserving Markdown structure and caching translations

CLI: ``eva minutes build | mindmap | export | email | translate``.

The agent supplies the content and reasoning; this plugin structures, renders,
exports, mindmaps, emails and translates it deterministically. It never calls a
model. Network access is only ``services.http.request`` (translation providers) and
stdlib ``smtplib`` (the SMTP server you configure). Files are written only to paths
you give (after Eva's write-policy check) and the translation cache lives under
``services.data_dir``. Nothing here is legal advice.
"""

from __future__ import annotations

from hermes_sdk import (
    CliArgument,
    CliContext,
    CliResult,
    Plugin,
    ToolCall,
    ToolError,
    ToolParams,
)

from . import cli as _cli
from . import tools as _tools
from .tools import (
    BuildParams,
    EmailParams,
    ExportParams,
    MindmapParams,
    TranslateParams,
)

plugin = Plugin()

TOOLSET = "minutes"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📝",
    summary="Structure a transcript, chat log or notes into canonical minutes JSON and Markdown",
)
def minutes_build(ctx: ToolCall, args: BuildParams) -> object:
    """Build canonical minutes JSON and Markdown from structured meeting input.

    You supply the reasoning (summary, decisions, actions, risks, questions); this
    tool parses sources, structures the document, assigns D1/A1/R1/Q1 ids and
    renders Markdown. It does not summarise or invent content.

    Inputs:
    - `title` (required), `date` (YYYY-MM-DD), `time`/`end_time` (HH:MM), `timezone`,
      `location`, `service` (Zoom/Meet/Teams/...), `organizer`.
    - `attendees`: list of names, "Name <email>" / "Name (Role)" strings or
      {name, email, role} objects (or JSON/YAML text). Speakers found in the
      transcript/chat log are added automatically with `source: "transcript"`.
    - Free text sources: `transcript`, `chat_log`, `notes` (any combination). The
      parser recognises `[00:01:23] Alice: ...`, `00:01:23 - Alice: ...`,
      `Alice (00:01:23): ...`, `Alice: ...`, `[14:02] Alice: ...`,
      `Alice  2:03 PM` blocks and SubRip/WebVTT cues; continuation lines join the
      current turn; unparsed text is kept as a speakerless turn or a Notes section.
    - `summary`: optional. Without one a deterministic count-based summary is
      derived and flagged in `warnings`.
    - Structured fields `agenda`, `decisions`, `actions`, `risks`, `questions`,
      `next_steps`: JSON/YAML strings, lists or objects. Actions accept
      {action, owner, due, status} or "Owner: action by YYYY-MM-DD" strings.
      Next steps are derived from open action items when omitted. Decision,
      action, risk and question ids are assigned when missing.

    Returns `title`, `minutes` (the canonical document to pass to the other Minutes
    tools), `markdown` (full document: header, attendees, summary, agenda,
    decisions, action items table, risks, open questions, next steps, and a
    Timeline when timestamps exist / Discussion for untimed speaker turns / Notes
    for raw notes), `counts`, `source` (kinds, speaker_turns, timestamps_found,
    characters), `warnings` and `disclosure`. Invalid date/time or unparseable
    JSON/YAML returns a ToolError with a `reason` code.
    """
    return _tools.handle_build(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗺️",
    summary="Mermaid mindmap, Markdown outline and offline collapsible HTML mindmap",
)
def minutes_mindmap(ctx: ToolCall, args: MindmapParams) -> object:
    """Turn minutes or an outline into three mindmap representations.

    Give `minutes` (canonical minutes JSON/YAML, a minutes_build result, or a raw
    meeting spec) or `outline` (indented `- item` bullets, optionally under
    `# Title` / `## Section` headings), not both. `title` overrides the root name;
    `max_nodes` (2-5000, default the mindmap_max_nodes setting of 200) trims the
    tree and sets `truncated`/`warnings` when exceeded.

    From minutes the map has Attendees, Summary (up to six sentences), Agenda,
    Decisions, Action items (id, action, owner, due), Risks, Open questions, Next
    steps and Timeline/Discussion/Notes; empty sections are omitted.

    Returns `title`, `source` ('minutes' or 'outline'), `mermaid` (a `mindmap`
    code block source with sanitised single-line labels), `outline` (Markdown with
    `# Title` and indented `-` bullets), `html` (a complete self-contained page
    with inline CSS and JS, native <details> collapsible nodes, Expand all /
    Collapse all buttons — no CDN, fonts, images or network requests), `node_count`,
    `max_nodes`, `truncated`, `warnings` and `disclosure`.
    """
    return _tools.handle_mindmap(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📄",
    summary="Export minutes as Markdown, print-ready HTML or pure-stdlib PDF, inline and/or to a path",
)
def minutes_export(ctx: ToolCall, args: ExportParams) -> object:
    """Render minutes as Markdown, HTML or PDF and optionally write the file.

    Give `minutes` (canonical JSON/YAML, a minutes_build result, or a raw meeting
    spec) or `markdown` text, not both. `format` is 'markdown', 'html' or 'pdf'.
    `path` (optional) is checked with Eva's write policy before the file is written;
    parent folders are created. Returned content is always available inline:
    `content` holds full text for markdown/HTML, and `content_base64` holds the PDF
    bytes (with `pdf` metadata: pages, page_size, font_size, margin_points, fonts,
    selectable_text, note).

    HTML is a single self-contained print-ready document (inline CSS, @page rule,
    @media print rules, tables, no scripts). The PDF is PDF 1.4 written by the
    plugin's pure-stdlib writer: standard Helvetica / Helvetica-Bold Type 1 fonts
    (WinAnsiEncoding), real selectable text, wrapped lines, headings, bullets,
    numbered agenda, action items with owner/due/status and page numbers on A4
    (default) or Letter. It has no images, no OCR and no font embedding; characters
    outside Windows-1252 are replaced with '?'. `page_size` (A4/Letter) and
    `font_size` (6-24 pt) override the pdf_page_size / pdf_font_size settings.

    Returns `format`, `title`, `source`, `path`, `written`, `size_bytes`,
    `content`, `content_base64`, `encoding`, plus `print_ready` (HTML) or `pdf`
    metadata, and `disclosure`. Write-policy denials return ToolError with reason
    'write_denied'.
    """
    return _tools.handle_export(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📧",
    summary="Email minutes via SMTP with Markdown and/or PDF attachments",
)
def minutes_email(ctx: ToolCall, args: EmailParams) -> object:
    """Send minutes by email through the SMTP server configured in plugin settings.

    Give `minutes` (canonical JSON/YAML, a minutes_build result, or a raw meeting
    spec) or `markdown` text, not both. `to` is required (list of addresses or
    comma-separated text); `cc` and `bcc` are optional (Bcc is envelope-only).
    `subject` defaults to "Minutes: <title>"; `body` defaults to a short cover note
    with the summary (or the full markdown when no attachment is requested).
    `attach_markdown` and `attach_pdf` (both default true) attach
    minutes-<slug>.md and minutes-<slug>.pdf built by the pure-stdlib PDF writer.

    SMTP configuration comes from plugin settings: smtp_host, smtp_port (default
    587), smtp_user, smtp_from, smtp_use_ssl (implicit TLS, takes precedence),
    smtp_use_tls (STARTTLS, default true), smtp_timeout_seconds; host/port/user/from
    also fall back to EVA_MINUTES_SMTP_* environment variables. The password is
    read only from the declared secret EVA_MINUTES_SMTP_PASSWORD and is never
    returned or placed in an error message. Missing configuration returns ToolError
    with reason 'smtp_not_configured' naming the exact setting or secret; failed
    authentication returns 'smtp_auth_failed'; network/server/recipient failures
    return 'smtp_failed'.

    On success returns `sent`, `subject`, `from`, `to`, `cc`, `bcc`,
    `recipient_count`, `message_id`, `attachments` [{filename, content_type,
    size_bytes}], `smtp` {host, port, security: 'ssl'|'starttls'|'none',
    authenticated, timeout_seconds}, `title`, `size_bytes` and `disclosure`.
    """
    return _tools.handle_email(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌍",
    summary="Translate minutes or Markdown text via LibreTranslate or DeepL, with cache",
)
def minutes_translate(ctx: ToolCall, args: TranslateParams) -> object:
    """Translate minutes or Markdown/plain text, preserving structure.

    Give exactly one of `minutes` (canonical JSON/YAML, a minutes_build result, or a
    raw meeting spec) or `text` (plain text or Markdown). `target` is required
    (e.g. es, de, fr, pt-BR); `source` defaults to 'auto'; `provider` is 'auto'
    (default), 'libretranslate' or 'deepl'.

    Providers come from plugin settings: `translate_provider` (auto,
    libretranslate, deepl), `libretranslate_url` (base URL of a
    LibreTranslate-compatible endpoint; POST <url>/translate with q/source/target/
    format=text; no API key is sent) and `deepl_api_url` (default
    https://api.deepl.com/v2/translate). DeepL uses the declared secret
    EVA_MINUTES_DEEPL_API_KEY (services.secrets) in the Authorization header only;
    the key never appears in URLs, results or errors. With nothing configured the
    ToolError reason is 'translate_not_configured' and names the setting/secret to
    set.

    Minutes mode translates the human-readable fields (title, summary, agenda
    items, decisions + rationale, actions, risks + impact/likelihood/mitigation,
    questions + answers, next steps, timeline text) and leaves ids, owners, dates,
    emails, speakers and structure untouched; returns `minutes` and regenerated
    `markdown`. Text mode preserves headings, list markers, blockquotes, table
    pipes, inline code, fenced code blocks, URLs, link labels and **bold** markers,
    translating prose segments only.

    Segments are de-duplicated and cached in translations.sqlite3 under
    services.data_dir (keyed by provider, source, target and text), so repeats cost
    no request. Returns `mode`, `provider`, `source`, `source_requested`,
    `detected_source`, `target`, translated `minutes`/`markdown` or `text`,
    `segments`, `cached_segments`, `translated_segments`, `chars_sent`, `cache`
    {path, hits, writes, available}, `warnings` and `disclosure`. Provider errors
    (HTTP status, quota, rate limit, bad key, malformed response) return ToolError
    with reason 'translate_failed'.
    """
    return _tools.handle_translate(ctx.services, args)


# ── CLI: eva minutes build | mindmap | export | email | translate ────────────


@plugin.cli_command("minutes", "Meeting minutes studio: build, mindmap, export, email, translate")
def minutes(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "minutes build",
    "Build canonical minutes and Markdown from a meeting spec, transcript or notes",
    arguments=(
        CliArgument("--input", help="Meeting spec file (JSON or YAML)"),
        CliArgument("--transcript", help="Transcript text file to parse"),
        CliArgument("--notes", help="Raw notes text"),
        CliArgument("--title", help="Meeting title override"),
        CliArgument("--date", help="Event date YYYY-MM-DD"),
        CliArgument("--time", help="Start time HH:MM"),
        CliArgument("--location", help="Location"),
        CliArgument("--service", help="Meeting service (Zoom, Meet, Teams, ...)"),
        CliArgument("--summary", help="Summary text"),
        CliArgument("--format", choices=("md", "json"), default="md", help="Output: md (default) or json canonical minutes"),
        CliArgument("--out", help="Write output to this path (policy-checked)"),
        CliArgument("--json", flag=True, help="Print the full tool result as JSON"),
    ),
)
def minutes_build_cli(ctx: CliContext, args) -> CliResult:
    return _cli.build(ctx, args)


@plugin.cli_command(
    "minutes mindmap",
    "Mermaid mindmap, Markdown outline and offline collapsible HTML",
    arguments=(
        CliArgument("--input", help="Minutes JSON/YAML file"),
        CliArgument("--outline", help="Outline file (Markdown bullets or headings)"),
        CliArgument("--outline-text", help="Outline text passed inline"),
        CliArgument("--title", help="Root title for an outline"),
        CliArgument("--format", choices=("html", "outline", "mermaid"), default="html", help="Output format (default html)"),
        CliArgument("--max-nodes", kind=int, help="Maximum nodes (2-5000)"),
        CliArgument("--out", help="Write output to this path (policy-checked)"),
        CliArgument("--json", flag=True, help="Print the full tool result as JSON"),
    ),
)
def minutes_mindmap_cli(ctx: CliContext, args) -> CliResult:
    return _cli.mindmap(ctx, args)


@plugin.cli_command(
    "minutes export",
    "Write minutes as Markdown, print-ready HTML or pure-stdlib PDF",
    arguments=(
        CliArgument("--input", help="Minutes JSON/YAML file"),
        CliArgument("--markdown", help="Markdown file to export instead of minutes"),
        CliArgument("--format", choices=("markdown", "html", "pdf"), default="pdf", help="Output format (default pdf)"),
        CliArgument("--out", help="Output file path (policy-checked)"),
        CliArgument("--page-size", choices=("A4", "Letter"), help="PDF/HTML page size"),
        CliArgument("--font-size", kind=float, help="PDF base font size in points (6-24)"),
        CliArgument("--title", help="Title override for markdown input"),
        CliArgument("--json", flag=True, help="Print the full tool result as JSON (includes PDF base64)"),
    ),
)
def minutes_export_cli(ctx: CliContext, args) -> CliResult:
    return _cli.export(ctx, args)


@plugin.cli_command(
    "minutes email",
    "Send minutes via SMTP with Markdown and/or PDF attachments",
    arguments=(
        CliArgument("--input", help="Minutes JSON/YAML file"),
        CliArgument("--markdown", help="Markdown file to send instead of minutes"),
        CliArgument("--to", repeat=True, help="Recipient address (repeatable)"),
        CliArgument("--cc", repeat=True, help="Cc address (repeatable)"),
        CliArgument("--bcc", repeat=True, help="Bcc address (repeatable)"),
        CliArgument("--subject", help="Subject line"),
        CliArgument("--body", help="Plain-text body"),
        CliArgument("--no-md", flag=True, help="Do not attach Markdown"),
        CliArgument("--no-pdf", flag=True, help="Do not attach PDF"),
        CliArgument("--json", flag=True, help="Print the full tool result as JSON"),
    ),
)
def minutes_email_cli(ctx: CliContext, args) -> CliResult:
    return _cli.email(ctx, args)


@plugin.cli_command(
    "minutes translate",
    "Translate minutes or Markdown text via LibreTranslate or DeepL",
    arguments=(
        CliArgument("--input", help="Minutes JSON/YAML file to translate"),
        CliArgument("--text", help="Plain text or Markdown to translate"),
        CliArgument("--text-file", help="File containing text/Markdown to translate"),
        CliArgument("--to", help="Target language code (required), e.g. es, de, fr"),
        CliArgument("--from", help="Source language code, or auto (default)"),
        CliArgument("--provider", choices=("auto", "libretranslate", "deepl"), default="auto", help="Provider (default auto)"),
        CliArgument("--out", help="Write translated Markdown/text to this path"),
        CliArgument("--json", flag=True, help="Print the full tool result as JSON"),
    ),
)
def minutes_translate_cli(ctx: CliContext, args) -> CliResult:
    return _cli.translate(ctx, args)


__all__ = [
    "BuildParams",
    "EmailParams",
    "ExportParams",
    "MindmapParams",
    "TOOLSET",
    "ToolError",
    "ToolParams",
    "TranslateParams",
    "minutes_build",
    "minutes_build_cli",
    "minutes_email",
    "minutes_email_cli",
    "minutes_export",
    "minutes_export_cli",
    "minutes_mindmap",
    "minutes_mindmap_cli",
    "minutes_translate",
    "minutes_translate_cli",
    "plugin",
]
