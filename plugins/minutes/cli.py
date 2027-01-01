"""CLI handlers for ``eva minutes build|mindmap|export|email|translate``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from .doc import render_markdown
from .errors import MinutesError
from .exporter import export_minutes
from .files import read_text_file, write_bytes
from .mailer import send_minutes_email
from .mindmap import build_mindmap
from .model import build_minutes, parse_document
from .translator import translate_request

ROOT_HELP = """Usage: eva minutes build|mindmap|export|email|translate ...
  build      Structure a meeting spec (JSON/YAML), transcript or notes into canonical minutes + Markdown
  mindmap    Mermaid mindmap, indented Markdown outline and offline collapsible HTML from minutes or an outline
  export     Write minutes as Markdown, print-ready HTML or pure-stdlib PDF
  email      Send minutes via SMTP with Markdown and/or PDF attachments
  translate  Translate minutes or Markdown text via LibreTranslate or DeepL (cached)
Minutes is deterministic: you supply the summary, decisions and actions; the plugin structures,
renders, exports, mindmaps, emails and translates them. Run `eva minutes <cmd> --help` for options.
Not legal advice."""


def _redacted(ctx: CliContext, text: str) -> str:
    redaction = getattr(ctx.services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(str(text))
        except Exception:  # noqa: BLE001
            return str(text)
    return str(text)


def _fail(ctx: CliContext, exc: BaseException, label: str) -> CliResult:
    if isinstance(exc, (ValueError, MinutesError)):
        return CliResult(_redacted(ctx, str(exc) or "Invalid arguments."), 1)
    return CliResult(f"{label} failed ({type(exc).__name__}).", 1)


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)


def _read_spec_file(ctx: CliContext, path: str) -> dict[str, Any]:
    text = read_text_file(ctx.services, path)
    parsed = parse_document(text, "input")
    if not isinstance(parsed, Mapping):
        raise MinutesError("input must be a JSON/YAML object (a meeting spec or minutes).", "invalid_input")
    return dict(parsed)


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def build(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        spec: dict[str, Any] = {}
        if args.get("input"):
            spec.update(_read_spec_file(ctx, str(args["input"])))
        if args.get("transcript"):
            spec["transcript"] = read_text_file(ctx.services, str(args["transcript"]))
        if args.get("notes"):
            existing = spec.get("notes")
            notes_text = str(args["notes"])
            spec["notes"] = f"{existing}\n\n{notes_text}" if existing else notes_text
        for key in ("title", "date", "time", "location", "service", "summary"):
            value = args.get(key)
            if value not in (None, ""):
                spec[key] = value
        if not spec:
            return CliResult(
                "Usage: eva minutes build [--input SPEC.json|yaml] [--transcript FILE] [--notes TEXT] "
                "[--title TEXT] [--format md|json] [--out PATH] [--json]",
                1,
            )
        minutes = build_minutes(spec)
        markdown = render_markdown(minutes)
        if args.get("json"):
            text = _json(
                {
                    "title": minutes["title"],
                    "minutes": minutes,
                    "markdown": markdown,
                    "counts": minutes["counts"],
                    "source": minutes["source"],
                    "warnings": minutes["warnings"],
                }
            )
        elif str(args.get("format") or "md").lower() == "json":
            text = _json(minutes)
        else:
            text = markdown
        if args.get("out"):
            target = write_bytes(ctx.services, str(args["out"]), text.encode("utf-8"))
            return CliResult(f"Wrote {target} ({len(text.encode('utf-8'))} bytes)", 0)
        return CliResult(text, 0)
    except (ValueError, MinutesError) as exc:
        return _fail(ctx, exc, "minutes build")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "minutes build")


def mindmap(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        has_input = bool(args.get("input"))
        has_outline_file = bool(args.get("outline"))
        has_outline_text = bool(args.get("outline_text"))
        if has_input + has_outline_file + has_outline_text != 1:
            return CliResult(
                "Usage: eva minutes mindmap (--input MINUTES.json|yaml | --outline FILE | "
                "--outline-text TEXT) [--title TEXT] [--format html|outline|mermaid] [--out PATH] [--json]",
                1,
            )
        minutes_value = None
        outline_text = None
        if has_input:
            minutes_value = read_text_file(ctx.services, str(args["input"]))
        elif has_outline_file:
            outline_text = read_text_file(ctx.services, str(args["outline"]))
        else:
            outline_text = str(args["outline_text"])
        result = build_mindmap(
            minutes=minutes_value,
            outline=outline_text,
            title=args.get("title"),
            max_nodes=args.get("max_nodes"),
        )
        if args.get("json"):
            text = _json(result)
        else:
            fmt = str(args.get("format") or "html").lower()
            if fmt not in {"html", "outline", "mermaid"}:
                return CliResult("format must be html, outline or mermaid.", 1)
            text = result[fmt]
        if args.get("out"):
            target = write_bytes(ctx.services, str(args["out"]), text.encode("utf-8"))
            return CliResult(f"Wrote {target} ({len(text.encode('utf-8'))} bytes)", 0)
        return CliResult(text, 0)
    except (ValueError, MinutesError) as exc:
        return _fail(ctx, exc, "minutes mindmap")
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        return _fail(ctx, exc, "minutes mindmap")


def export(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        has_input = bool(args.get("input"))
        has_markdown = bool(args.get("markdown"))
        if has_input == has_markdown:
            return CliResult(
                "Usage: eva minutes export (--input MINUTES.json|yaml | --markdown FILE) "
                "--format markdown|html|pdf --out PATH [--page-size A4|Letter] [--font-size N] [--json]",
                1,
            )
        fmt = str(args.get("format") or "pdf").lower()
        if fmt not in {"markdown", "html", "pdf"}:
            return CliResult("format must be markdown, html or pdf.", 1)
        if fmt == "pdf" and not args.get("out") and not args.get("json"):
            return CliResult("PDF export needs --out PATH (or add --json to print base64).", 1)
        if has_input:
            result = export_minutes(
                ctx.services,
                minutes=read_text_file(ctx.services, str(args["input"])),
                format=fmt,
                path=args.get("out"),
                page_size=args.get("page_size"),
                font_size=args.get("font_size"),
                title=args.get("title"),
            )
        else:
            result = export_minutes(
                ctx.services,
                markdown=read_text_file(ctx.services, str(args["markdown"])),
                format=fmt,
                path=args.get("out"),
                page_size=args.get("page_size"),
                font_size=args.get("font_size"),
                title=args.get("title"),
            )
        if args.get("json"):
            return CliResult(_json(result), 0)
        if result.get("written"):
            return CliResult(f"Wrote {result['path']} ({result['size_bytes']} bytes)", 0)
        return CliResult(str(result.get("content") or result.get("content_base64") or ""), 0)
    except (ValueError, MinutesError) as exc:
        return _fail(ctx, exc, "minutes export")
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        return _fail(ctx, exc, "minutes export")


def email(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        has_input = bool(args.get("input"))
        has_markdown = bool(args.get("markdown"))
        if has_input == has_markdown:
            return CliResult(
                "Usage: eva minutes email (--input MINUTES.json|yaml | --markdown FILE) --to ADDR "
                "[--cc ADDR]... [--subject TEXT] [--body TEXT] [--no-md] [--no-pdf] [--json]",
                1,
            )
        to = args.get("to")
        if not to:
            return CliResult("At least one --to ADDRESS is required.", 1)
        cc = args.get("cc")
        bcc = args.get("bcc")
        if has_input:
            result = send_minutes_email(
                ctx.services,
                minutes=read_text_file(ctx.services, str(args["input"])),
                to=list(to) if isinstance(to, (list, tuple)) else to,
                cc=list(cc) if isinstance(cc, (list, tuple)) else cc,
                bcc=list(bcc) if isinstance(bcc, (list, tuple)) else bcc,
                subject=args.get("subject"),
                body=args.get("body"),
                attach_markdown=not bool(args.get("no_md")),
                attach_pdf=not bool(args.get("no_pdf")),
            )
        else:
            result = send_minutes_email(
                ctx.services,
                markdown=read_text_file(ctx.services, str(args["markdown"])),
                to=list(to) if isinstance(to, (list, tuple)) else to,
                cc=list(cc) if isinstance(cc, (list, tuple)) else cc,
                bcc=list(bcc) if isinstance(bcc, (list, tuple)) else bcc,
                subject=args.get("subject"),
                body=args.get("body"),
                attach_markdown=not bool(args.get("no_md")),
                attach_pdf=not bool(args.get("no_pdf")),
            )
        if args.get("json"):
            return CliResult(_json(result), 0)
        names = ", ".join(item["filename"] for item in result.get("attachments") or []) or "no attachments"
        return CliResult(
            f"Sent \"{result['subject']}\" to {', '.join(result['to'] + result['cc'])} via "
            f"{result['smtp']['host']}:{result['smtp']['port']} ({result['smtp']['security']}); "
            f"attachments: {names}; message-id: {result['message_id']}",
            0,
        )
    except (ValueError, MinutesError) as exc:
        return _fail(ctx, exc, "minutes email")
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        return _fail(ctx, exc, "minutes email")


def translate(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        target = args.get("to")
        if not target:
            return CliResult(
                "Usage: eva minutes translate (--input MINUTES.json|yaml | --text TEXT | --text-file FILE) "
                "--to LANG [--from LANG] [--provider auto|libretranslate|deepl] [--out PATH] [--json]",
                1,
            )
        sources = [bool(args.get("input")), bool(args.get("text")), bool(args.get("text_file"))]
        if sum(sources) != 1:
            return CliResult(
                "Give exactly one of --input (minutes), --text or --text-file.", 1
            )
        minutes_value = None
        text_value = None
        if args.get("input"):
            minutes_value = read_text_file(ctx.services, str(args["input"]))
        elif args.get("text"):
            text_value = str(args["text"])
        else:
            text_value = read_text_file(ctx.services, str(args["text_file"]))
        result = translate_request(
            ctx.services,
            minutes=minutes_value,
            text=text_value,
            target=str(target),
            source=args.get("from"),
            provider=args.get("provider"),
        )
        if args.get("json"):
            text = _json(result)
        elif result.get("mode") == "minutes":
            text = str(result.get("markdown") or "")
        else:
            text = str(result.get("text") or "")
        if args.get("out"):
            target_path = write_bytes(ctx.services, str(args["out"]), text.encode("utf-8"))
            return CliResult(f"Wrote {target_path} ({len(text.encode('utf-8'))} bytes)", 0)
        return CliResult(text, 0)
    except (ValueError, MinutesError) as exc:
        return _fail(ctx, exc, "minutes translate")
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        return _fail(ctx, exc, "minutes translate")
