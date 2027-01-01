"""Model-facing parameter models and tool handlers for Minutes.

The SDK declarations live in ``__init__.py``. Handlers validate and map failures
to ``ToolError`` with a stable ``reason`` detail; credentials never appear in
messages.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from . import conf
from .doc import render_markdown
from .errors import MinutesError
from .exporter import export_minutes
from .mailer import send_minutes_email
from .mindmap import build_mindmap
from .model import build_minutes
from .translator import translate_request

logger = logging.getLogger(__name__)

BUILD_DISCLOSURE = (
    "Minutes were structured deterministically from the content you supplied. "
    "The plugin does not summarise, invent decisions/actions or verify facts. "
    "Nothing was sent or written by minutes_build. Not legal advice."
)


class BuildParams(ToolParams):
    title: str = Field(description="Meeting or event title (required).")
    date: str | None = Field(default=None, description="Event date YYYY-MM-DD (ISO datetime with T/space and HH:MM also accepted).")
    time: str | None = Field(default=None, description="Start time HH:MM (24-hour) or H:MM AM/PM.")
    end_time: str | None = Field(default=None, description="Optional end time HH:MM.")
    timezone: str | None = Field(default=None, description="Timezone label, e.g. Europe/Berlin or UTC.")
    location: str | None = Field(default=None, description="Room, venue or address.")
    service: str | None = Field(default=None, description="Meeting platform/service, e.g. Zoom, Google Meet, Teams.")
    organizer: str | None = Field(default=None, description="Organizer name.")
    attendees: Any = Field(default=None, description="Attendees: list of names/objects, 'Name <email>' strings, or JSON/YAML text.")
    transcript: str | None = Field(default=None, description="Raw transcript text. Speaker turns and timestamps are parsed when present (Zoom/Teams/Meet, '[00:01:23] Alice:', 'Alice (00:01)', SRT/VTT).")
    chat_log: str | None = Field(default=None, description="Chat log text (e.g. '[14:02] Alice: ...' or 'Alice 2:03 PM' blocks).")
    notes: str | None = Field(default=None, description="Raw meeting notes; speaker turns are parsed if present, otherwise kept as a Notes section.")
    summary: str | None = Field(default=None, description="Agent-written summary. Omit and a deterministic count-based summary is derived (the plugin does not summarise).")
    agenda: Any = Field(default=None, description="Agenda items: list of strings or {item, presenter, duration_minutes}; JSON or YAML text accepted.")
    decisions: Any = Field(default=None, description="Decisions: list of strings or {decision, rationale, owner}; JSON or YAML text accepted.")
    actions: Any = Field(default=None, description="Action items: list of {action, owner, due, status} or 'Owner: action by YYYY-MM-DD' strings; JSON or YAML text accepted.")
    risks: Any = Field(default=None, description="Risks: list of strings or {risk, impact, likelihood, mitigation, owner}; JSON or YAML text accepted.")
    questions: Any = Field(default=None, description="Open questions: list of strings or {question, owner, status, answer}; JSON or YAML text accepted.")
    next_steps: Any = Field(default=None, description="Next steps: list of strings or {step, owner, due}; JSON or YAML text accepted. Derived from action items when omitted.")


class MindmapParams(ToolParams):
    minutes: Any = Field(default=None, description="Canonical minutes (JSON/YAML string or object), a minutes_build result, or a raw meeting spec.")
    outline: str | None = Field(default=None, description="Indented Markdown outline or '# Title' / '## Section' headings with '- item' bullets.")
    title: str | None = Field(default=None, description="Mindmap root title when the outline has none.")
    max_nodes: int | None = Field(default=None, ge=2, le=5000, description="Maximum nodes in the map (default: mindmap_max_nodes setting, 200).")


class ExportParams(ToolParams):
    minutes: Any = Field(default=None, description="Canonical minutes (JSON/YAML string or object), a minutes_build result, or a raw meeting spec.")
    markdown: str | None = Field(default=None, description="Markdown text to export instead of minutes.")
    format: Literal["markdown", "html", "pdf"] = Field(default="markdown", description="Output format: markdown (default), html (print-ready CSS) or pdf (pure-stdlib writer).")
    path: str | None = Field(default=None, description="Optional file path to write; checked with Eva's write policy. Content is returned inline regardless.")
    page_size: str | None = Field(default=None, description="PDF/HTML page size: A4 or Letter (default: pdf_page_size setting).")
    font_size: float | None = Field(default=None, description="PDF base font size in points, 6-24 (default: pdf_font_size setting, 10.5).")
    title: str | None = Field(default=None, description="Optional document title override (mainly with markdown input).")


class EmailParams(ToolParams):
    minutes: Any = Field(default=None, description="Canonical minutes (JSON/YAML string or object), a minutes_build result, or a raw meeting spec.")
    markdown: str | None = Field(default=None, description="Markdown text to email instead of minutes.")
    to: Any = Field(description="Recipient address or list of addresses (list of strings or comma-separated text).")
    cc: Any = Field(default=None, description="Optional Cc address list.")
    bcc: Any = Field(default=None, description="Optional Bcc address list (envelope only, not in headers).")
    subject: str | None = Field(default=None, description="Subject line; defaults to 'Minutes: <title>'.")
    body: str | None = Field(default=None, description="Plain-text body; defaults to a short cover note with the summary (or the markdown when no attachment is requested).")
    attach_markdown: bool = Field(default=True, description="Attach <slug>.md (default true).")
    attach_pdf: bool = Field(default=True, description="Attach <slug>.pdf made by the pure-stdlib PDF writer (default true).")


class TranslateParams(ToolParams):
    minutes: Any = Field(default=None, description="Canonical minutes (JSON/YAML string or object), a minutes_build result, or a raw meeting spec to translate.")
    text: str | None = Field(default=None, description="Plain text or Markdown to translate (Markdown structure is preserved).")
    target: str = Field(description="Target language code, e.g. es, de, fr, pt-BR.")
    source: str | None = Field(default=None, description="Source language code, or 'auto' (default) to auto-detect.")
    provider: str | None = Field(default=None, description="auto (default), libretranslate or deepl. Settings configure the endpoint/key.")


def _redacted(services: Services, text: str) -> str:
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(str(text))
        except Exception:  # noqa: BLE001
            return str(text)
    return str(text)


def _fail(services: Services, exc: BaseException, tool: str) -> ToolError:
    if isinstance(exc, ValueError):
        return ToolError(_redacted(services, str(exc) or "Invalid arguments."), {"reason": "invalid_arguments"})
    if isinstance(exc, MinutesError):
        return ToolError(_redacted(services, str(exc)), {"reason": exc.reason})
    logger.error("%s failed (%s)", tool, type(exc).__name__)
    return ToolError(f"{tool} failed ({type(exc).__name__}).", {"reason": "internal_error"})


def handle_build(services: Services, args: BuildParams) -> object:
    try:
        spec: dict[str, Any] = {
            "title": args.title,
            "date": args.date,
            "time": args.time,
            "end_time": args.end_time,
            "timezone": args.timezone,
            "location": args.location,
            "service": args.service,
            "organizer": args.organizer,
            "attendees": args.attendees,
            "transcript": args.transcript,
            "chat_log": args.chat_log,
            "notes": args.notes,
            "summary": args.summary,
            "agenda": args.agenda,
            "decisions": args.decisions,
            "actions": args.actions,
            "risks": args.risks,
            "questions": args.questions,
            "next_steps": args.next_steps,
        }
        minutes = build_minutes(spec)
        markdown = render_markdown(minutes)
        return {
            "title": minutes["title"],
            "minutes": minutes,
            "markdown": markdown,
            "counts": minutes["counts"],
            "source": minutes["source"],
            "warnings": minutes["warnings"],
            "disclosure": BUILD_DISCLOSURE,
        }
    except (ValueError, MinutesError) as exc:
        return _fail(services, exc, "minutes_build")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "minutes_build")


def handle_mindmap(services: Services, args: MindmapParams) -> object:
    try:
        max_nodes = args.max_nodes
        if max_nodes is None:
            max_nodes = conf.get_int(services, "mindmap_max_nodes", 200)
        return build_mindmap(
            minutes=args.minutes,
            outline=args.outline,
            title=args.title,
            max_nodes=max_nodes,
        )
    except (ValueError, MinutesError) as exc:
        return _fail(services, exc, "minutes_mindmap")
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        return _fail(services, exc, "minutes_mindmap")


def handle_export(services: Services, args: ExportParams) -> object:
    try:
        return export_minutes(
            services,
            minutes=args.minutes,
            markdown=args.markdown,
            format=args.format,
            path=args.path,
            page_size=args.page_size,
            font_size=args.font_size,
            title=args.title,
        )
    except (ValueError, MinutesError) as exc:
        return _fail(services, exc, "minutes_export")
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        return _fail(services, exc, "minutes_export")


def handle_email(services: Services, args: EmailParams) -> object:
    try:
        return send_minutes_email(
            services,
            minutes=args.minutes,
            markdown=args.markdown,
            to=args.to,
            cc=args.cc,
            bcc=args.bcc,
            subject=args.subject,
            body=args.body,
            attach_markdown=args.attach_markdown,
            attach_pdf=args.attach_pdf,
        )
    except (ValueError, MinutesError) as exc:
        return _fail(services, exc, "minutes_email")
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        return _fail(services, exc, "minutes_email")


def handle_translate(services: Services, args: TranslateParams) -> object:
    try:
        return translate_request(
            services,
            minutes=args.minutes,
            text=args.text,
            target=args.target,
            source=args.source,
            provider=args.provider,
        )
    except (ValueError, MinutesError) as exc:
        return _fail(services, exc, "minutes_translate")
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        return _fail(services, exc, "minutes_translate")
